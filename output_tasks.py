# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, RLock, Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from time import time

from .storage import contained_path, link_exclusive, read_object, write_object
from .cloud_auth import read_cloud_json

ORIGIN = 'https://cloud.comfy.org'
DOWNLOAD_LIMIT = 1 << 30
SAVERS = ('SaveImage', 'SaveVideo', 'SaveAudio', 'SaveGLB')
SAVER_BY_MEDIA = dict(zip(('image', 'video', 'audio', 'model'), SAVERS))
STATUSES = {'submitting', 'uncertain', 'generating', 'downloading', 'download_confirmation', 'receive_error', 'ready', 'import_error', 'complete', 'failed'}


def file_digest(path: Path) -> str:
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()


def saved_file_valid(item: dict) -> bool:
    path = Path(item['path'])
    if not path.exists():
        return False
    if path.is_symlink() or not path.is_file() or path.stat().st_size != item.get('size') or file_digest(path) != item.get('sha256'):
        raise ValueError('已保存的素材已变化，未覆盖或导入，请核对素材文件。')
    return True


def validate_sources(sources):
    if not isinstance(sources, dict):
        raise ValueError('结果来源无效。')
    for node, source in sources.items():
        if not isinstance(node, str) or not node or not isinstance(source, dict):
            raise ValueError('结果来源无效。')
        media = source.get('media')
        if not isinstance(media, str) or media not in SAVER_BY_MEDIA or not isinstance(source.get('node'), str) or not source['node'] or type(source.get('slot')) is not int or source['slot'] < 0:
            raise ValueError('结果来源无效。')
    return sources


def output_media(item):
    name = item.get('name')
    mime = item.get('mime_type') or item.get('mime') or (mimetypes.guess_type(name)[0] if isinstance(name, str) else '') or ''
    if not isinstance(mime, str):
        return None
    for media in ('image', 'video', 'audio'):
        if mime.startswith(media + '/'):
            return media
    if mime.startswith('model/') or (isinstance(name, str) and Path(name).suffix.lower() in {'.glb', '.gltf'}):
        return 'model'
    return None


def validate_record(record: dict, identity: str):
    if record.get('id') != identity or not isinstance(record.get('status'), str) or record['status'] not in STATUSES:
        raise ValueError('任务记录损坏')
    job = record.get('job')
    if 'workflow' in record and (not isinstance(record['workflow'], str) or not record['workflow'] or len(record['workflow']) > 1024):
        raise ValueError('工作流来源无效。')
    if 'sources' in record:
        validate_sources(record['sources'])
    if job is not None and (not isinstance(job, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', job)):
        raise ValueError('任务编号损坏')
    if 'client_id' in record and (not isinstance(record['client_id'], str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', record['client_id'])):
        raise ValueError('运行进度连接编号损坏')
    record['outputs'] = validate_outputs(record.get('outputs'), allow_empty=record.get('preview') is True)
    if type(record.get('created')) not in {int, float} or not math.isfinite(record['created']) or type(record.get('bytes')) is not int or record['bytes'] < 0:
        raise ValueError('任务记录损坏')
    if not isinstance(record.get('directory'), str) or not Path(record['directory']).is_absolute() or not isinstance(record.get('message'), str):
        raise ValueError('任务记录损坏')
    target = record.get('target')
    if record['outputs'] and (not isinstance(target, dict) or not all(isinstance(target.get(key), str) for key in ('session', 'blend', 'scene')) or not isinstance(target.get('scene_uid'), int)):
        raise ValueError('导入目标记录损坏')
    for key in ('objects', 'collections'):
        if record['outputs'] and (not isinstance(target.get(key), dict) or any(not isinstance(uid, int) for uid in target[key].values())):
            raise ValueError('导入目标记录损坏')
    nodes = {value['node'] for value in record['outputs']}
    if not isinstance(record.get('files'), list) or not isinstance(record.get('imported'), list) or not all(isinstance(token, str) for token in record['imported']):
        raise ValueError('素材记录损坏')
    for item in record['files']:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ('asset', 'node', 'path', 'name', 'sha256')) or (item['node'] not in nodes and record.get('preview') is not True) or not isinstance(item.get('size'), int):
            raise ValueError('素材记录损坏')
        if not Path(item['path']).is_absolute() or not re.fullmatch(r'[0-9a-f]{64}', item['sha256']):
            raise ValueError('素材记录损坏')
    for key in ('frames', 'result_collections'):
        if key in record and not isinstance(record[key], dict):
            raise ValueError('导入记录损坏')
    if any(node not in nodes or type(frame) is not int for node, frame in record.get('frames', {}).items()):
        raise ValueError('导入位置记录损坏')
    for node, value in record.get('result_collections', {}).items():
        if node not in nodes or not isinstance(value, dict) or not isinstance(value.get('name'), str) or type(value.get('uid')) is not int:
            raise ValueError('结果集合记录损坏')
    if record.get('importing') is not None and not isinstance(record['importing'], str):
        raise ValueError('导入记录损坏')
    progress = record.get('progress')
    if progress is not None and (not isinstance(progress, dict) or type(progress.get('value')) not in {int, float} or not 0 <= progress['value'] <= 1):
        raise ValueError('任务进度记录损坏')
    if record['status'] == 'download_confirmation' and (type(record.get('download_bytes')) is not int or record['download_bytes'] <= 0):
        raise ValueError('下载确认记录损坏')


class CloudRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise ValueError('云端返回了不安全的下载地址。')
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and urlsplit(req.full_url).netloc != urlsplit(newurl).netloc:
            for name in ('Authorization', 'X-api-key'):
                redirected.remove_header(name)
        return redirected


class CloudHTTPError(ValueError):
    def __init__(self, status: int, code=''):
        self.status = status
        messages = {'FREE_TIER_EXHAUSTED': '免费运行次数已用完，请到官网查看套餐。', 'PARTNER_NODE_PAYMENT_REQUIRED': '此工作流包含免费次数不支持的付费节点。', 'MODEL_PAYMENT_REQUIRED': '此模型不支持免费运行，请选择官网允许的模型。', 'CLOUD_SUBSCRIPTION_REQUIRED': '当前接入方式需要有效的云端订阅。', 'insufficient_scope': '请重新登录，授予云端任务运行权限。'}
        defaults = {401: '账号授权或 API 密钥已失效，请重新连接。', 403: '当前身份没有访问权限，请检查授权及套餐。', 429: '官网请求过于频繁，请稍后重试。'}
        super().__init__(messages.get(code, defaults.get(status, f'官方接口拒绝请求（{status}），请检查账号授权、额度及工作流。')))


class CloudClient:
    def __init__(self, key: str, allowed=lambda: True, *, token_provider=None) -> None:
        if not isinstance(key, str) or (token_provider is None and (not key.strip() or any(not 33 <= ord(char) <= 126 for char in key.strip()))):
            raise ValueError('请填写有效的 Comfy Cloud API 密钥。')
        self.key = key.strip()
        self.allowed = allowed
        self.token_provider = token_provider
        self.opener = build_opener(CloudRedirects())

    def _headers(self):
        token = self.token_provider() if self.token_provider is not None else self.key
        if not isinstance(token, str) or not token:
            raise ValueError('账号授权正在恢复，请稍后重试。')
        return {'Authorization': 'Bearer ' + token, **({'X-API-Key': self.key} if self.token_provider is None else {})}

    def request(self, path: str, body=None, *, submission_key: str | None = None):
        if not self.allowed():
            raise ValueError('Blender 当前禁止联网或输出服务已关闭。')
        url = urljoin(ORIGIN, path)
        if urlsplit(url).netloc != 'cloud.comfy.org' or urlsplit(url).scheme != 'https':
            raise ValueError('任务接口地址无效。')
        headers = self._headers()
        headers['Accept-Encoding'] = 'gzip'
        if submission_key:
            headers['Idempotency-Key'] = submission_key
        data = None
        if body is not None:
            if path == '/api/prompt' and self.token_provider is not None:
                body = {
                    **body,
                    'extra_data': {
                        **body.get('extra_data', {}),
                        'auth_token_comfy_org': headers['Authorization'].removeprefix('Bearer '),
                    },
                }
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body, allow_nan=False).encode()
        try:
            with self.opener.open(Request(url, data=data, headers=headers), timeout=45) as response:
                return read_cloud_json(response)
        except HTTPError as exc:
            try:
                detail = read_cloud_json(exc)
                error = detail.get('error', {}) if isinstance(detail, dict) else {}
                raw_code = error.get('type', '') if isinstance(error, dict) else error
                code = raw_code if isinstance(raw_code, str) else ''
            except (ValueError, OSError, AttributeError):
                code = ''
            finally:
                exc.close()
            raise CloudHTTPError(exc.code, code) from None

    def submit(self, prompt, identity, *, client_id=None):
        if self.token_provider is None:
            return self.request('/api/v2/jobs', {'workflow': prompt, 'extra_data': {'api_key_comfy_org': self.key}}, submission_key=identity)
        value = self.request('/api/prompt', {'prompt': prompt, 'extra_data': {'comfy_usage_source': 'nexus-comfy'}, **({'client_id': client_id} if client_id else {})}, submission_key=identity)
        if not isinstance(value, dict):
            raise ValueError('提交结果不明，请到官网核对任务；不要重复生成。')
        return {'id': value.get('prompt_id')}

    def job(self, identity, url=None):
        if self.token_provider is None:
            return self.request(url or '/api/v2/jobs/' + quote(identity))
        value = self.request('/api/jobs/' + quote(identity))
        if not isinstance(value, dict) or value.get('id') != identity:
            raise ValueError('官网任务资料无效。')
        node_outputs = value.get('outputs') or {}
        if not isinstance(node_outputs, dict):
            raise ValueError('官网结果资料无效。')
        status = {'waiting_to_dispatch': 'queued', 'pending': 'queued', 'in_progress': 'running', 'completed': 'succeeded', 'error': 'failed', 'failed': 'failed', 'cancelled': 'canceled'}.get(value.get('status'))
        result = {'id': value.get('id'), 'status': status, 'outputs': [], 'node_outputs': node_outputs}
        if status == 'succeeded':
            nodes_by_asset = defaultdict(set)
            for node, outputs in node_outputs.items():
                if not isinstance(outputs, dict):
                    continue
                for entries in outputs.values():
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        for key in ('asset_id', 'id'):
                            reference = entry.get(key)
                            if isinstance(reference, str):
                                nodes_by_asset[reference].add(str(node))
            offset, seen = 0, set()
            while True:
                page = self.request('/api/jobs/' + quote(identity) + '/assets?limit=100&offset=' + str(offset))
                if not isinstance(page, dict) or page.get('job_id') != identity or not isinstance(page.get('assets'), list):
                    raise ValueError('官网结果资料无效。')
                assets = page['assets']
                for item in assets:
                    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] in seen:
                        raise ValueError('官网结果分页无效。')
                    seen.add(item['id'])
                    nodes = nodes_by_asset.get(item['id'])
                    if not nodes:
                        nodes = {str(item['node_id']) if item.get('node_id') is not None else ''}
                    for node in sorted(nodes):
                        result['outputs'].append({'id': item['id'], 'node_id': node, 'name': item.get('name'), 'size_bytes': item.get('size'), 'mime_type': item.get('mime_type'), 'url': '/api/assets/' + quote(item['id'], safe='') + '/content'})
                offset += len(assets)
                pagination = page.get('pagination', {})
                if not isinstance(pagination, dict) or type(pagination.get('has_more', False)) is not bool or type(pagination.get('total', offset)) is not int or pagination.get('total', offset) < 0:
                    raise ValueError('官网结果分页无效。')
                if not pagination.get('has_more') and offset >= pagination.get('total', offset):
                    break
                if not assets:
                    raise ValueError('官网结果分页未完成。')
        workflow = value.get('workflow')
        prompt = workflow.get('prompt') if isinstance(workflow, dict) else None
        sources = {}
        if isinstance(prompt, dict):
            for node_id in {output['node_id'] for output in result['outputs']}:
                node = prompt.get(node_id)
                inputs = node.get('inputs') if isinstance(node, dict) else None
                if not isinstance(inputs, dict):
                    continue
                links = [link for link in inputs.values() if isinstance(link, list) and len(link) == 2 and isinstance(link[0], str) and link[0] in prompt and type(link[1]) is int and link[1] >= 0]
                media = {output_media(output) for output in result['outputs'] if output['node_id'] == node_id} - {None}
                if len(links) == 1 and len(media) == 1:
                    sources[node_id] = {'node': links[0][0], 'slot': links[0][1], 'media': next(iter(media))}
        result['sources'] = sources
        return result

    def cancel(self, identity):
        prefix = '/api/v2/jobs/' if self.token_provider is None else '/api/jobs/'
        return self.request(prefix + quote(identity) + '/cancel', {})

    def definitions(self, *, catalog=None, account=None):
        if catalog is not None:
            if not self.allowed():
                raise ValueError('Blender 当前禁止联网或输出服务已关闭。')
            token = self._headers()['Authorization'].removeprefix('Bearer ')
            definitions, verified = catalog.saver_definitions(account, token, verify=self.token_provider is None)
            if not verified and not isinstance(self.request('/api/user'), dict):
                raise ValueError('官网账号资料格式无效。')
            return definitions
        data = self.request('/api/object_info')
        if not isinstance(data, dict):
            raise ValueError('官方节点资料格式无效。')
        return {name: data[name] for name in SAVERS if isinstance(data.get(name), dict)}

    def download(self, output: dict, path: Path, allowance: int, *, on_bytes=None) -> int:
        if not self.allowed():
            raise ValueError('Blender 当前禁止联网或输出服务已关闭。')
        url = urljoin(ORIGIN, output['url'])
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
            raise ValueError('结果下载地址无效。')
        headers = self._headers() if parts.netloc == 'cloud.comfy.org' else {}
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with self.opener.open(Request(url, headers=headers), timeout=45) as response:
                declared = response.headers.get('Content-Length')
                expected = output.get('size_bytes')
                if declared and int(declared) > allowance:
                    raise ValueError('下载超过已允许的大小，请先确认。')
                with NamedTemporaryFile(dir=path.parent, prefix='.nexus-', suffix='.part', delete=False) as stream:
                    temporary = Path(stream.name)
                    total = 0
                    while chunk := response.read(256 * 1024):
                        if on_bytes is not None:
                            on_bytes(len(chunk))
                        if not self.allowed():
                            raise ValueError('联网已停止，未完整下载的文件不会导入。')
                        total += len(chunk)
                        if total > allowance:
                            raise ValueError('下载超过已允许的大小，请先确认。')
                        stream.write(chunk)
                    if total == 0 or (declared and total != int(declared)) or (isinstance(expected, int) and total != expected):
                        raise ValueError('结果文件不完整，未导入 Blender。')
                    stream.flush()
                    os.fsync(stream.fileno())
                link_exclusive(temporary, path)
                return total
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def validate_outputs(outputs, *, allow_empty=False) -> list[dict]:
    if not isinstance(outputs, list) or (not outputs and not allow_empty):
        raise ValueError('没有已连接的 Blender 输出节点。')
    result = []
    seen = set()
    for value in outputs:
        if not isinstance(value, dict) or not isinstance(value.get('node'), str) or not value['node'] or value['node'] in seen:
            raise ValueError('输出节点对应关系无效。')
        media, usage = value.get('media'), value.get('usage')
        allowed = {'image': {'reference', 'plane', 'material'}, 'model': {'collection'}, 'video': {'sequence', 'material'}, 'audio': {'sequence'}}
        if not isinstance(media, str) or not isinstance(usage, str) or media not in allowed or usage not in allowed[media]:
            raise ValueError('输出类型或导入用途不支持。')
        for key in ('object', 'collection'):
            if not isinstance(value.get(key, ''), str):
                raise ValueError('导入目标无效。')
        frame, channel = value.get('frame', 1), value.get('channel', 1)
        if isinstance(frame, bool) or not isinstance(frame, int) or not -1048574 <= frame <= 1048574 or isinstance(channel, bool) or not isinstance(channel, int) or not 1 <= channel <= 128:
            raise ValueError('时间位置或轨道无效。')
        seen.add(value['node'])
        result.append({**value, 'frame': frame, 'channel': channel})
    return result


class OutputTasks:
    def __init__(self, root: Path, *, catalog=None) -> None:
        self.root = root / 'output-tasks'
        self.lock = RLock()
        self.stop = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='NexusComfyOutput')
        self.client: CloudClient | None = None
        self.catalog = catalog
        self.defs = {}
        self.online = True
        self.connection = 'disconnected'
        self.connection_error = ''
        self.account = None
        self.auth_mode = None
        self.connection_generation = 0
        self.active = set()
        self.automatic = set()
        self.downloaded = 0
        self.approved = {}
        self.records = {}
        self.load_errors = []
        for path in self.root.glob('*.json'):
            try:
                record = read_object(path)
                validate_record(record, path.stem)
                self.records[path.stem] = record
            except (OSError, ValueError):
                self.load_errors.append('有历史输出任务无法读取，原记录已保留；请核对用户数据目录中的任务记录。')

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.client = None

    def _save(self, record):
        write_object(contained_path(self.root, record['id'] + '.json'), record)
        self.records[record['id']] = record

    def _update(self, identity, **values):
        with self.lock:
            record = {**self.records[identity], **values}
            self.records[identity] = record
            self._save(record)
            return record

    def connect(self, key: str, *, token_provider=None, account=None, allowed=None, automatic=False):
        if automatic and (self.auth_mode == 'api' or (account == self.account and self.connection in {'connected', 'connecting'})):
            return
        if self.active:
            if self.auth_mode == 'account' and account is not None and account != self.account:
                self.disconnect_account()
            else:
                raise ValueError('已有任务正在接收，请完成后再更换密钥。')
        if self.connection == 'connecting':
            raise ValueError('正在核对密钥，请稍候。')
        generation = self.connection_generation + 1
        client = CloudClient(key, allowed=lambda: self.online and not self.stop.is_set() and generation == self.connection_generation and (allowed is None or allowed()), token_provider=token_provider)
        identity = account or 'api:' + hashlib.sha256(key.strip().encode()).hexdigest()
        self.connection_generation = generation
        self.account = identity
        self.auth_mode = 'account' if token_provider is not None else 'api'
        self.client, self.defs = None, {}
        self.connection = 'connecting'
        self.connection_error = ''

        def check():
            try:
                definitions = client.definitions(catalog=self.catalog, account=identity) if self.catalog is not None else client.definitions()
                with self.lock:
                    if not self.stop.is_set() and generation == self.connection_generation:
                        self.client, self.defs, self.connection = client, definitions, 'connected'
            except Exception as exc:
                with self.lock:
                    if generation == self.connection_generation:
                        self.client, self.defs = None, {}
                        self.connection = 'disconnected'
                        self.connection_error = str(exc) if isinstance(exc, ValueError) else '无法连接官方服务，请检查网络后重试。'
        self.pool.submit(check)

    def disconnect_key(self):
        with self.lock:
            if self.auth_mode != 'api':
                raise ValueError('当前未使用 API 密钥。')
            if self.active:
                raise ValueError('已有任务正在接收，请完成后再断开密钥。')
            self.connection_generation += 1
            self.client, self.defs, self.account = None, {}, None
            self.connection, self.connection_error = 'disconnected', ''

    def disconnect_account(self):
        with self.lock:
            if self.auth_mode == 'account':
                self.connection_generation += 1
                self.client, self.defs = None, {}
                self.connection, self.account, self.auth_mode = 'disconnected', None, None

    def owns(self, record):
        return record.get('account') == self.account or ('account' not in record and self.auth_mode == 'api')

    def _snapshot(self):
        tasks = sorted(({**record, 'active': record['id'] in self.active or (record['id'] in self.automatic and record['status'] == 'ready')} for record in self.records.values() if self.owns(record)), key=lambda r: r.get('created', 0), reverse=True)
        return {'connection': self.connection, 'account': self.account, 'authMode': self.auth_mode, 'message': '\n'.join([*self.load_errors, self.connection_error]).strip(), 'definitions': self.defs, 'tasks': tasks}

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self._snapshot()))

    def editor_snapshot(self, workflow):
        with self.lock:
            snapshot = self._snapshot()
            for task in snapshot['tasks']:
                task['files'] = [dict(item) for item in task['files']]
                if task.get('workflow') and task['workflow'] != workflow and 'node_outputs' in task:
                    task['node_outputs'] = {}
            return snapshot

    def saved_resource(self, account, route):
        parts = urlsplit(route)
        asset = re.fullmatch(r'/api/assets/([a-zA-Z0-9_-]+)/(content|preview|thumbnail)', parts.path)
        query = parse_qs(parts.query)
        view_asset = query.get('asset_id', [''])[0] if parts.path == '/api/view' else ''
        filename = query.get('filename', [''])[0] if parts.path == '/api/view' and query.get('type') in (['output'], ['temp']) else ''
        folder = query.get('subfolder', [''])[0].strip('/')
        requested_path = '/'.join(part for part in (folder, filename) if part)
        kind = query.get('type', [''])[0]
        if not asset and not filename and not view_asset:
            return None

        def matches_view(entry, item):
            name, subfolder = entry.get('filename'), entry.get('subfolder') or ''
            if not isinstance(name, str) or not isinstance(subfolder, str):
                return False
            path = '/'.join(part for part in (subfolder.strip('/'), name) if part)
            reference = entry.get('asset_id') or entry.get('id')
            matches_file = reference == item['asset'] if reference else path == item['name']
            return matches_file and path == requested_path and (entry.get('type') or 'output') == kind

        with self.lock:
            for task in sorted(self.records.values(), key=lambda record: record.get('created', 0), reverse=True):
                if task.get('account') != account:
                    continue
                for item in task['files']:
                    if asset and item['asset'] == asset[1] and (asset[2] == 'content' or item.get('mime', '').startswith('image/')):
                        return task, item
                    if view_asset and item['asset'] == view_asset and item.get('mime', '').startswith('image/'):
                        return task, item
                    output = (task.get('node_outputs') or {}).get(item['node'], {})
                    entries = [entry for values in output.values() if isinstance(values, list) for entry in values if isinstance(entry, dict)] if isinstance(output, dict) else []
                    if filename and (any(matches_view(entry, item) for entry in entries) or (not entries and kind == 'output' and item['name'] == requested_path)):
                        return task, item
        return None

    def start(self, prompt, outputs, target, directory: Path, *, preview=False, request_id=None, workflow=None, sources=None, client_id=None):
        if client_id is not None and (not isinstance(client_id, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', client_id)):
            raise ValueError('运行进度连接编号无效。')
        if request_id is not None:
            if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
                raise ValueError('运行请求编号无效。')
            if request_id in self.records:
                if self.records[request_id].get('account') != self.account:
                    raise ValueError('运行请求所属账号已变化。')
                return request_id
        outputs = validate_outputs(outputs, allow_empty=preview)
        if workflow is not None and (not isinstance(workflow, str) or not workflow or len(workflow) > 1024):
            raise ValueError('工作流来源无效。')
        if sources is not None:
            validate_sources(sources)
            if not isinstance(prompt, dict) or not all(isinstance(value, dict) for value in prompt.values()):
                raise ValueError('结果来源无效。')
            for node, source in sources.items():
                if node not in prompt or source['node'] not in prompt or [source['node'], source['slot']] not in prompt[node].get('inputs', {}).values():
                    raise ValueError('结果来源与工作流不一致。')
        if self.active or any(self.records[identity]['status'] == 'ready' for identity in self.automatic):
            raise ValueError('请先完成当前任务的接收。')
        if self.load_errors:
            raise ValueError('请先核对无法读取的历史任务，避免重复付费；原记录已保留。')
        if any(self.owns(r) and r['job'] is None and r['status'] in {'submitting', 'uncertain'} for r in self.records.values()):
            raise ValueError('仍有提交结果不明的任务，请先在官网核对，避免重复付费。')
        if self.client is None or self.connection != 'connected':
            raise ValueError('请先连接 Comfy Cloud。')
        if not isinstance(prompt, dict) or not prompt or any(not isinstance(v, dict) or v.get('class_type') == 'NexusBlenderOutput' for v in prompt.values()):
            raise ValueError('请先转换为官方支持的工作流。')
        for output in outputs:
            saver = SAVER_BY_MEDIA[output['media']]
            if output['node'] not in prompt or prompt[output['node']].get('class_type') != saver or saver not in self.defs:
                raise ValueError('云端缺少所需的保存节点。')
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, prefix='.nexus-write-check-'):
            pass
        identity = request_id or uuid4().hex
        record = {'id': identity, 'created': time(), 'job': None, 'status': 'submitting', 'outputs': outputs, 'target': target, 'directory': str(directory), 'files': [], 'imported': [], 'bytes': 0, 'message': '', 'preview': preview, 'account': self.account}
        if client_id:
            record['client_id'] = client_id
        if workflow is not None:
            record.update(workflow=workflow, sources=sources or {})
        with self.lock:
            self._save(record)
            if outputs:
                self.automatic.add(identity)
        self._schedule(identity, prompt)
        return identity

    def follow(self, job, workflow, directory):
        if self.client is None or self.connection != 'connected' or not isinstance(job, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', job):
            raise ValueError('请连接原账号后接收助手任务。')
        if not isinstance(workflow, str) or not workflow or len(workflow) > 1024:
            raise ValueError('工作流来源无效。')
        with self.lock:
            existing = next((r for r in self.records.values() if r.get('account') == self.account and r.get('job') == job), None)
            if existing:
                return existing['id']
            identity = uuid4().hex
            directory.mkdir(parents=True, exist_ok=True)
            self._save({'id': identity, 'created': time(), 'job': job, 'status': 'generating', 'outputs': [], 'target': None, 'directory': str(directory), 'files': [], 'imported': [], 'bytes': 0, 'message': '', 'preview': True, 'account': self.account, 'workflow': workflow, 'sources': {}})
        self._schedule(identity)
        return identity

    def prepare_import(self, workflow, source, output, target):
        output = validate_outputs([output])[0]
        if not isinstance(workflow, str) or not workflow or not isinstance(source, dict) or source.get('media') != output['media']:
            raise ValueError('请连接有效的媒体分支，再导入已有结果。')
        validate_sources({output['node']: source})
        candidates = sorted((record for record in self.records.values() if self.account is not None and self.owns(record) and record.get('workflow') == workflow and not record.get('local_import') and record['status'] in {'ready', 'complete', 'import_error'} and record['id'] not in self.active), key=lambda record: record['created'], reverse=True)
        for record in candidates:
            nodes = {node for node, item in record.get('sources', {}).items() if item == source}
            if source.get('slot') == 0 and record.get('sources', {}).get(source.get('node'), {}).get('media') == source['media']:
                nodes.add(source['node'])
            files = [item for item in record['files'] if item['node'] in nodes and output_media(item) == source['media']]
            if files:
                break
        else:
            raise ValueError('这个分支没有已保存的生成结果。请确认连接的是已运行的分支；不会重新生成。')
        node = files[0]['node']
        files = [item for item in files if item['node'] == node]
        if not all(saved_file_valid(item) for item in files):
            raise ValueError('已有结果文件被移动或删除，请先恢复文件；不会重新生成。')
        identity = hashlib.sha256(json.dumps([record['id'], output, target], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]
        if identity not in self.records:
            self._save({'id': identity, 'created': time(), 'job': record['job'], 'status': 'ready', 'outputs': [{**output, 'node': node}], 'target': target, 'directory': record['directory'], 'files': files, 'imported': [], 'bytes': 0, 'message': '已有结果已就绪，等待导入。', 'account': self.account, 'workflow': workflow, 'local_import': True, 'source_task': record['id']})
        return identity

    def resume(self, identity: str, *, job: str | None = None):
        with self.lock:
            if identity not in self.records:
                raise ValueError('找不到此任务。')
            record = self.records[identity]
            if record.get('local_import'):
                raise ValueError('这是已有结果的本机导入，请使用导入按钮，不需要接收或生成新任务。')
            if not self.owns(record):
                raise ValueError('请连接创建此任务的原账号，再继续接收。')
            if self.client is None or self.connection != 'connected':
                raise ValueError('请先重新连接 Comfy Cloud。')
            if job:
                if record['job'] or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', job):
                    raise ValueError('任务编号无效或已经记录。')
            if not record['job'] and not job:
                raise ValueError('提交结果不明，请先在官网核对任务编号；不会重新生成。')
            self._schedule(identity, recovered_job=job)

    def cancel(self, identity):
        with self.lock:
            record = self.records.get(identity)
            if record is None or record.get('account') != self.account or identity not in self.active or record['status'] not in {'submitting', 'generating'} or not record.get('job') or self.client is None:
                raise ValueError('此任务当前不能取消。')
            client, job = self.client, record['job']
            self._update(identity, message='正在请求官网取消任务。')
        def work():
            try:
                client.cancel(job)
            except (OSError, ValueError) as exc:
                with self.lock:
                    current = self.records.get(identity)
                    if (
                        self.stop.is_set()
                        or identity not in self.active
                        or current is None
                        or current['status'] not in {'submitting', 'generating'}
                    ):
                        return
                    try:
                        self._update(identity, message=str(exc))
                    except OSError:
                        pass
        Thread(target=work, name='NexusComfyCancel', daemon=True).start()

    def confirm_absent(self, identity: str):
        with self.lock:
            record = self.records.get(identity)
            if record is None or not self.owns(record) or record['job'] is not None or identity in self.active or record['status'] not in {'submitting', 'uncertain'}:
                raise ValueError('此任务不属于待核对的提交。')
            self._update(identity, status='failed', message='用户已核对官网未创建此任务。')

    def confirm_download(self, identity: str):
        with self.lock:
            record = self.records.get(identity)
            if record is None or not self.owns(record) or record['status'] != 'download_confirmation':
                raise ValueError('此任务无需下载确认。')
            self.approved[identity] = record['download_bytes']
        self.resume(identity)

    def _schedule(self, identity, prompt=None, recovered_job=None):
        with self.lock:
            if identity in self.active:
                return
            self.active.add(identity)
            client = self.client

        def work():
            try:
                self._receive(identity, client, prompt, recovered_job)
            except Exception as exc:
                status = 'uncertain' if self.records[identity]['job'] is None else 'receive_error'
                if prompt is not None and isinstance(exc, CloudHTTPError) and exc.status in {400, 401, 402, 403, 404, 429} and self.records[identity]['job'] is None:
                    status = 'failed'
                message = str(exc) if isinstance(exc, ValueError) else '接收中断，文件和已知任务编号已保留；请检查网络和磁盘后继续接收。'
                try:
                    self._update(identity, status=status, message=message)
                except OSError:
                    self.records[identity]['message'] = '任务记录无法写入磁盘，请先恢复磁盘可写状态；不要重新生成。'
            finally:
                with self.lock:
                    self.active.discard(identity)
        self.pool.submit(work)

    def _receive(self, identity, client, prompt, recovered_job=None):
        record = self.records[identity]
        if recovered_job:
            recovered = client.job(recovered_job)
            if not isinstance(recovered, dict) or recovered.get('id') != recovered_job:
                raise ValueError('官网任务编号不匹配，请核对后重新填写。')
            self._update(identity, job=recovered_job, job_url='/api/v2/jobs/' + quote(recovered_job))
            if isinstance(recovered.get('urls'), dict) and isinstance(recovered['urls'].get('self'), str):
                self._update(identity, job_url=recovered['urls']['self'])
        if prompt is not None:
            job = client.submit(prompt, identity, **({'client_id': record['client_id']} if record.get('client_id') else {}))
            if not isinstance(job, dict) or not isinstance(job.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', job['id']):
                raise ValueError('提交结果不明，请到官网核对任务；不要重复生成。')
            self._update(identity, job=job['id'], job_url='/api/v2/jobs/' + quote(job['id']))
            if isinstance(job.get('urls'), dict) and isinstance(job['urls'].get('self'), str):
                self._update(identity, job_url=job['urls']['self'])
        while not self.stop.is_set():
            record = self.records[identity]
            job = client.job(record['job'], record.get('job_url'))
            if not isinstance(job, dict) or job.get('id') != record['job']:
                raise ValueError('官方返回了不匹配的任务。')
            status = job.get('status')
            progress = job.get('progress')
            if progress is not None and (not isinstance(progress, dict) or type(progress.get('value')) not in {int, float} or not 0 <= progress['value'] <= 1):
                raise ValueError('官方返回的任务进度无效。')
            if status in {'failed', 'canceled', 'expired'}:
                self._update(identity, status='failed', message='云端任务失败、取消或已过期；未重新生成。')
                return
            if status == 'succeeded':
                break
            if status not in {'queued', 'running', 'canceling'}:
                raise ValueError('官方返回了未知任务状态，请核对任务；未重新生成。')
            self._update(identity, status='generating', progress=progress)
            if self.stop.wait(2):
                return
        if self.stop.is_set():
            return
        recovered_sources = {'sources': validate_sources(job['sources'])} if not record.get('sources') and job.get('sources') else {}
        self._update(identity, status='downloading', message='', progress=None, node_outputs=job.get('node_outputs') or {}, **recovered_sources)
        expected = {o['node']: o for o in record['outputs']}
        if not isinstance(job.get('outputs'), list) or any(not isinstance(o, dict) for o in job['outputs']):
            raise ValueError('云端结果资料不完整。')
        results = [o for o in job['outputs'] if record.get('preview') is True or o.get('node_id') in expected]
        if any(not any(r['node_id'] == node for r in results) for node in expected):
            raise ValueError('任务未返回每个 Blender 输出节点的文件。')
        for output in results:
            if not isinstance(output.get('node_id'), str) or not all(isinstance(output.get(key), str) and output[key] for key in ('id', 'name', 'url')) or type(output.get('size_bytes')) is not int or output['size_bytes'] <= 0:
                raise ValueError('云端结果资料不完整，未开始下载。')
        valid_files = [f for f in record['files'] if saved_file_valid(f)]
        remaining = [o for o in results if not any(f['asset'] == o['id'] and f['node'] == o['node_id'] and f['size'] == o['size_bytes'] for f in valid_files)]
        available_assets = {f['asset']: f for f in valid_files}
        total = sum({o['id']: o['size_bytes'] for o in remaining if o.get('id') not in available_assets}.values())
        full_size = sum({o['id']: o['size_bytes'] for o in results}.values())
        required = max(full_size, total) if full_size > DOWNLOAD_LIMIT and identity not in self.approved else total
        allowance = self.approved.get(identity, max(0, DOWNLOAD_LIMIT - self.downloaded))
        if required > allowance:
            self._update(identity, status='download_confirmation', message='本任务或本次累计下载超过 1 GiB，请确认大小和保存位置后再下载。', download_bytes=required)
            return
        allocated = {f['path']: f['asset'] for f in record['files']}
        for output in results:
            asset = output.get('id')
            record = self.records[identity]
            if any(f['asset'] == asset and f['node'] == output['node_id'] and f['size'] == output['size_bytes'] for f in valid_files):
                continue
            node_folder = hashlib.sha256(output['node_id'].encode()).hexdigest()[:16]
            name = output['name']
            path = contained_path(Path(record['directory']), identity + '/' + node_folder + '/' + name)
            if str(path) in allocated and allocated[str(path)] != asset:
                raise ValueError('同一输出包含同名不同文件，未覆盖作品。')
            allocated[str(path)] = asset
            reusable = available_assets.get(asset)
            if not path.exists() and reusable:
                if reusable['size'] != output['size_bytes'] or not saved_file_valid(reusable):
                    raise ValueError('云端结果资料或已有素材不一致。')
                path.parent.mkdir(parents=True, exist_ok=True)
                link_exclusive(Path(reusable['path']), path)
                size = 0
            else:
                if path.exists():
                    raise ValueError('目标位置已有未核实的文件，未覆盖作品。')
                size = client.download(output, path, allowance, on_bytes=lambda size: self._received_bytes(size, identity))
                allowance -= size
            item = {'asset': asset, 'node': output['node_id'], 'path': str(path), 'name': output['name'], 'size': output['size_bytes'], 'sha256': file_digest(path), 'mime': output.get('mime_type') or mimetypes.guess_type(output['name'])[0] or 'application/octet-stream'}
            available_assets[asset] = item
            valid_files.append(item)
            files = [f for f in record['files'] if not (f['asset'] == asset and f['node'] == output['node_id'])]
            self._update(identity, files=[*files, item], bytes=record['bytes'] + size)
        self._update(identity, status='ready' if record['outputs'] else 'complete', message='文件已保存，等待导入。' if record['outputs'] else '运行完成，结果已保存。')

    def _received_bytes(self, size: int, identity: str | None = None):
        with self.lock:
            self.downloaded += size
            if identity in self.approved:
                self.approved[identity] = max(0, self.approved[identity] - size)
