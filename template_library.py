# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import re
import stat
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from .output_tasks import CloudRedirects
from .storage import JSONValue, atomic_write, contained_path, read_object, write_object

MAX_CACHE_BYTES = 512 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024
CHECK_INTERVAL = 24 * 60 * 60
MIME_TYPES = {
    ".json": "application/json", ".webp": "image/webp", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
    ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm",
    ".mp3": "audio/mpeg", ".wav": "audio/wav",
}


def urlopen(request: Request, *, timeout: float = 30):
    return build_opener(CloudRedirects()).open(request, timeout=timeout)


def validate_template(path: Path) -> None:
    suffix = path.suffix.lower()
    with path.open("rb") as stream:
        head = stream.read(32)
    if suffix == ".json":
        json.loads(path.read_text(encoding="utf-8"))
        return
    if suffix == ".svg":
        if ElementTree.parse(path).getroot().tag.rsplit("}", 1)[-1] != "svg":
            raise ValueError("模板预览不是有效 SVG。")
        return
    valid = {
        ".png": head.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": head.startswith(b"\xff\xd8\xff"),
        ".jpeg": head.startswith(b"\xff\xd8\xff"),
        ".gif": head.startswith((b"GIF87a", b"GIF89a")),
        ".webp": head.startswith(b"RIFF") and head[8:12] == b"WEBP",
        ".wav": head.startswith(b"RIFF") and head[8:12] == b"WAVE",
        ".mp4": head[4:8] == b"ftyp",
        ".webm": head.startswith(b"\x1a\x45\xdf\xa3"),
        ".mp3": head.startswith(b"ID3") or (len(head) > 1 and head[0] == 255 and head[1] & 224 == 224),
    }
    if not valid.get(suffix):
        raise ValueError("模板预览内容无效，未替换已有缓存。")


class TemplateLibrary:
    def __init__(self, root: Path, legacy: Path, *, max_bytes: int = MAX_CACHE_BYTES) -> None:
        self.root = root
        self.legacy = legacy
        self.max_bytes = max_bytes
        self.index_path = root / "index.json"
        self.files = root / "templates"
        self.lock = threading.RLock()
        self.index: dict[str, JSONValue] = {}
        self.pending: dict[str, Future[None]] = {}
        self.leases: dict[str, str] = {}
        self.deferred: set[str] = set()
        self.errors: dict[str, str] = {}
        self.migration_checked = False
        self.access_dirty = False
        self.over_capacity = False
        self.closed = False
        try:
            self.index = read_object(self.index_path)
            for name in self.index:
                self._path(name)
                metadata = self._metadata(name)
                if not all(isinstance(metadata.get(key, 0), (int, float)) for key in ("checked", "accessed")):
                    raise ValueError("缓存时间记录无效。")
        except (ValueError, OSError):
            self.index = {}
            self.errors["index"] = "缓存索引无法读取，正在尝试重建；用户工作流及素材未受影响。"
        self.attempted: dict[str, float] = {}
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="NexusComfy")
        self.documents = ThreadPoolExecutor(max_workers=1, thread_name_prefix="NexusComfyTemplate")
        self.migration = self.executor.submit(self._migrate)
        self.migration.add_done_callback(lambda _: self._finish_background_work())

    def _path(self, name: str) -> Path:
        if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:json|webp|png|jpg|jpeg|svg|gif|mp4|webm|mp3|wav)", name):
            raise ValueError("模板名称无效。")
        return contained_path(self.files, name)

    def _metadata(self, name: str) -> dict[str, JSONValue]:
        value = self.index.get(name, {})
        if not isinstance(value, dict):
            raise ValueError("缓存索引损坏，请清理缓存后重试。")
        return value

    def _save_index(self) -> None:
        write_object(self.index_path, self.index)
        self.access_dirty = False

    def _migrate(self) -> None:
        for path in sorted(self.files.rglob("*")):
            if not path.is_file() or path.name.startswith(".nexus-"):
                continue
            name = path.relative_to(self.files).as_posix()
            if name in self.index:
                continue
            try:
                self._path(name)
                validate_template(path)
                with self.lock:
                    if self.closed:
                        return
                    self.index.setdefault(name, {"checked": 0, "accessed": path.stat().st_mtime})
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                with self.lock:
                    self.errors[name] = str(exc)
        for old in sorted(self.legacy.rglob("*")):
            if not old.is_file():
                continue
            name = old.relative_to(self.legacy).as_posix()
            if old.suffix.lower() not in MIME_TYPES:
                continue
            try:
                target = self._path(name)
                contained_path(self.legacy, name)
                validate_template(old)
                with self.lock:
                    if self.closed:
                        return
                    if not target.exists():
                        data = old.read_bytes()
                        atomic_write(target, data, overwrite=False)
                        if target.read_bytes() != data:
                            raise OSError("模板缓存迁移核对失败。")
                    else:
                        validate_template(target)
                    self.index.setdefault(name, {"checked": 0, "accessed": old.stat().st_mtime})
                    self._save_index()
                    old.unlink()
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                with self.lock:
                    self.errors[name] = f"旧模板缓存保留：{exc}"
        with self.lock:
            if not self.closed:
                self._save_index()

    def _download(self, name: str) -> None:
        target = self._path(name)
        with self.lock:
            if self.closed:
                return
            metadata = self._metadata(name)
            headers: dict[str, str] = {}
            if target.is_file():
                for key, header in (("etag", "If-None-Match"), ("modified", "If-Modified-Since")):
                    value = metadata.get(key)
                    if isinstance(value, str) and value:
                        headers[header] = value
        request = Request(f"https://cloud.comfy.org/templates/{name}", headers=headers)
        temporary: Path | None = None
        try:
            try:
                response = urlopen(request, timeout=30)
            except HTTPError as exc:
                if exc.code != 304 or not target.is_file():
                    raise
                exc.close()
                with self.lock:
                    if self.closed:
                        return
                    self.index[name] = {**self._metadata(name), "checked": time.time()}
                    self._save_index()
                return
            with response:
                if self.closed:
                    return
                header = response.headers.get("Content-Length")
                length = int(header) if header else None
                if length is not None and length > MAX_DOWNLOAD_BYTES:
                    raise ValueError("此模板资源超过 1 GiB，需确认下载大小和保存位置后再继续。")
                target.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=target.parent, prefix=".nexus-", suffix=target.suffix, delete=False) as stream:
                    temporary = Path(stream.name)
                    size = 0
                    while chunk := response.read(min(1024 * 1024, MAX_DOWNLOAD_BYTES - size + 1)):
                        if self.closed:
                            return
                        size += len(chunk)
                        if size > MAX_DOWNLOAD_BYTES:
                            raise ValueError("此模板资源超过 1 GiB，需确认下载大小和保存位置后再继续。")
                        stream.write(chunk)
                if length is not None and size != length:
                    raise OSError("模板下载不完整，已有缓存未替换。")
                validate_template(temporary)
                with self.lock:
                    if self.closed:
                        return
                    temporary.replace(target)
                    self.index[name] = {
                        **self._metadata(name), "checked": time.time(),
                        "etag": response.headers.get("ETag"),
                        "modified": response.headers.get("Last-Modified"),
                    }
                    self._save_index()
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _harvest(self) -> None:
        if self.migration.done() and not self.migration_checked:
            self.migration_checked = True
            try:
                self.migration.result()
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                self.errors["migration"] = f"缓存迁移未完成，未迁移的原文件保留：{exc}"
        for name, future in list(self.pending.items()):
            if not future.done():
                continue
            del self.pending[name]
            try:
                future.result()
                self.errors.pop(name, None)
            except (OSError, ValueError, URLError, HTTPException, ElementTree.ParseError) as exc:
                self.errors[name] = str(exc)

    def _finish_background_work(self) -> None:
        with self.lock:
            if self.closed:
                return
            try:
                self._harvest()
                self._prune()
            except (OSError, ValueError) as exc:
                self.errors["cache"] = str(exc)

    def acquire(self, name: str, lease: str, *, online: bool, force: bool = False) -> Path | None:
        target = self._path(name)
        with self.lock:
            self._harvest()
            first_request = lease not in self.leases
            self.leases[lease] = name
            if not self.migration.done():
                self.leases.pop(lease, None)
                return None
            exists = target.is_file()
            metadata = self._metadata(name)
            checked = metadata.get("checked", 0)
            if not isinstance(checked, (int, float)):
                checked = 0
            due = time.time() - max(checked, self.attempted.get(name, 0)) >= CHECK_INTERVAL
            if force and not online:
                raise OSError("Blender 当前禁止联网，不能刷新模板。")
            if not first_request and (force or not exists) and name in self.errors:
                raise OSError(self.errors[name])
            if name not in self.pending and online and ((force and first_request) or due or not exists):
                self.errors.pop(name, None)
                self.attempted[name] = time.time()
                executor = self.documents if target.suffix == ".json" and target.name != "index_logo.json" else self.executor
                self.pending[name] = executor.submit(self._download, name)
                self.pending[name].add_done_callback(lambda _: self._finish_background_work())
            if force and name in self.pending:
                return None
            if not exists:
                if not online:
                    raise OSError("Blender 当前禁止联网，且没有可用的模板缓存。")
                return None
            self.index[name] = {**metadata, "accessed": time.time()}
            self.access_dirty = True
            return target

    def _prune(self) -> int:
        protected = set(self.leases.values()) | set(self.pending)
        self.deferred.intersection_update(set(self.index) | protected)
        entries = []
        for name in self.index:
            path = self._path(name)
            try:
                info = path.stat()
            except FileNotFoundError:
                info = None
            length = info.st_size if info is not None and stat.S_ISREG(info.st_mode) else None
            entries.append((name, path, length))
        size = sum(length or 0 for _, _, length in entries)
        changed = False
        if self.deferred or size > self.max_bytes:
            for name, path, length in sorted(entries, key=lambda entry: float(self._metadata(entry[0]).get("accessed", 0))):
                if name in protected or (name not in self.deferred and size <= self.max_bytes):
                    continue
                if length is not None:
                    path.unlink(missing_ok=True)
                    size -= length
                self.index.pop(name, None)
                self.deferred.discard(name)
                changed = True
        self.over_capacity = size > self.max_bytes
        if changed:
            self._save_index()
        return size

    def release(self, lease: str) -> None:
        with self.lock:
            self._harvest()
            name = self.leases.pop(lease, None)
            if name is not None and (self.over_capacity or name in self.deferred):
                self._prune()

    def release_all(self) -> None:
        with self.lock:
            self.leases.clear()
            self._harvest()
            try:
                if self.over_capacity or self.deferred:
                    self._prune()
                if self.access_dirty:
                    self._save_index()
            except (OSError, ValueError) as exc:
                self.errors["cache"] = str(exc)

    def clear(self) -> dict[str, JSONValue]:
        with self.lock:
            if not self.migration.done():
                raise OSError("正在迁移旧模板缓存，请完成后再清理。")
            self._harvest()
            self.deferred.update(self.index)
            self.deferred.update(self.pending)
            self._prune()
            self.errors.clear()
            return self.status()

    def refresh(self) -> None:
        with self.lock:
            for name in self.index:
                self.index[name] = {**self._metadata(name), "checked": 0}
            self.attempted.clear()
            self.errors.clear()
            self._save_index()

    def status(self) -> dict[str, JSONValue]:
        with self.lock:
            self._harvest()
            size = self._prune()
            return {"bytes": size, "limit": self.max_bytes, "deferred": len(self.deferred), "errors": list(self.errors.values()), "migrating": not self.migration.done()}

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.release_all()
            self.closed = True
        self.documents.shutdown(wait=False, cancel_futures=True)
        self.executor.shutdown(wait=False, cancel_futures=True)
