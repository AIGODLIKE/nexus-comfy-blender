# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Bounded, non-replayed cloud writes using page-owned resource attachments."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import struct
from http.client import HTTPException
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryFile
from threading import RLock, Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4

from .cloud_auth import NoRedirects, ORIGIN
from .cloud_resources import normalize_assets

UPLOAD_LIMIT = 64 * 1024 * 1024
JSON_LIMIT = 1024 * 1024
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.hdr', '.exr', '.tif', '.tiff'}
MEDIA_SUFFIXES = IMAGE_SUFFIXES | {'.mp3', '.wav', '.ogg', '.flac', '.m4a', '.mp4', '.webm', '.mov', '.glb', '.stl'}


def error_result(status, message, code='cloud_error'):
    return {'status': status, 'data': {'error': {'type': code, 'message': message}, 'message': message}}


def write_route(route, method):
    if not isinstance(route, str) or len(route) > 1024 or not isinstance(method, str):
        raise ValueError('云端操作无效。')
    parts = urlsplit(route)
    if parts.scheme or parts.netloc or parts.query or parts.fragment or '%' in route or '..' in route:
        raise ValueError('云端操作地址无效。')
    asset = re.fullmatch(r'/api/assets/([a-zA-Z0-9_-]+)(/tags)?', route)
    if (method == 'PUT' and route == '/api/agent/run-mode') or (method == 'POST' and (route in {'/api/agent/threads', '/api/global-settings', '/api/workflows'} or re.fullmatch(r'/api/agent/threads/[a-zA-Z0-9_-]+/(?:messages(?:/[a-zA-Z0-9_-]+/cancel)?|asks/[a-zA-Z0-9_-]+/answer)', route))):
        return route
    if (method == 'POST' and route in {'/api/upload/image', '/api/upload/mask', '/api/assets', '/api/queue', '/api/jobs/cancel'}) or (asset and method in ({'POST', 'DELETE'} if asset[2] else {'PUT', 'DELETE'})) or (method == 'POST' and re.fullmatch(r'/api/(?:v2/)?jobs/[a-zA-Z0-9_-]+/cancel', route)):
        return route
    raise ValueError('此云端写入操作不受支持。')


def _error_from_body(status, body, token):
    try:
        value = json.loads(body) if body else {}
    except (ValueError, UnicodeDecodeError):
        text = body.decode('utf-8', errors='replace')[:1000]
        lowered = text.lower()
        value = {} if '<html' in lowered or '<!doctype' in lowered else {'message': text}
    raw = value.get('error', {}) if isinstance(value, dict) else {}
    code = raw.get('type', raw.get('code', 'cloud_error')) if isinstance(raw, dict) else 'cloud_error'
    message = raw.get('message') if isinstance(raw, dict) else raw
    if not isinstance(message, str) and isinstance(value, dict):
        message = value.get('message')
    defaults = {401: '登录或密钥已失效，请重新连接。', 403: '当前身份没有此操作权限，请检查授权及套餐。', 413: '文件或请求超过云端大小限制。', 415: '云端不支持此文件格式。', 429: '云端请求过多，请稍后手动重试。'}
    if not isinstance(message, str) or not message.strip():
        message = defaults.get(status, f'云端操作失败（HTTP {status}）。')
    if token:
        message = message.replace(token, '[凭据已省略]')
    message = re.sub(r'https?://\S+', '[地址已省略]', message)[:1000]
    return error_result(status, message, str(code)[:100])


def response_error(exc, token):
    try:
        body = exc.read(JSON_LIMIT)
    except OSError:
        body = b''
    finally:
        exc.close()
    return _error_from_body(exc.code, body, token)


def cloud_write(route, method, token, *, api_key=False, body=None, upload=None):
    write_route(route, method)
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    if api_key:
        headers['X-API-Key'] = token
    data = None
    if upload is not None:
        boundary = 'NexusComfy' + uuid4().hex
        fields, field, name, mime, source = upload
        prefix = bytearray()
        for key, value in fields.items():
            prefix.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        prefix.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
        suffix = f'\r\n--{boundary}--\r\n'.encode()

        def chunks():
            yield bytes(prefix)
            source.seek(0)
            while chunk := source.read(256 * 1024):
                yield chunk
            yield suffix

        data = chunks()
        headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
        headers['Content-Length'] = str(len(prefix) + os.fstat(source.fileno()).st_size + len(suffix))
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        headers['Content-Type'] = 'application/json'
    try:
        with build_opener(NoRedirects()).open(Request(ORIGIN + route, data=data, headers=headers, method=method), timeout=120) as response:
            if response.status == 204:
                return {'status': 204, 'data': None}
            raw = response.read(JSON_LIMIT + 1)
            if len(raw) > JSON_LIMIT:
                raise ValueError('云端回复过大，请核对操作结果；不要重复提交。')
            return {'status': response.status, 'data': json.loads(raw) if raw else None}
    except HTTPError as exc:
        if route.startswith('/api/agent/') or route == '/api/global-settings':
            with exc:
                raw = exc.read(JSON_LIMIT + 1)
                if len(raw) > JSON_LIMIT:
                    raise ValueError('云端回复过大，请核对操作结果；不要重复提交。')
                if not raw:
                    return _error_from_body(exc.code, raw, token)
                try:
                    parsed = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    return _error_from_body(exc.code, raw, token)
                if token and parsed is not None:
                    parsed = json.loads(json.dumps(parsed, ensure_ascii=False).replace(token, '[凭据已省略]'))
                return {'status': exc.code, 'data': parsed}
        return response_error(exc, token)


def validate_upload(path, name, mime, fields, route):
    if not isinstance(name, str) or not name or len(name) > 240 or any(c in name for c in '/\\\r\n"\x00'):
        raise ValueError('上传文件名无效。')
    suffix = Path(name).suffix.lower()
    if suffix not in MEDIA_SUFFIXES:
        raise ValueError('当前支持图片、音频、视频及独立三维文件；此文件格式尚未接入。')
    size = path.stat().st_size
    if not 0 < size <= UPLOAD_LIMIT:
        raise ValueError('上传文件为空或超过 64 MiB 限制。')
    if suffix in IMAGE_SUFFIXES and size > 50 * 1024 * 1024:
        raise ValueError('图片超过 50 MiB 云端限制。')
    with path.open('rb') as stream:
        header = stream.read(24)
    if header.startswith(b'\x89PNG\r\n\x1a\n') and len(header) >= 24:
        width, height = struct.unpack('>II', header[16:24])
        if not width or not height or max(width, height) > 16384 or width * height > 67108864:
            raise ValueError('图片尺寸超过云端限制（单边 16384 像素、总计 64 百万像素）。')
    if suffix == '.glb':
        with path.open('rb') as stream:
            glb_header = stream.read(20)
            if len(glb_header) != 20 or glb_header[:4] != b'glTF':
                raise ValueError('GLB 文件头无效。')
            chunk_length, chunk_type = struct.unpack('<II', glb_header[12:20])
            if chunk_type != 0x4E4F534A or chunk_length > JSON_LIMIT:
                raise ValueError('GLB 结构或元数据大小不受支持。')
            document = json.loads(stream.read(chunk_length))
            if not isinstance(document, dict) or any(not isinstance(document.get(key, []), list) or any(not isinstance(item, dict) for item in document.get(key, [])) for key in ('buffers', 'images')):
                raise ValueError('GLB 资源结构无效。')
            if any(isinstance(item.get('uri'), str) and not item['uri'].startswith('data:') for key in ('buffers', 'images') for item in document.get(key, [])):
                raise ValueError('此三维文件依赖外部文件，请先导出为包含纹理的独立 GLB。')
    if not isinstance(fields, dict) or len(fields) > 8 or any(not isinstance(k, str) or not isinstance(v, str) or len(v) > 16384 for k, v in fields.items()):
        raise ValueError('上传参数无效。')
    allowed = {'type', 'subfolder', 'overwrite', 'original_ref'} if route.startswith('/api/upload/') else {'name', 'tags', 'user_metadata', 'preview_id'}
    if fields.keys() - allowed:
        raise ValueError('上传包含不支持的参数。')
    mime = mime if isinstance(mime, str) and re.fullmatch(r'[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+', mime) else mimetypes.guess_type(name)[0] or 'application/octet-stream'
    mime = {'.glb': 'model/gltf-binary', '.stl': 'model/stl'}.get(suffix, mime)
    if route == '/api/upload/image' and suffix not in IMAGE_SUFFIXES:
        route = '/api/assets'
        fields = {'name': name, 'tags': json.dumps(['input'])}
    if route == '/api/upload/mask' and 'original_ref' not in fields:
        raise ValueError('蒙版缺少原图引用。')
    return route, (fields, 'file' if route == '/api/assets' else 'image', name, mime, path)


class CloudOperations:
    def __init__(self, root, *, allowed=lambda: True):
        self.root = Path(root)
        self.allowed = allowed
        self.lock = RLock()
        self.jobs = OrderedDict()
        self.active = {}
        self.closed = False

    def snapshot(self, request_id, owner):
        with self.lock:
            job = self.jobs.get(request_id)
            if job is None or job['owner'] != owner:
                return error_result(404, '此上传或操作记录已失效，请先核对云端结果。', 'operation_missing')
            return {**job['result'], 'route': job['route']}

    def start(self, request_id, owner, route, method, token, *, api_key=False, body=None, attachment=None, name='', mime='', fields=None):
        write_route(route, method)
        channel = 'agent' if route.startswith(('/api/agent/', '/api/global-settings', '/api/workflows')) else 'jobs' if route == '/api/queue' or route.startswith(('/api/jobs/', '/api/v2/jobs/')) else 'files'
        compatible_upload = route == '/api/upload/image'
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9-]{16,64}', request_id):
            raise ValueError('操作编号无效。')
        signature = hashlib.sha256(json.dumps([route, method, body, name, fields], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if body is not None and len(json.dumps(body, allow_nan=False).encode()) > JSON_LIMIT:
            raise ValueError('写入参数超过大小限制。')
        with self.lock:
            if request_id in self.jobs:
                job = self.jobs[request_id]
                if job['owner'] != owner or job['signature'] != signature:
                    return error_result(409, '操作编号已被其他请求使用。')
                return {**job['result'], 'route': job['route']}
            if self.closed or not self.allowed():
                return error_result(503, '云端操作服务已关闭或 Blender 禁止联网。')
            if channel in self.active:
                return error_result(429, '另一项云端写入尚未完成，请稍后重试。', 'operation_busy')
            upload, temporary = None, None
            if attachment is not None:
                if route not in {'/api/upload/image', '/api/upload/mask', '/api/assets'}:
                    return error_result(400, '此操作不接收文件附件。')
                route, upload = validate_upload(attachment, name, mime, fields or {}, route)
                self.root.mkdir(parents=True, exist_ok=True)
                try:
                    temporary = TemporaryFile(dir=self.root, prefix='upload-')
                    with attachment.open('rb') as source:
                        shutil.copyfileobj(source, temporary, 256 * 1024)
                    temporary.flush()
                    temporary.seek(0)
                    upload = (*upload[:-1], temporary)
                except BaseException:
                    if temporary is not None:
                        temporary.close()
                    raise
            elif route.startswith('/api/upload/') or route == '/api/assets':
                return error_result(400, '此操作必须包含文件附件；不支持通过任意网址导入。')
            elif route in {'/api/queue', '/api/jobs/cancel'}:
                field = 'delete' if route == '/api/queue' else 'job_ids'
                ids = body.get(field) if isinstance(body, dict) else None
                if not isinstance(ids, list) or not ids or len(ids) > 100 or any(not isinstance(i, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', i) for i in ids):
                    return error_result(400, '仅支持取消已确认编号的待执行任务，不会直接清空未知队列。')
                body = {field: list(dict.fromkeys(ids))}
            elif '/assets/' in route:
                if method == 'PUT' and (not isinstance(body, dict) or not body or body.keys() - {'name', 'user_metadata'}):
                    return error_result(400, '仅允许修改素材名称和用户元数据。')
                if route.endswith('/tags'):
                    tags = body.get('tags') if isinstance(body, dict) else None
                    if not isinstance(tags, list) or len(tags) > 64 or any(not isinstance(tag, str) or not tag or len(tag) > 256 or tag in {'models', 'input', 'output', 'public'} or tag.startswith('model_type:') for tag in tags):
                        return error_result(400, '只能修改用户标签，不能修改系统分类。')
            while len(self.jobs) >= 32:
                oldest = next(key for key, job in self.jobs.items() if not job['result'].get('pending'))
                del self.jobs[oldest]
            self.jobs[request_id] = {'owner': owner, 'signature': signature, 'route': route, 'result': {'pending': True}}
            self.active[channel] = request_id
            Thread(target=self._run, args=(request_id, channel, route, method, token, api_key, body, upload, temporary, compatible_upload and route == '/api/assets'), daemon=True, name='NexusComfyWrite').start()
            return {'pending': True}

    def _run(self, request_id, channel, route, method, token, api_key, body, upload, temporary, asset_upload):
        try:
            if not self.allowed() or self.closed:
                result = error_result(503, '操作在发出前已停止。')
            else:
                asset = re.fullmatch(r'(/api/assets/[a-zA-Z0-9_-]+)(?:/tags)?', route)
                result = None
                if asset:
                    from .cloud_resources import read_resource
                    details = read_resource(asset[1], token, api_key=api_key)
                    if details['status'] != 200:
                        result = {'status': details['status'], 'data': json.loads(details['data'])}
                    else:
                        value = json.loads(details['data'])
                        if not isinstance(value, dict) or value.get('is_immutable') or value.get('is_public') or 'models' in (value.get('tags') or []):
                            result = error_result(403, '此素材为公共、模型或只读素材，未执行修改。')
                        elif method == 'PUT' and isinstance(body.get('user_metadata'), dict):
                            metadata = value.get('user_metadata')
                            body = {**body, 'user_metadata': {**(metadata if isinstance(metadata, dict) else {}), **body['user_metadata']}}
                if result is None:
                    if route == '/api/jobs/cancel':
                        accepted = []
                        for job_id in body['job_ids']:
                            target = ('/api/v2/jobs/' if api_key else '/api/jobs/') + job_id + '/cancel'
                            result = self._write(target, 'POST', token, api_key=api_key, body={})
                            if result['status'] != 200:
                                if not isinstance(result.get('data'), dict):
                                    result = error_result(502, '取消结果未能确认，请刷新任务状态；未自动重试。', 'operation_uncertain')
                                result['data']['accepted'] = accepted
                                break
                            accepted.append(job_id)
                        else:
                            result = {'status': 200, 'data': {'accepted': accepted}}
                    else:
                        target = route.replace('/api/jobs/', '/api/v2/jobs/', 1) if api_key and route.startswith('/api/jobs/') else route
                        result = self._write(target, method, token, api_key=api_key, body=body, upload=upload)
                if route.startswith('/api/assets') and result['status'] in {200, 201}:
                    result['data'] = normalize_assets(result['data'])
                if asset_upload and result['status'] in {200, 201}:
                    value = result['data']
                    ref = (value.get('hash') or value.get('asset_hash') or value.get('loader_path')) if isinstance(value, dict) else None
                    if not isinstance(ref, str) or not ref:
                        result = error_result(502, '素材已上传，但官网未返回加载节点可用的引用。请在素材库核对，不要直接重复上传。', 'reference_missing')
                    else:
                        result = {'status': 200, 'data': {'name': ref, 'subfolder': '', 'type': 'input', 'asset': value}}
                if route.startswith('/api/upload/') and result['status'] in {200, 201}:
                    value = result['data']
                    if not isinstance(value, dict) or not isinstance(value.get('name'), str) or not value['name']:
                        result = error_result(502, '文件上传回复缺少真实引用，请先核对云端结果，不要直接重复上传。', 'reference_missing')
        except (OSError, ValueError, HTTPException, EOFError) as exc:
            result = error_result(502, str(exc) if isinstance(exc, ValueError) else '云端写入结果未能确认，请先核对云端；未自动重试。', 'operation_uncertain')
        finally:
            try:
                if temporary is not None:
                    temporary.close()
            except OSError:
                result = error_result(500, '云端操作已结束，但本机暂存文件未能清理，请先核对云端结果，勿重复提交。', 'cleanup_failed')
        with self.lock:
            self.jobs[request_id]['result'] = result
            self.active.pop(channel, None)

    def _write(self, route, method, token, **options):
        if self.closed or not self.allowed():
            return error_result(503, '操作在发出前已停止。')
        return cloud_write(route, method, token, **options)

    def close(self):
        with self.lock:
            self.closed = True
