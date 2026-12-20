# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Download and cache the signed-in account's official node definitions."""

from __future__ import annotations

import hashlib
import json
import math
import zlib
from http.client import HTTPException
from pathlib import Path
from threading import RLock, Thread
from time import time
from uuid import uuid4

from .cloud_auth import cloud_request
from .output_tasks import SAVERS
from .storage import read_object, write_object

CACHE_SECONDS = 24 * 60 * 60


def validate_definitions(value):
    if not isinstance(value, dict) or not value or any(
        not isinstance(name, str) or not isinstance(definition, dict)
        or not isinstance(definition.get('name'), str) or not definition['name']
        or not isinstance(definition.get('input'), dict)
        or not isinstance(definition.get('output'), list)
        for name, definition in value.items()
    ):
        raise ValueError('官网节点资料不完整，未替换已有缓存。')
    return value


class NodeCatalog:
    def __init__(self, root: Path, *, allowed=lambda: True):
        self.root = root
        self.allowed = allowed
        self.lock = RLock()
        self.worker: Thread | None = None
        self.generation = 0
        self.closed = False
        self.account = None
        self.refresh_id = ''
        self.state = {}
        self.savers = {}
        self.verified_online = False

    def request(self, account: str, token: str, *, refresh_id=''):
        with self.lock:
            if self.closed:
                raise ValueError('节点资料服务已关闭。')
            if account != self.account:
                self.generation += 1
                self.account, self.refresh_id, self.state = account, '', {}
            if self.state.get('pending'):
                return dict(self.state)
            force = bool(refresh_id and refresh_id != self.refresh_id)
            expired = time() >= self.state.get('validUntil', float('inf'))
            if not self.state or force or expired:
                self.refresh_id = refresh_id
                self.generation += 1
                generation = self.generation
                self.state = {'pending': True}
                self.worker = Thread(target=self._load, args=(generation, account, token, force),
                                     name='NexusComfyNodes', daemon=True)
                self.worker.start()
            return dict(self.state)

    def saver_definitions(self, account, token, *, verify=False):
        refresh_id = uuid4().hex if verify else ''
        with self.lock:
            state = self.request(account, token, refresh_id=refresh_id)
            generation = self.generation
            worker = self.worker if state.get('pending') else None
        if worker is not None:
            worker.join()
        with self.lock:
            if self.closed or generation != self.generation:
                raise ValueError('账号已变化，请重新连接。')
            if not self.verified_online and (not self.state.get('path') or self.state.get('warning')):
                raise ValueError(self.state.get('error') or self.state.get('warning') or '无法核对云端节点资料。')
            return dict(self.savers), self.verified_online

    def _load(self, generation, account, token, force):
        path = self.root / (hashlib.sha256(account.encode()).hexdigest() + '.json')
        cached = None
        online_savers = None
        result = {'error': '无法获取或保存官方节点资料，请检查网络和缓存目录权限。', 'validUntil': time() + 60}
        try:
            try:
                cached = read_object(path)
                validate_definitions(cached.get('definitions'))
                if not isinstance(cached.get('checked'), (int, float)) or not math.isfinite(cached['checked']) or not isinstance(cached.get('version'), str):
                    raise ValueError('缓存时间无效。')
            except (ValueError, OSError):
                cached = None
            warning = ''
            if force or cached is None or time() - cached['checked'] >= CACHE_SECONDS:
                try:
                    with self.lock:
                        if self.closed or generation != self.generation:
                            return
                    if not self.allowed():
                        raise ValueError('Blender 当前禁止联网，正在使用已缓存的节点资料。')
                    definitions = validate_definitions(cloud_request('/api/object_info', token=token, compressed=True,
                        **({'api_key': True} if account.startswith('api:') else {})))
                    online_savers = {name: definitions[name] for name in SAVERS if name in definitions}
                    version = hashlib.sha256(json.dumps(definitions, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                    updated = {'definitions': definitions, 'version': version, 'checked': time()}
                    with self.lock:
                        if self.closed or generation != self.generation:
                            return
                        write_object(path, updated)
                    cached = updated
                except (ValueError, OSError, HTTPException, EOFError, zlib.error) as exc:
                    if cached is None:
                        raise
                    warning = str(exc) if isinstance(exc, ValueError) else '网络暂时不可用。'
            result = {'path': path, 'count': len(cached['definitions']), 'warning': warning,
                      'validUntil': time() + 60 if warning else cached['checked'] + CACHE_SECONDS}
        except (ValueError, OSError, HTTPException, EOFError, zlib.error) as exc:
            result = {'error': str(exc) if isinstance(exc, ValueError) else '无法获取或保存官方节点资料，请检查网络和缓存目录权限。',
                      'validUntil': time() + 60}
        finally:
            with self.lock:
                if not self.closed and generation == self.generation:
                    self.state = result
                    self.verified_online = online_savers is not None
                    definitions = cached['definitions'] if cached is not None and 'path' in result else {}
                    self.savers = online_savers if online_savers is not None else {name: definitions[name] for name in SAVERS if name in definitions}

    def close(self):
        with self.lock:
            self.closed = True
            self.generation += 1
            self.state = {}
