# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "ComfyUI_frontend"
WEB = ROOT / "web/editor"


def package_roots() -> dict[tuple[str, str], Path]:
    result = {}
    store = FRONTEND / "node_modules/.pnpm"
    for pattern in ("*/node_modules/*/package.json", "*/node_modules/@*/*/package.json"):
        for path in store.glob(pattern):
            value = json.loads(path.read_text(encoding="utf-8"))
            result[(value["name"], value["version"])] = path.parent
    return result


def write_notices() -> None:
    directory = WEB / "legal"
    entries = json.loads((directory / "deps.json").read_text(encoding="utf-8"))
    roots = package_roots()
    sections = ["Nexus Comfy — bundled web dependency licenses\n"]
    normalized = {}
    for entry in entries:
        name, version = entry["name"], entry["version"]
        package = roots.get((name, version))
        if package is None and not name.startswith("@") and "/" in name:
            parent = FRONTEND / "node_modules" / name.split("/")[0]
            metadata = json.loads((parent / "package.json").read_text(encoding="utf-8"))
            name, version = metadata["name"], metadata["version"]
            package = roots[(name, version)]
            entry = {"name": name, "version": version, "identifier": metadata["license"]}
        if (name, version) in normalized:
            continue
        texts = {}
        if package:
            for path in sorted(package.iterdir()):
                if path.is_file() and re.match(r"(?i)^(licen[cs]e|copying|notice|third.party)", path.name):
                    texts[path.name] = path.read_text(encoding="utf-8", errors="strict").strip()
        if not texts and entry.get("text"):
            texts["LICENSE"] = entry["text"]
        if not texts:
            supplied = None
            if name == "@comfyorg/comfyui-electron-types" and entry.get("identifier") == "GPL-3.0-only":
                supplied = ROOT / "LICENSE"
            elif (name == "firebase" or name.startswith("@firebase/")) and entry.get("identifier") == "Apache-2.0":
                firebase = json.loads((FRONTEND / "node_modules/firebase/package.json").read_text(encoding="utf-8"))
                if firebase["version"] != "11.10.0":
                    raise ValueError("Refresh the Firebase SDK license for this version before distributing it")
                supplied = FRONTEND / "public/legal/firebase.txt"
            if supplied:
                texts["LICENSE"] = supplied.read_text(encoding="utf-8").strip()
        if not texts:
            raise ValueError(f"Missing license text for bundled dependency {name}@{version}")
        normalized[(name, version)] = {**entry, "notices": texts}
        sections.append(f"\n{'=' * 72}\n{name}@{version} ({entry.get('identifier', 'see full text')})\n")
        sections.extend(f"\n--- {filename} ---\n{text}\n" for filename, text in texts.items())
    sections.append("\n" + "=" * 72 + "\nSource workspace components\n")
    for path in sorted((FRONTEND / "packages").glob("*/LICENSE*")):
        if path.is_file():
            sections.append(f"\n--- {path.relative_to(FRONTEND).as_posix()} ---\n{path.read_text(encoding='utf-8').strip()}\n")
    litegraph = FRONTEND / "src/lib/litegraph/LICENSE"
    sections.append(f"\n--- LiteGraph ---\n{litegraph.read_text(encoding='utf-8').strip()}\n")
    (directory / "deps.txt").write_text("\n".join(sections), encoding="utf-8")
    (directory / "deps.json").write_text(json.dumps(list(normalized.values()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(ROOT / "LICENSE", directory / "gpl.txt")
    (directory / "NOTICE.md").write_text(
        "# Nexus Comfy web distribution\n\n"
        "Copyright (C) 2026 ACGGIT and sunkanwei for the Blender integration. "
        "The combined distribution is licensed under GPL-3.0-only; see [gpl.txt](gpl.txt). "
        "The modified frontend is based on ComfyUI_frontend 1.60.0, revision "
        "5cb2899fc4bc5034513fbafae72b39265c4a213e, modified in October–December 2026 "
        "for Blender hosting, cloud authentication/resources, persistence, execution and media import.\n\n"
        "Dependency copyright notices and full licenses are in [deps.txt](deps.txt); "
        "exact package versions are in [deps.json](deps.json). "
        "Additional font, icon and template notices are indexed in [README.md](README.md). "
        "These licenses do not grant trademark rights or claim endorsement.\n\n"
        "Complete corresponding source includes editable frontend source, dependency lockfiles, "
        "Blender integration, framework/native source and build materials. "
        "The distributor must provide the exact source archive alongside the installer "
        "or identify its fixed download location. See the top-level NOTICE.md in the source distribution. "
        "The applicable licenses provide the warranty disclaimers.\n",
        encoding="utf-8",
    )
    print(f"Preserved full licenses and notices for {len(normalized)} bundled dependencies")


if __name__ == "__main__":
    write_notices()
