# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import re
import secrets
import webbrowser
import zlib
from contextlib import nullcontext
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, RLock, Thread
from time import monotonic, time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .auth_store import AuthStore

ORIGIN = 'https://cloud.comfy.org'
CLIENT_ID = 'comfy-local-web'
_REFRESH_LOCK = RLock()
_STORE_LOCK = RLock()
_store_generation = 0
# Agent access for the native client is server-gated. The panel also needs
# workflow and settings grants; preserve the server's own Agent refusals.
AGENT_SCOPES = frozenset({'comfy-cloud:workflows:write', 'comfy-cloud:settings:read', 'comfy-cloud:settings:write'})
SCOPES = 'comfy-cloud:user:read comfy-cloud:billing:read comfy-cloud:jobs:read comfy-cloud:jobs:write comfy-cloud:assets:read comfy-cloud:assets:write comfy-cloud:files:read comfy-cloud:files:write comfy-cloud:workflows:read comfy-cloud:agent:write ' + ' '.join(sorted(AGENT_SCOPES))


def granted_scopes(token):
    try:
        segment = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + '=' * (-len(segment) % 4)))
        scope = claims.get('scope', '')
        return set(scope.split()) if isinstance(scope, str) else set()
    except (ValueError, IndexError, AttributeError):
        return set()


def execution_authorized(token):
    try:
        segment = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + '=' * (-len(segment) % 4)))
        return {'comfy-cloud:jobs:read', 'comfy-cloud:jobs:write'}.issubset(claims.get('scope', '').split())
    except (ValueError, IndexError, AttributeError):
        return False


class OAuthError(ValueError):
    def __init__(self, code, description=''):
        self.code = code
        super().__init__(authorization_error(code, description))


class CloudRequestError(ValueError):
    def __init__(self, status):
        self.status = status
        messages = {401: '账号授权或 API 密钥已失效，请重新连接。', 403: '当前身份没有访问权限，请检查授权及套餐。', 429: '官网请求过于频繁，请稍后重试。'}
        super().__init__(messages.get(status, f'官网暂时无法完成请求（HTTP {status}），请稍后重试。'))


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def authorization_error(code, description='') -> str:
    code = code if isinstance(code, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', code) else 'oauth_error'
    text = {
        'access_denied': '官网未授予本次授权',
        'invalid_scope': '官网不接受请求的授权范围',
        'unauthorized_client': '官网不允许此客户端进行账号授权',
        'invalid_client': '官网无法识别此授权客户端',
        'invalid_grant': '授权已过期或失效，请重新登录',
    }.get(code, '官网授权失败')
    if isinstance(description, str):
        description = re.sub(r'https?://\S+', '[链接已省略]', description).replace('\r', ' ').replace('\n', ' ')[:300]
    else:
        description = ''
    return f'{text}（{code}）' + (f'：{description}' if description else '')


def read_cloud_json(response):
    try:
        if response.headers.get('Content-Encoding', '').lower() == 'gzip':
            with gzip.GzipFile(fileobj=response) as decoded:
                return json.load(decoded)
        return json.load(response)
    except (EOFError, IncompleteRead, gzip.BadGzipFile, zlib.error):
        raise ValueError('官网响应不完整或已损坏，请检查网络后重试。') from None


def cloud_request(path: str, body: dict | None = None, *, form=False, token='', compressed=False, api_key=False) -> dict:
    headers = {'Accept': 'application/json'}
    if compressed:
        headers['Accept-Encoding'] = 'gzip'
    encoded = None
    if body is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        encoded = urlencode(body).encode() if form else json.dumps(body).encode()
    if token:
        headers['Authorization'] = 'Bearer ' + token
        if api_key:
            headers['X-API-Key'] = token
    request = Request(ORIGIN + path, data=encoded, headers=headers)
    try:
        with build_opener(NoRedirects()).open(request, timeout=20) as response:
            data = read_cloud_json(response)
    except HTTPError as exc:
        try:
            detail = read_cloud_json(exc)
        except (ValueError, OSError):
            detail = {}
        finally:
            exc.close()
        if path == '/oauth/token' and isinstance(detail, dict) and isinstance(detail.get('error'), str):
            description = detail.get('error_description', '')
            if isinstance(description, str):
                for secret in (token, *(body or {}).values()):
                    if isinstance(secret, str) and secret:
                        description = description.replace(secret, '[已隐藏]')
            raise OAuthError(detail['error'], description) from None
        raise CloudRequestError(exc.code) from None
    if not isinstance(data, dict):
        raise ValueError('官网响应格式无效。')
    return data


def credentials(value: dict):
    access, refresh, duration = value.get('access_token'), value.get('refresh_token'), value.get('expires_in')
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh or type(duration) not in {int, float} or not math.isfinite(duration) or duration <= 0 or str(value.get('token_type')).lower() != 'bearer':
        raise ValueError('官网返回的授权凭据不完整。')
    try:
        segment = access.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + '=' * (-len(segment) % 4)))
    except (ValueError, IndexError, UnicodeError):
        raise ValueError('官网返回的账号资料无效。') from None
    if not isinstance(claims, dict) or not isinstance(claims.get('sub'), str) or not claims['sub']:
        raise ValueError('官网返回的账号资料无效。')
    state = {'status': 'signed_in', 'userId': claims['sub']}
    for source, target in (('email', 'email'), ('workspace_id', 'workspaceId')):
        if isinstance(claims.get(source), str) and claims[source]:
            state[target] = claims[source]
    return state, access, refresh, time() + duration


def callback_handler(state: str, capture: dict):
    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query, keep_blank_values=True)
            valid = not parts.scheme and not parts.netloc and not parts.fragment and parts.path == '/' and self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}' and query.get('state') == [state]
            code, error = query.get('code', []), query.get('error', [])
            accepted = valid and ((len(code) == 1 and 0 < len(code[0]) <= 4096 and not error) or (len(error) == 1 and bool(error[0]) and not code))
            if accepted and not capture:
                capture.update({'code': code[0]} if code else {
                    'error': error[0], 'description': query.get('error_description', [''])[0],
                })
            message = '已收到授权回复，请返回 Blender 查看最终登录结果。可以关闭此页面。' if accepted else '授权回复无效，请返回官网继续登录。'
            body = ('<!doctype html><meta charset="utf-8"><title>Nexus Comfy</title><h1>Nexus Comfy</h1><p>' + message + '</p>').encode()
            self.send_response(200 if accepted else 400)
            for name, value in {
                'Content-Type': 'text/html; charset=utf-8', 'Content-Length': str(len(body)),
                'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                'Content-Security-Policy': "default-src 'none'",
            }.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass
    return Callback


class CloudAuth:
    def __init__(self, *, allowed=lambda: True, open_browser=webbrowser.open, store=None):
        self.allowed, self.open_browser = allowed, open_browser
        self.store = store if store is not None else AuthStore()
        self.store_lock = _STORE_LOCK
        self.lock = RLock()
        self.worker: Thread | None = None
        self.cancelled = Event()
        self.closed = False
        self.generation = 0
        self.state = {'status': 'signed_out'}
        self.pending, self.message, self.stage = False, '', 'idle'
        self.access = self.refresh = ''
        self.expires = 0
        self.retry_after = 0
        self.snapshot_revision = 0

    def snapshot(self):
        with self.lock:
            self.snapshot_revision += 1
            return {'state': dict(self.state), 'pending': self.pending, 'message': self.message, 'stage': self.stage, 'canRun': execution_authorized(self.access), 'scopes': sorted(granted_scopes(self.access)), 'generation': self.generation, 'revision': self.snapshot_revision}

    def _begin(self, stage):
        if self.closed or not self.allowed():
            raise ValueError('Blender 当前禁止联网或登录服务已关闭。')
        if self.pending:
            raise ValueError('正在登录，请先完成或取消当前登录。')
        self.generation += 1
        self.cancelled = Event()
        self.pending, self.message, self.stage = True, '', stage
        return self.generation, self.cancelled

    def _stage(self, generation, stage):
        with self.lock:
            if generation == self.generation:
                self.stage = stage

    def _work(self, generation, operation, refreshing, store_generation):
        global _store_generation
        with self.lock:
            previous = (dict(self.state), self.access, self.refresh, self.expires)
        try:
            with self.lock:
                if generation != self.generation or self.closed:
                    return
                if not self.allowed():
                    raise ValueError('Blender 当前禁止联网。')
            value = operation()
            if value is None:
                with self.lock:
                    if generation != self.generation or self.closed:
                        return
                if previous[0].get('status') == 'signed_in':
                    raise OAuthError('invalid_grant')
                self._stage(generation, 'idle')
                return
            identity, access, refresh, expires = credentials(value)
            if refreshing:
                # Persist rotated tokens before account verification: a temporary
                # verification failure must not leave an invalidated token on disk.
                with self.store_lock:
                    with self.lock:
                        current = generation == self.generation and not self.closed
                        # A completed refresh remains useful after cancel/close,
                        # unless logout or newer credentials superseded it.
                        if not current and store_generation != _store_generation:
                            return
                    self.store.save(refresh)
                    with self.lock:
                        _store_generation += 1
            with self.lock:
                if generation != self.generation or self.closed:
                    return
                if not self.allowed():
                    raise ValueError('Blender 当前禁止联网。')
            self._stage(generation, 'verifying')
            profile = cloud_request('/api/user', token=access)
            if 'email' not in identity and isinstance(profile.get('email'), str):
                identity['email'] = profile['email']
            if not refreshing:
                with self.store_lock:
                    with self.lock:
                        if generation != self.generation or self.closed:
                            return
                        before_save = _store_generation
                    self.store.save(refresh)
                    rollback = False
                    with self.lock:
                        if generation != self.generation or self.closed:
                            rollback = _store_generation == before_save
                        else:
                            _store_generation += 1
                            self.state, self.access, self.refresh, self.expires = identity, access, refresh, expires
                            self.stage = 'signed_in'
                            self.retry_after = 0
                            return
                    if rollback:
                        try:
                            if previous[2]:
                                self.store.save(previous[2])
                            else:
                                self.store.delete()
                        except ValueError:
                            pass
                return
            with self.lock:
                if generation != self.generation or self.closed:
                    return
                self.state, self.access, self.refresh, self.expires = identity, access, refresh, expires
                self.stage = 'signed_in'
                self.retry_after = 0
        except Exception as exc:
            if refreshing and isinstance(exc, OAuthError) and exc.code == 'invalid_grant':
                try:
                    with self.store_lock:
                        with self.lock:
                            current = generation == self.generation and not self.closed and store_generation == _store_generation
                        if current:
                            self.store.delete()
                except ValueError as storage_error:
                    exc = storage_error
            with self.lock:
                if generation == self.generation:
                    self.message = str(exc) if isinstance(exc, ValueError) else '登录未完成，请检查网络后重试。'
                    self.stage = 'failed'
                    transient = isinstance(exc, OSError) or (isinstance(exc, CloudRequestError) and (exc.status == 429 or exc.status >= 500)) or (isinstance(exc, OAuthError) and exc.code in {'server_error', 'temporarily_unavailable'})
                    if refreshing and transient and previous[0].get('status') == 'signed_in':
                        self.state, self.access, self.refresh, self.expires = previous
                        self.retry_after = monotonic() + 15
                    elif not refreshing and previous[3] > time():
                        self.state, self.access, self.refresh, self.expires = previous
                    else:
                        self.state = {'status': 'signed_out'}
                        self.access = self.refresh = ''
                        self.expires = 0
        finally:
            with self.lock:
                if generation == self.generation:
                    self.pending = False

    def _submit(self, generation, operation, *, refreshing=False):
        def work():
            with _REFRESH_LOCK if refreshing else nullcontext():
                self._work(generation, operation, refreshing, _store_generation)
        self.worker = Thread(target=work, name='NexusComfyAuth', daemon=True)
        self.worker.start()

    def start(self):
        with self.lock:
            if self.pending:
                return
            generation, cancelled = self._begin('opening')
            self._submit(generation, lambda: self._login(generation, cancelled))

    def restore(self):
        with self.lock:
            if self.pending or self.state['status'] == 'signed_in':
                return
            generation, _ = self._begin('restoring')
            self._submit(generation, lambda: self._restore(generation), refreshing=True)

    def _restore(self, generation):
        with self.store_lock:
            refresh = self.store.load()
        with self.lock:
            if generation != self.generation or self.closed:
                return None
            if not self.allowed():
                raise ValueError('Blender 当前禁止联网。')
        return self._refresh(refresh) if refresh else None

    @staticmethod
    def _refresh(refresh):
        return cloud_request('/oauth/token', {
            'grant_type': 'refresh_token', 'client_id': CLIENT_ID,
            'refresh_token': refresh, 'resource': ORIGIN + '/api',
        }, form=True)

    def _login(self, generation, cancelled):
        client = CLIENT_ID
        verifier, state = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        capture = {}
        with HTTPServer(('127.0.0.1', 0), callback_handler(state, capture)) as server:
            server.timeout = 0.25
            redirect = f'http://127.0.0.1:{server.server_port}/'
            url = ORIGIN + '/oauth/authorize?' + urlencode({
                'client_id': client, 'redirect_uri': redirect, 'response_type': 'code',
                'code_challenge': challenge, 'code_challenge_method': 'S256',
                'state': state, 'resource': ORIGIN + '/api', 'scope': SCOPES,
            })
            if cancelled.is_set() or not self.allowed():
                raise ValueError('登录已取消。')
            self._stage(generation, 'waiting')
            if not self.open_browser(url):
                raise ValueError('无法打开系统浏览器，请检查默认浏览器设置。')
            deadline = monotonic() + 300
            while not capture and not cancelled.is_set() and self.allowed() and monotonic() < deadline:
                server.handle_request()
        if cancelled.is_set():
            raise ValueError('登录已取消。')
        if capture.get('error'):
            raise ValueError(authorization_error(capture['error'], capture['description']))
        if not capture.get('code') or not self.allowed():
            raise ValueError('登录已超时或联网已关闭，请重试。')
        self._stage(generation, 'exchanging')
        return cloud_request('/oauth/token', {
            'grant_type': 'authorization_code', 'client_id': client,
            'redirect_uri': redirect, 'code': capture['code'], 'code_verifier': verifier,
            'resource': ORIGIN + '/api',
        }, form=True)

    def token(self, workspace: str):
        with self.lock:
            if self.state.get('workspaceId') != workspace or self.state['status'] != 'signed_in':
                return {'token': None, **self.snapshot()}
            return {'token': self.access_token(), **self.snapshot()}

    def access_token(self):
        with self.lock:
            if self.state['status'] != 'signed_in':
                raise ValueError('请先登录账号。')
            if self.closed or not self.allowed():
                raise ValueError('Blender 当前禁止联网或登录服务已关闭。')
            if self.expires > time() + 60:
                return self.access
            if monotonic() < self.retry_after:
                return self.access if self.expires > time() else None
            if not self.pending:
                generation, _ = self._begin('refreshing')
                self._submit(generation, lambda: self._restore(generation), refreshing=True)
            return None

    def sign_out(self):
        global _store_generation
        with self.lock:
            _store_generation += 1
            self._cancel()
        with self.store_lock:
            self.store.delete()
        with self.lock:
            self._clear()

    def _cancel(self):
        self.generation += 1
        self.cancelled.set()
        self.pending = False

    def _clear(self):
        self.message, self.stage = '', 'idle'
        self.state = {'status': 'signed_out'}
        self.access = self.refresh = ''
        self.expires = 0
        self.retry_after = 0

    def cancel(self):
        with self.lock:
            self._cancel()
            if self.state.get('status') != 'signed_in' or self.expires <= time():
                self._clear()
            else:
                self.message, self.stage = '已取消本次授权，保留原有效登录。', 'signed_in'

    def close(self):
        with self.lock:
            self.closed = True
            self.cancel()
            self._clear()
