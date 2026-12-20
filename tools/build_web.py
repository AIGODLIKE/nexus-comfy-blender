# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

from licenses import write_notices


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "ComfyUI_frontend"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node", type=Path)
    args = parser.parse_args()
    node = args.node.resolve() if args.node else shutil.which("node")
    if node is None:
        raise SystemExit("Node.js 26.8.2 or later in the 26.x series is required")
    version = subprocess.check_output([str(node), "--version"], text=True).strip()
    numbers = tuple(int(part) for part in version.lstrip("v").split("."))
    if not (numbers >= (26, 8, 2) and numbers[0] == 26):
        raise SystemExit(f"Unsupported Node.js version: {version}")
    package = json.loads((SOURCE / "package.json").read_text(encoding="utf-8"))
    env = {
        **os.environ,
        "DISTRIBUTION": "localhost",
        "USE_PROD_CONFIG": "true",
        "ENABLE_MINIFY": "true",
        "GENERATE_SOURCEMAP": "false",
        "FRONTEND_COMMIT_HASH": "5cb2899fc4bc5034513fbafae72b39265c4a213e",
        "npm_package_version": package["version"],
    }
    subprocess.run(
        [str(node), "--no-experimental-webstorage", "node_modules/vite/bin/vite.js", "build", "--config", "vite.config.mts"],
        cwd=SOURCE,
        env=env,
        check=True,
    )
    write_notices()
    manifest = ROOT / "blender_manifest.toml"
    text = manifest.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    runtime = data["build"]["paths"]
    files = [path for path in runtime if not path.startswith(("web/editor/", "nexus_web/"))]
    files += [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / "web/editor").rglob("*"))
        if path.is_file() and path.name != ".DS_Store"
    ]
    files += [path for path in runtime if path.startswith("nexus_web/")]
    start = text.index("paths = [", text.index("[build]"))
    end = text.index("\n]", start) + 2
    paths = "paths = [\n" + "".join(f'  "{path}",\n' for path in files) + "]"
    manifest.write_text(text[:start] + paths + text[end:], encoding="utf-8")
    print(f"Updated the page and {len(files)} runtime manifest entries")


if __name__ == "__main__":
    main()
