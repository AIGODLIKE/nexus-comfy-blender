# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from check_release import controlled_files, file_errors, private_path


class DistributionBoundaryTests(unittest.TestCase):
    def test_unlisted_root_and_private_paths_are_refused(self):
        for name in [
            "local-notes.md",
            "scratch/report.json",
            "docs/.DS_Store",
            "web/template-cache/index.json",
            ".env",
            ".env.production",
            "docs/private.pem",
            "../outside.py",
        ]:
            with self.subTest(name=name):
                self.assertTrue(private_path(name))
        for name in [
            "README.md",
            "__init__.py",
            "ComfyUI_frontend/.env_example",
            ".github/workflows/source.yml",
            "nexus_web/cef/secret_keys.py",
        ]:
            with self.subTest(name=name):
                self.assertFalse(private_path(name))

    def test_source_copy_rejects_links_and_external_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "real.py").write_text("value = 1\n", encoding="utf-8")
            os.chmod(root / "real.py", 0o644)
            try:
                (root / "link.py").symlink_to(root / "real.py")
            except OSError as exc:
                if os.name == "nt":
                    self.skipTest(f"Symlink creation requires elevated privileges on Windows: {exc}")
                raise
            self.assertEqual(file_errors(root, ["real.py"]), [])
            self.assertTrue(file_errors(root, ["link.py"]))

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not enforced on Windows")
    def test_non_world_readable_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "module.py"
            target.write_text("value = 1\n", encoding="utf-8")
            os.chmod(target, 0o600)
            self.assertTrue(file_errors(root, ["module.py"]))
            os.chmod(target, 0o644)
            self.assertEqual(file_errors(root, ["module.py"]), [])

    def test_credential_detection_does_not_echo_the_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs").mkdir()
            for filename, value in [
                ("docs/leak_gh.txt", "gh" + "p_" + "a" * 36),
                ("docs/leak_oss.txt", "LT" + "AI" + "5tAbCdEfGh12345678"),
            ]:
                with self.subTest(filename=filename):
                    target = root / filename
                    target.write_text(value, encoding="utf-8")
                    os.chmod(target, 0o644)
                    errors = file_errors(root, [filename])
                    self.assertTrue(errors)
                    self.assertNotIn(value, "\n".join(errors))

    def test_local_machine_user_paths_are_rejected_while_upstream_placeholders_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            samples = {
                "mac_path.py": 'path = "/Us' + 'ers/alice/project"\n',
                "win_path.py": 'path = r"C:\\Us' + 'ers\\bob\\project"\n',
                "ComfyUI_frontend/custom.ts": 'const p = "/Us' + 'ers/maintainer/repo"\n',
                "web/editor/assets/main-leak.js": 'const ex = "/Us' + 'ers/maintainer/models";\n',
            }
            for rel, content in samples.items():
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                os.chmod(target, 0o644)
                with self.subTest(rel=rel):
                    self.assertTrue(file_errors(root, [rel]))

            upstream = root / "ComfyUI_frontend/src/example.ts"
            upstream.parent.mkdir(parents=True, exist_ok=True)
            upstream.write_text('const sample = "/Us' + 'ers/username/app"\nconst api = "/users/publishers"\n', encoding="utf-8")
            os.chmod(upstream, 0o644)
            self.assertEqual(file_errors(root, ["ComfyUI_frontend/src/example.ts"]), [])

            bundle = root / "web/editor/assets/main-locale.js"
            bundle.parent.mkdir(parents=True, exist_ok=True)
            bundle.write_text('const ex = "/Us' + 'ers/username/models";\n', encoding="utf-8")
            os.chmod(bundle, 0o644)
            self.assertEqual(file_errors(root, ["web/editor/assets/main-locale.js"]), [])

    def test_proprietary_fonts_are_rejected_even_without_text_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "web/PPFormula-Medium.woff2"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"wOF2\0example")
            os.chmod(target, 0o644)
            self.assertTrue(file_errors(root, ["web/PPFormula-Medium.woff2"]))

    def test_controlled_files_skips_pycache_without_git(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tools").mkdir()
            (root / "tools/__pycache__").mkdir()
            (root / "tools/app.py").write_text("x = 1\n", encoding="utf-8")
            (root / "tools/__pycache__/app.cpython-311.pyc").write_bytes(b"\0pyc")
            self.assertEqual(controlled_files(root), ["tools/app.py"])


if __name__ == "__main__":
    unittest.main()
