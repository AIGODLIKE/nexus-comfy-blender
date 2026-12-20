# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_EXTENSION_ID = "nexus_comfy"
EXPECTED_WEBSITE = "https://github.com/AIGODLIKE/nexus-comfy-blender"
ALLOWED_ROOT_FILES = frozenset({
    ".gitattributes",
    ".gitignore",
    "CONTRIBUTING.md",
    "LICENSE",
    "NOTICE.md",
    "README.md",
    "SECURITY.md",
    "blender_manifest.toml",
})
ALLOWED_ROOT_DIRS = frozenset({
    ".github",
    "ComfyUI_frontend",
    "assets",
    "docs",
    "legal",
    "nexus_web",
    "tools",
    "web",
})
MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".webm", ".glb", ".gltf", ".exr", ".woff", ".woff2", ".ttf", ".otf", ".ico", ".icns"}
SECRET = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
    rb"|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    rb"|glpat-[A-Za-z0-9_-]{18,}|sk-proj-[A-Za-z0-9_-]{24,}"
    rb"|sk-ant-[A-Za-z0-9_-]{24,}|LT" + rb"AI[A-Za-z0-9]{16,})\b"
)
MAC_USER_PATH = re.compile(rb"/Us" + rb"ers/([A-Za-z0-9._-]+)")
WIN_USER_PATH = re.compile(rb"[A-Za-z]:[\\/]+Us" + rb"ers[\\/]+([A-Za-z0-9._-]+)", re.I)
UPSTREAM_PLACEHOLDER_USERS = frozenset({
    b"username", b"nomutilisateur", b"qa", b"private", b"jo", b"ryan", b"alice", b"me", b"u",
})
WEB_LOCALE_PLACEHOLDER_USERS = frozenset({b"username", b"nomutilisateur"})


def controlled_files(root: Path) -> list[str]:
    if (root / ".git").exists():
        return [name for name in subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"]).decode().split("\0") if name]
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if (path.is_file() or path.is_symlink()) and "__pycache__" not in path.relative_to(root).parts
    )


def allowed_top_level(path: PurePosixPath) -> bool:
    if not path.parts:
        return False
    if len(path.parts) == 1:
        return path.name in ALLOWED_ROOT_FILES or path.suffix == ".py"
    return path.parts[0] in ALLOWED_ROOT_DIRS


def private_path(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or not allowed_top_level(path)
        or any(part in {".git", "node_modules", "__pycache__", ".venv", ".ruff_cache"} for part in path.parts)
        or path.parts[:2] == ("web", "template-cache")
        or path.name in {".env", ".DS_Store"}
        or (path.name.startswith(".env.") and path.name != ".env.example")
        or path.suffix.lower() in {".key", ".pem", ".pyc", ".log"}
    )


def file_errors(root: Path, names: list[str]) -> list[str]:
    errors = []
    for name in names:
        path = root / name
        if private_path(name):
            errors.append(f"Private or unsafe distribution path: {name}")
            continue
        if any(parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(root)) or not path.resolve().is_relative_to(root.resolve()):
            errors.append(f"Linked or external distribution path: {name}")
            continue
        if not path.is_file():
            errors.append(f"Missing distribution file: {name}")
            continue
        stat = path.stat()
        if (stat.st_mode & 0o444) != 0o444:
            errors.append(f"Distribution file is not world-readable: {name}")
        if stat.st_size > 100 * 1024 * 1024:
            errors.append(f"File exceeds ordinary GitHub file limit: {name}")
            continue
        if path.suffix.lower() in {".woff", ".woff2", ".ttf", ".otf"} and re.search(r"PPFormula|ABCROM", path.name, re.I):
            errors.append(f"Proprietary font in distribution: {name}")
        data = path.read_bytes()
        if b"\0" not in data[:8192]:
            if SECRET.search(data):
                errors.append(f"Possible private credential; inspect locally without publishing its value: {name}")
            user_matches = MAC_USER_PATH.findall(data) + WIN_USER_PATH.findall(data)
            if user_matches:
                allowed = (
                    UPSTREAM_PLACEHOLDER_USERS if name.startswith("ComfyUI_frontend/")
                    else WEB_LOCALE_PLACEHOLDER_USERS if name.startswith("web/editor/assets/")
                    else frozenset()
                )
                if any(user.lower() not in allowed for user in user_matches):
                    errors.append(f"Local machine user path in distribution file: {name}")
    return errors


def release_errors(root: Path, names: list[str] | None = None) -> list[str]:
    names = controlled_files(root) if names is None else names
    errors = file_errors(root, names)
    manifest = tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8"))
    if manifest.get("id") != EXPECTED_EXTENSION_ID:
        errors.append(f"Extension manifest id must be {EXPECTED_EXTENSION_ID}")
    if manifest.get("website") != EXPECTED_WEBSITE:
        errors.append(f"Extension manifest website must be {EXPECTED_WEBSITE}")
    if manifest["license"] != ["SPDX:GPL-3.0-only"]:
        errors.append("Combined distribution must retain its GPL-3.0-only declaration")
    runtime = manifest["build"]["paths"]
    if len(runtime) != len(set(runtime)):
        errors.append("Duplicate extension manifest entries")
    for name in runtime:
        if name not in names or not (root / name).is_file():
            errors.append(f"Runtime file is missing from controlled source: {name}")
    for name in names:
        if (name.startswith("web/editor/") or name in {"LICENSE", "NOTICE.md", "legal/framework.json", "legal/media.json"}) and name not in runtime:
            errors.append(f"Runtime package omits a page or legal file: {name}")
    for filename in ["LICENSE", "NOTICE.md", "README.md", "legal/media.json", "legal/framework.json", "web/editor/legal/deps.json", "web/editor/legal/deps.txt", "web/editor/legal/inter.txt", "web/editor/legal/apache.txt"]:
        if filename not in names or not (root / filename).is_file():
            errors.append(f"Missing release material: {filename}")
    records = {}
    for filename, key in [("legal/framework.json", "files"), ("legal/media.json", "assets")]:
        records[key] = json.loads((root / filename).read_text(encoding="utf-8"))[key]
        for item in records[key]:
            if item["path"] not in names:
                errors.append(f"Provenance references uncontrolled source: {item['path']}")
                continue
            path = root / item["path"]
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                errors.append(f"Provenance digest mismatch: {item['path']}")
    media = {item["path"] for item in records["assets"]}
    framework = {item["path"] for item in records["files"]}
    for name in names:
        if Path(name).suffix.lower() in MEDIA_SUFFIXES and name not in media:
            errors.append(f"Asset has no source/license record: {name}")
        if name.startswith(("nexus_web/", "assets/brand/")) and name not in framework:
            errors.append(f"Framework file has no provenance record: {name}")
    dependencies = json.loads((root / "web/editor/legal/deps.json").read_text(encoding="utf-8"))
    if not dependencies:
        errors.append("Bundled dependency inventory is empty")
    for item in dependencies:
        if not any(text.strip() for text in item.get("notices", {}).values()):
            errors.append(f"Missing full dependency license: {item['name']}@{item['version']}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve()
    errors = release_errors(root)
    if errors:
        raise SystemExit("\n".join(errors))
    print("Release material checks passed: controlled files, local framework, manifest, provenance and full dependency notices")


if __name__ == "__main__":
    main()
