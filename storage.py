# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import sys
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import TypeAlias, Union
from urllib.parse import parse_qs, unquote, urlsplit

JSONValue: TypeAlias = Union[None, bool, int, float, str, list['JSONValue'], dict[str, 'JSONValue']]

DRAFT_PREFIXES = (
    "Comfy.Workflow.DraftIndex.v2:",
    "Comfy.Workflow.Draft.v2:",
    "Comfy.Workflow.LastActivePath:",
    "Comfy.Workflow.LastOpenPaths:",
)


def storage_roots() -> tuple[Path, Path]:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library/Application Support/NexusComfy", home / "Library/Caches/NexusComfy"
    if sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"]) / "NexusComfy"
        return base / "data", base / "cache"
    raise OSError("当前插件仅支持 macOS 和 Windows。")


def contained_path(root: Path, name: str) -> Path:
    parts = PurePosixPath(name).parts
    if not parts or name.startswith("/") or "\\" in name or any(p in {".", ".."} or ":" in p for p in parts):
        raise ValueError("文件名称无效。")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("不能通过目录链接访问用户文件。")
    return path


def _link_unsupported(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    return exc.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV} or winerror in {1, 50}


def link_exclusive(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if not _link_unsupported(exc):
            raise
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    fd = os.open(destination, flags, 0o666)
    try:
        with os.fdopen(fd, "wb") as target, source.open("rb") as origin:
            while chunk := origin.read(256 * 1024):
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def atomic_write(path: Path, content: bytes, *, overwrite: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".nexus-", suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            temporary.replace(path)
        else:
            link_exclusive(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_object(path: Path) -> dict[str, JSONValue]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"保存内容损坏，已保留原文件：{path.name}")
    return value


def write_object(path: Path, value: dict[str, JSONValue]) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def validate_draft(key: str, value: str) -> None:
    record = json.loads(value)
    valid = isinstance(record, dict)
    if valid and key.startswith(DRAFT_PREFIXES[0]):
        order, entries = record.get("order"), record.get("entries")
        valid = record.get("v") == 2 and isinstance(order, list) and all(isinstance(item, str) for item in order) and isinstance(entries, dict)
        if valid:
            valid = all(
                isinstance(entry, dict)
                and isinstance(entry.get("path"), str)
                and isinstance(entry.get("name"), str)
                and isinstance(entry.get("isTemporary"), bool)
                and isinstance(entry.get("updatedAt"), (int, float))
                and math.isfinite(entry["updatedAt"])
                for entry in entries.values()
            )
    elif valid and key.startswith(DRAFT_PREFIXES[1]):
        data = record.get("data")
        valid = isinstance(data, str) and isinstance(json.loads(data), dict)
    elif valid and key.startswith(DRAFT_PREFIXES[2]):
        valid = isinstance(record.get("workspaceId"), str) and isinstance(record.get("path"), str)
    elif valid and key.startswith(DRAFT_PREFIXES[3]):
        paths = record.get("paths")
        valid = isinstance(record.get("workspaceId"), str) and isinstance(record.get("activeIndex"), int) and isinstance(paths, list) and all(isinstance(path, str) for path in paths)
    if key.startswith(DRAFT_PREFIXES[:2]) and valid:
        valid = isinstance(record.get("updatedAt"), (int, float)) and math.isfinite(record["updatedAt"])
    if not valid:
        raise ValueError("草稿记录损坏，原记录未清除。")


class UserStorage:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files = root / "userdata"
        self.drafts = root / "drafts"
        self.draft_journal = root / "draft-write.json"
        self.settings = root / "settings.json"
        self.preferences = root / "storage.json"

    def request(self, route: str, method: str, body: str | None) -> tuple[int, JSONValue, bool]:
        url = urlsplit(route)
        path = url.path.removeprefix("/api")
        query = parse_qs(url.query)
        if path == "/migrate" and method == "POST":
            payload = json.loads(body or "{}")
            if not isinstance(payload, dict):
                raise ValueError("迁移内容无效。")
            return 200, self.migrate(payload), False
        if path == "/drafts":
            if method == "POST":
                changes = json.loads(body or "{}")
                if not isinstance(changes, dict):
                    raise ValueError("草稿变更无效。")
                self.save_drafts(changes)
                return 200, None, False
            return 200, self.load_drafts(), False
        if path == "/settings" or path.startswith("/settings/"):
            settings = read_object(self.settings)
            key = unquote(path[len("/settings/"):])
            if method == "POST":
                value = json.loads(body or "null")
                if path == "/settings":
                    if not isinstance(value, dict):
                        raise ValueError("设置内容无效。")
                    settings.update(value)
                else:
                    settings[key] = value
                write_object(self.settings, settings)
                return 200, None, False
            return 200, settings if path == "/settings" else settings.get(key), False
        if path == "/userdata":
            return 200, self.list_files(query.get("dir", [""])[0]), False
        if path.startswith("/userdata/"):
            names = path[len("/userdata/"):].split("/move/", 1)
            name = unquote(names[0])
            if len(names) == 2 and method == "POST":
                return 200, self.move_file(name, unquote(names[1]), overwrite=query.get("overwrite") == ["true"]), False
            target = contained_path(self.files, name)
            if method == "POST":
                return 200, self.save_file(name, body or "", overwrite=query.get("overwrite") != ["false"]), False
            if method == "DELETE":
                target.unlink()
                return 204, None, False
            return 200, target.read_text(encoding="utf-8"), True
        return 404, {"error": "没有此存储操作。"}, False

    def file_info(self, name: str) -> dict[str, JSONValue]:
        stat = contained_path(self.files, name).stat()
        return {"path": name, "modified": stat.st_mtime_ns // 1_000_000, "size": stat.st_size}

    def list_files(self, directory: str) -> list[JSONValue]:
        folder = contained_path(self.files, directory) if directory else self.files
        if not folder.exists():
            return []
        result: list[JSONValue] = []
        for path in sorted(folder.rglob("*")):
            name = path.relative_to(self.files).as_posix()
            if not path.name.startswith(".nexus-") and not path.is_symlink() and path.is_file():
                info = self.file_info(name)
                info["path"] = path.relative_to(folder).as_posix()
                result.append(info)
        return result

    def save_file(self, name: str, content: str, *, overwrite: bool) -> dict[str, JSONValue]:
        path = contained_path(self.files, name)
        atomic_write(path, content.encode("utf-8"), overwrite=overwrite)
        return self.file_info(name)

    def move_file(self, source: str, destination: str, *, overwrite: bool) -> dict[str, JSONValue]:
        old = contained_path(self.files, source)
        new = contained_path(self.files, destination)
        if old == new:
            return self.file_info(source)
        new.parent.mkdir(parents=True, exist_ok=True)
        if overwrite:
            old.replace(new)
        else:
            link_exclusive(old, new)
            old.unlink()
        return self.file_info(destination)

    def _draft_path(self, key: str) -> Path:
        if not key.startswith(DRAFT_PREFIXES):
            raise ValueError("草稿记录名称无效。")
        return self.drafts / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def load_drafts(self) -> dict[str, JSONValue]:
        self._recover_draft_write()
        result: dict[str, JSONValue] = {}
        for path in sorted(self.drafts.glob("*.json")):
            record = read_object(path)
            key, value = record.get("key"), record.get("value")
            if not isinstance(key, str) or not isinstance(value, str) or self._draft_path(key) != path:
                raise ValueError("草稿记录损坏，已保留原文件。")
            validate_draft(key, value)
            result[key] = value
        return result

    def save_drafts(self, changes: dict[str, JSONValue]) -> None:
        for key, value in changes.items():
            self._draft_path(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("草稿内容无效。")
                validate_draft(key, value)
        self._recover_draft_write()
        write_object(self.draft_journal, changes)
        self._recover_draft_write()

    def _recover_draft_write(self) -> None:
        if not self.draft_journal.exists():
            return
        changes = read_object(self.draft_journal)
        for key, value in changes.items():
            self._draft_path(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("未完成的草稿写入内容损坏，已保留原文件。")
                validate_draft(key, value)
        for key, value in changes.items():
            path = self._draft_path(key)
            if value is None:
                path.unlink(missing_ok=True)
            else:
                write_object(path, {"key": key, "value": value})
        self.draft_journal.unlink()

    def _recover_file(self, name: str, content: str) -> str:
        path = contained_path(self.files, name)
        if path.exists() and path.read_text(encoding="utf-8") != content:
            digest = hashlib.sha256(content.encode()).hexdigest()[:12]
            name = str(PurePosixPath(name).with_name(f"{path.stem}_恢复_{digest}{path.suffix}"))
            path = contained_path(self.files, name)
        if not path.exists():
            self.save_file(name, content, overwrite=False)
        if path.read_text(encoding="utf-8") != content:
            raise ValueError("迁移内容核对失败，原记录未清除。")
        return name

    def migrate(self, payload: dict[str, JSONValue]) -> dict[str, JSONValue]:
        files, settings, drafts = payload.get("files", {}), payload.get("settings", {}), payload.get("drafts", {})
        if not all(isinstance(value, dict) for value in (files, settings, drafts)):
            raise ValueError("原有保存记录无法解析，原记录未清除。")
        assert isinstance(files, dict) and isinstance(settings, dict) and isinstance(drafts, dict)
        for name, record in files.items():
            contained_path(self.files, name)
            if not isinstance(record, dict) or not isinstance(record.get("content"), str):
                raise ValueError("原有工作流记录损坏，原记录未清除。")
        for key, value in drafts.items():
            self._draft_path(key)
            if not isinstance(value, str):
                raise ValueError("原有草稿记录损坏，原记录未清除。")
            validate_draft(key, value)
        recovered: list[JSONValue] = []
        for name, record in files.items():
            assert isinstance(record, dict) and isinstance(record["content"], str)
            actual = self._recover_file(name, record["content"])
            if actual != name:
                recovered.append(actual)
        current_settings = read_object(self.settings)
        conflicts = {key: value for key, value in settings.items() if key in current_settings and current_settings[key] != value}
        if conflicts:
            original = json.dumps(conflicts, ensure_ascii=False, sort_keys=True)
            recovered.append(self._recover_file("recovered/settings.json", original))
        merged = {**settings, **current_settings}
        write_object(self.settings, merged)
        if read_object(self.settings) != merged:
            raise ValueError("设置迁移核对失败。")
        current_drafts = self.load_drafts()
        draft_conflict = any(key in current_drafts and current_drafts[key] != value for key, value in drafts.items())
        if draft_conflict:
            for key, value in drafts.items():
                if key.startswith("Comfy.Workflow.Draft.v2:"):
                    assert isinstance(value, str)
                    record = json.loads(value)
                    if not isinstance(record, dict) or not isinstance(record.get("data"), str):
                        raise ValueError("原草稿内容无法恢复，原记录未清除。")
                    digest = hashlib.sha256(value.encode()).hexdigest()[:12]
                    recovered.append(self._recover_file(f"workflows/恢复草稿_{digest}.json", record["data"]))
        else:
            self.save_drafts(drafts)
            verified = self.load_drafts()
            if any(verified.get(key) != value for key, value in drafts.items()):
                raise ValueError("草稿迁移核对失败。")
        return {"recovered": recovered, "drafts": self.load_drafts()}

    def material_directory(self, blend_file: str) -> Path:
        config = read_object(self.preferences)
        if config.get("mode", "project") == "custom":
            folder = config.get("directory")
            if not isinstance(folder, str) or not folder.strip():
                raise ValueError("请选择素材文件夹。")
            path = Path(folder).expanduser()
            if not path.is_absolute():
                raise ValueError("素材文件夹必须是完整路径。")
            return path
        if blend_file:
            blend = Path(blend_file)
            return blend.parent / f"{blend.stem}_素材" / "NexusComfy"
        return self.root / "素材"

    def configure_materials(self, mode: str, directory: str) -> None:
        if mode not in {"project", "custom"}:
            raise ValueError("素材保存方式无效。")
        if mode == "custom":
            path = Path(directory).expanduser()
            if not directory.strip() or not path.is_absolute():
                raise ValueError("请填写完整的素材文件夹路径。")
            path.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path, prefix=".nexus-write-check-"):
                pass
        write_object(self.preferences, {"mode": mode, "directory": directory})
