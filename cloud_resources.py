# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Authenticated, bounded reads of the official model and media library."""

from __future__ import annotations

import gzip
import json
import re
import zlib
from collections import OrderedDict
from http.client import HTTPException
from threading import RLock, Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4

from .cloud_auth import NoRedirects, ORIGIN
from .output_tasks import CloudRedirects

READ_LIMIT = 64 * 1024 * 1024
JSON_LIMIT = 16 * 1024 * 1024


def normalize_assets(value):
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if isinstance(result.get('assets'), list):
        result['assets'] = [normalize_assets(asset) for asset in result['assets']]
    if isinstance(result.get('id'), str):
        if not isinstance(result.get('hash'), str):
            result.pop('hash', None)
            if isinstance(result.get('asset_hash'), str):
                result['hash'] = result['asset_hash']
    return result


def agent_resource_route(path):
    return bool(re.fullmatch(r'/api/agent/(?:identity|run-mode|threads(?:/[a-zA-Z0-9_-]+/messages)?)', path) or re.fullmatch(r'/api/workflows(?:/[a-zA-Z0-9_-]+)?', path) or re.fullmatch(r'/api/global-settings/[a-zA-Z0-9_.-]+', path) or path in {'/api/workspaces', '/api/workspaces/current', '/api/billing/status', '/api/billing/capabilities'})


def resource_route(route):
    if not isinstance(route, str) or len(route) > 8192:
        raise ValueError('云端资源地址无效。')
    parts = urlsplit(route)
    path = parts.path
    if parts.scheme or parts.netloc or parts.fragment or not path.startswith('/api/') or '%' in path or '\\' in path or any(part in {'.', '..'} for part in path.split('/')):
        raise ValueError('仅允许读取官网资源。')
    media = path == '/api/view' or bool(re.fullmatch(r'/api/assets/[a-zA-Z0-9_-]+/(content|preview|thumbnail)', path))
    if not media and not (agent_resource_route(path) or
        path in {'/api/features', '/api/assets', '/api/experiment/models', '/api/jobs', '/api/queue', '/api/history', '/api/global_subgraphs', '/api/files/mask-layers', '/api/tags', '/api/user', '/api/billing/balance'}
        or re.fullmatch(r'/api/assets/[a-zA-Z0-9_-]+', path)
        or re.fullmatch(r'/api/experiment/models/[a-zA-Z0-9_-]+', path)
        or re.fullmatch(r'/api/jobs/[a-zA-Z0-9_-]+(?:/assets)?', path)
        or re.fullmatch(r'/api/global_subgraphs/[a-zA-Z0-9_.-]+', path)
    ):
        raise ValueError('此云端资源接口尚未接入。')
    query = parse_qsl(parts.query, keep_blank_values=True)
    if any(key.lower() in {'token', 'access_token', 'api_key', 'authorization'} for key, _ in query):
        raise ValueError('资源地址不能携带登录凭据。')
    return path + ('?' + urlencode(query) if query else ''), media


def read_resource(route, token, *, api_key=False, timeout=30):
    route, media = resource_route(route)
    headers = {'Authorization': 'Bearer ' + token, 'Accept-Encoding': 'gzip'}
    if api_key:
        headers['X-API-Key'] = token
    status = 200
    try:
        response = build_opener(CloudRedirects() if media else NoRedirects()).open(Request(ORIGIN + route, headers=headers), timeout=timeout)
    except HTTPError as exc:
        if agent_resource_route(urlsplit(route).path):
            response, status = exc, exc.code
        else:
            exc.close()
            messages = {401: '账号授权或 API 密钥已失效，请重新连接。', 403: '当前授权不能读取此云端资源。', 404: '官网资源不存在或当前账号无权访问。'}
            return {'status': exc.code, 'mime': 'application/json', 'data': json.dumps({'error': messages.get(exc.code, f'官网资源读取失败（HTTP {exc.code}）。')}, ensure_ascii=False).encode()}
    with response:
        limit = READ_LIMIT if media else JSON_LIMIT
        length = response.headers.get('Content-Length')
        if length and int(length) > limit:
            raise ValueError('素材过大，未自动下载。请先选择较小的预览。')
        if response.headers.get('Content-Encoding', '').lower() == 'gzip':
            with gzip.GzipFile(fileobj=response) as decoded:
                data = decoded.read(limit + 1)
        else:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError('素材过大，未自动下载。请先选择较小的预览。')
        mime = response.headers.get_content_type()
    if not media:
        try:
            if not data or not data.strip():
                raise ValueError('empty response')
            value = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            if status >= 400:
                messages = {401: '账号授权或 API 密钥已失效，请重新连接。', 403: '当前授权不能读取此云端资源。', 404: '官网资源不存在或当前账号无权访问。'}
                return {'status': status, 'mime': 'application/json', 'data': json.dumps({'error': messages.get(status, f'官网资源读取失败（HTTP {status}）。')}, ensure_ascii=False).encode()}
            raise ValueError('官网返回的数据格式无效，请稍后重试。') from None
        if urlsplit(route).path.startswith('/api/assets'):
            value = normalize_assets(value)
        if urlsplit(route).path == '/api/features':
            if not isinstance(value, dict):
                raise ValueError('官网资源能力资料无效。')
            balance = value.get('free_tier_balance')
            agent = value.get('agent')
            value = {key: value[key] for key in ('assets', 'supports_model_type_tags', 'internal_models_visible') if isinstance(value.get(key), bool)}
            if isinstance(agent, dict) and agent.get('state') == 'ready':
                value['agent'] = {'state': 'ready'}
            if isinstance(balance, dict) and all(type(balance.get(key)) is int and balance[key] >= 0 for key in ('allowance', 'remaining', 'used')) and balance['remaining'] == max(0, balance['allowance'] - balance['used']):
                value['free_tier_balance'] = {key: balance[key] for key in ('allowance', 'remaining', 'used')}
        data = json.dumps(value, ensure_ascii=False).encode()
        mime = 'application/json'
    elif not (mime.startswith(('image/', 'video/', 'audio/')) or mime in {'application/octet-stream', 'model/gltf-binary', 'model/gltf+json', 'model/stl', 'application/sla'}):
        raise ValueError('官网未返回可显示的素材。')
    return {'status': status, 'mime': mime, 'data': data}


class CloudResources:
    def __init__(self, *, allowed=lambda: True):
        self.allowed = allowed
        self.lock = RLock()
        self.account = None
        self.generation = 0
        self.closed = False
        self.jobs = OrderedDict()

    def request(self, account, token, route, *, api_key=False, refresh=False):
        route, media = resource_route(route)
        background = media or route.split('?', 1)[0].startswith('/api/global_subgraphs')
        with self.lock:
            if self.closed:
                raise ValueError('云端资源服务已关闭。')
            if not self.allowed():
                raise ValueError('Blender 当前禁止联网。')
            if account != self.account:
                self.generation += 1
                self.account, self.jobs = account, OrderedDict()
            now = monotonic()
            if refresh and route in self.jobs and not self.jobs[route].get('pending'):
                del self.jobs[route]
            for key, item in list(self.jobs.items()):
                if not item.get('pending') and item['expires'] <= now:
                    del self.jobs[key]
            if route in self.jobs:
                self.jobs.move_to_end(route)
                return {key: value for key, value in self.jobs[route].items() if key not in {'invalidated', 'background'}}
            pending = [item for item in self.jobs.values() if item.get('pending')]
            if len(pending) >= 4 or (background and sum(item['background'] for item in pending) >= 3):
                return {'pending': True, 'queued': True}
            while len(self.jobs) >= 16 or sum(len(item.get('data', b'')) for item in self.jobs.values()) >= READ_LIMIT:
                oldest = next((key for key, item in self.jobs.items() if not item.get('pending')), None)
                if oldest is None:
                    return {'pending': True, 'queued': True}
                del self.jobs[oldest]
            self.jobs[route] = {'pending': True, 'background': background}
            Thread(target=self._load, args=(self.generation, route, token, api_key), name='NexusComfyResources', daemon=True).start()
            return {'pending': True}

    def _load(self, generation, route, token, api_key):
        for attempt, timeout in enumerate((30, 15)):
            with self.lock:
                if self.closed or generation != self.generation:
                    return
                if self.jobs.get(route, {}).get('invalidated'):
                    del self.jobs[route]
                    return
            try:
                if not self.allowed():
                    raise ValueError('Blender 当前禁止联网。')
                result = read_resource(route, token, api_key=api_key, timeout=timeout)
            except (ValueError, OSError, EOFError, HTTPException, zlib.error) as exc:
                cause = exc.reason if isinstance(exc, URLError) else exc
                if isinstance(cause, TimeoutError):
                    if attempt == 0:
                        continue
                    result = {'status': 504, 'error': '官网资源读取超时，请重试。'}
                else:
                    result = {'error': str(exc) if isinstance(exc, ValueError) else '无法读取官网素材，请检查网络后重试。'}
            break
        with self.lock:
            if not self.closed and generation == self.generation:
                if self.jobs.get(route, {}).get('invalidated'):
                    del self.jobs[route]
                    return
                ttl = 2 if urlsplit(route).path.startswith(('/api/jobs', '/api/queue', '/api/history')) else 60
                self.jobs[route] = {**result, 'cache_id': uuid4().hex, 'expires': monotonic() + (ttl if result.get('status') == 200 else 5)}

    def close(self):
        with self.lock:
            self.closed = True
            self.generation += 1
            self.jobs.clear()

    def invalidate(self, operation_route=None):
        with self.lock:
            if operation_route is None:
                self.generation += 1
                self.jobs.clear()
                return
            path = urlsplit(operation_route).path
            prefixes = ('/api/jobs', '/api/v2/jobs', '/api/queue', '/api/history') if path == '/api/queue' or path.startswith(('/api/jobs/', '/api/v2/jobs/')) else ('/api/assets', '/api/view', '/api/files/mask-layers', '/api/tags', '/api/experiment/models')
            for route, item in list(self.jobs.items()):
                resource_path = urlsplit(route).path
                if path in {'/api/upload/image', '/api/upload/mask'}:
                    query = dict(parse_qsl(urlsplit(route).query))
                    if resource_path.startswith('/api/experiment/models') or (resource_path == '/api/assets' and 'models' in query.get('include_tags', '').split(',')):
                        continue
                if any(resource_path == prefix or resource_path.startswith(prefix + '/') for prefix in prefixes):
                    if item.get('pending'):
                        item['invalidated'] = True
                    else:
                        del self.jobs[route]
