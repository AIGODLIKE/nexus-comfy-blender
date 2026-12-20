# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import io
import json
import sys
import tempfile
import types
import unittest
from threading import Event
from concurrent.futures import wait
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("comfy_storage_checks")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
storage = importlib.import_module("comfy_storage_checks.storage")
cache = importlib.import_module("comfy_storage_checks.template_library")


class Download(io.BytesIO):
    def __init__(self, data: bytes, **headers: str) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data)), **headers}


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = storage.UserStorage(self.root / "data")

    def test_saved_workflow_survives_new_instance_rename_and_delete(self) -> None:
        body = '{"nodes":[{"title":"黄色小鸟"}]}'
        self.store.request("/userdata/workflows%2F设计.json?overwrite=false", "POST", body)
        reopened = storage.UserStorage(self.store.root)
        self.assertEqual(reopened.request("/userdata/workflows%2F设计.json", "GET", None), (200, body, True))
        reopened.request("/userdata/workflows%2F设计.json/move/workflows%2F新名称.json", "POST", None)
        self.assertEqual([item["path"] for item in reopened.list_files("workflows")], ["新名称.json"])
        self.assertEqual(reopened.request("/userdata/workflows%2F新名称.json", "DELETE", None)[0], 204)
        self.assertEqual(reopened.list_files("workflows"), [])

    def test_file_lists_are_relative_to_the_requested_directory(self) -> None:
        self.store.save_file("workflows/nested/设计.json", "{}", overwrite=False)
        for directory, expected in (
            ("", "workflows/nested/设计.json"),
            ("workflows", "nested/设计.json"),
            ("workflows/nested", "设计.json"),
        ):
            with self.subTest(directory=directory):
                status, files, _ = self.store.request(f"/userdata?dir={directory}&full_info=true", "GET", None)
                self.assertEqual(status, 200)
                self.assertEqual([item["path"] for item in files], [expected])

    def test_refused_overwrite_and_failed_atomic_save_preserve_content(self) -> None:
        self.store.save_file("workflows/a.json", "original", overwrite=False)
        with self.assertRaises(FileExistsError):
            self.store.save_file("workflows/a.json", "replacement", overwrite=False)
        with patch.object(storage.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save_file("workflows/a.json", "replacement", overwrite=True)
        self.assertEqual((self.store.files / "workflows/a.json").read_text(), "original")
        self.assertEqual(list(self.store.files.rglob("*.part")), [])

    def test_rename_conflict_keeps_both_files(self) -> None:
        self.store.save_file("a.json", "A", overwrite=False)
        self.store.save_file("b.json", "B", overwrite=False)
        with self.assertRaises(FileExistsError):
            self.store.move_file("a.json", "b.json", overwrite=False)
        self.assertEqual((self.store.files / "a.json").read_text(), "A")
        self.assertEqual((self.store.files / "b.json").read_text(), "B")

    def test_migration_is_replayable_and_preserves_conflicting_designs(self) -> None:
        self.store.save_file("workflows/a.json", "new design", overwrite=False)
        payload = {"files": {"workflows/a.json": {"content": "old design", "modified": 1}}, "settings": {"locale": "zh"}}
        result = self.store.migrate(payload)
        replay = self.store.migrate(payload)
        self.assertEqual(result, replay)
        self.assertEqual(len(result["recovered"]), 1)
        self.assertEqual((self.store.files / result["recovered"][0]).read_text(), "old design")
        self.assertEqual((self.store.files / "workflows/a.json").read_text(), "new design")
        self.assertEqual(storage.read_object(self.store.settings), {"locale": "zh"})

    def test_invalid_migration_does_not_write_valid_earlier_members(self) -> None:
        payload = {"files": {"valid.json": {"content": "keep"}, "invalid.json": {"content": 7}}}
        with self.assertRaises(ValueError):
            self.store.migrate(payload)
        self.assertFalse((self.store.files / "valid.json").exists())

    def test_damaged_draft_schema_is_rejected_before_legacy_records_are_migrated(self) -> None:
        key = "Comfy.Workflow.DraftIndex.v2:personal"
        for value in ('null', '{"v":2,"order":[],"entries":{}}', '{"v":2,"updatedAt":1,"order":[],"entries":{"a":null}}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.migrate({"files": {"keep.json": {"content": "keep"}}, "drafts": {key: value}})
            self.assertFalse((self.store.files / "keep.json").exists())

    def test_drafts_survive_reopening_and_invalid_update_preserves_them(self) -> None:
        key = "Comfy.Workflow.Draft.v2:personal:abc"
        value = json.dumps({"data": '{"nodes":[]}', "updatedAt": 1})
        self.store.save_drafts({key: value})
        reopened = storage.UserStorage(self.store.root)
        self.assertEqual(reopened.load_drafts(), {key: value})
        with self.assertRaises(ValueError):
            reopened.save_drafts({key: "damaged JSON"})
        self.assertEqual(reopened.load_drafts(), {key: value})

    def test_conflicting_draft_is_recovered_as_openable_workflow(self) -> None:
        key = "Comfy.Workflow.Draft.v2:personal:abc"
        self.store.save_drafts({key: json.dumps({"data": '{"nodes":[2]}', "updatedAt": 2})})
        result = self.store.migrate({"drafts": {key: json.dumps({"data": '{"nodes":[1]}', "updatedAt": 1})}})
        self.assertEqual((self.store.files / result["recovered"][0]).read_text(), '{"nodes":[1]}')
        self.assertEqual(json.loads(self.store.load_drafts()[key]), {"data": '{"nodes":[2]}', "updatedAt": 2})

    def test_interrupted_draft_batch_recovers_content_and_index_together(self) -> None:
        payload_key = "Comfy.Workflow.Draft.v2:personal:abc"
        index_key = "Comfy.Workflow.DraftIndex.v2:personal"
        changes = {payload_key: json.dumps({"data": '{"nodes":[]}', "updatedAt": 1}), index_key: '{"v":2,"updatedAt":1,"order":["abc"],"entries":{}}'}
        write = storage.write_object

        def interrupt_index(path: Path, value: dict) -> None:
            if value.get("key") == index_key:
                raise OSError("interrupted")
            write(path, value)

        with patch.object(storage, "write_object", side_effect=interrupt_index):
            with self.assertRaises(OSError):
                self.store.save_drafts(changes)
        reopened = storage.UserStorage(self.store.root)
        self.assertEqual(reopened.load_drafts(), changes)
        self.assertFalse(reopened.draft_journal.exists())

    def test_paths_cannot_escape_storage_or_follow_a_symlink(self) -> None:
        for name in ("../outside.json", "/outside.json", "a/../../outside.json", "a\\b.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.save_file(name, "bad", overwrite=True)
        self.store.files.mkdir(parents=True)
        (self.store.files / "linked").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.store.save_file("linked/outside.json", "bad", overwrite=True)
        self.assertFalse((self.root / "outside.json").exists())

    def test_file_listing_keeps_workflows_visible_when_a_link_is_present(self) -> None:
        self.store.save_file("workflows/valid.json", "{}", overwrite=False)
        outside = self.root / "outside.json"
        outside.write_text("{}")
        (self.store.files / "workflows/linked.json").symlink_to(outside)

        self.assertEqual([item["path"] for item in self.store.list_files("workflows")], ["valid.json"])
        with self.assertRaises(ValueError):
            self.store.request("/userdata/workflows/linked.json", "GET", None)

    def test_material_location_is_resolved_without_moving_existing_assets(self) -> None:
        self.assertEqual(self.store.material_directory(""), self.store.root / "素材")
        project = self.root / "设计.blend"
        selected = self.store.material_directory(str(project))
        self.assertEqual(selected, self.root / "设计_素材/NexusComfy")
        selected.mkdir(parents=True)
        (selected / "image.png").write_bytes(b"asset")
        other = self.root / "other"
        self.store.configure_materials("custom", str(other))
        self.assertEqual(self.store.material_directory(str(project)), other)
        self.assertEqual((selected / "image.png").read_bytes(), b"asset")
        with self.assertRaises(ValueError):
            self.store.configure_materials("custom", "relative/path")


class TemplateCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.legacy = self.root / "install/web/template-cache"
        self.legacy.mkdir(parents=True)

    def library(self, **options: int) -> cache.TemplateLibrary:
        result = cache.TemplateLibrary(self.root / "cache", self.legacy, **options)
        self.addCleanup(lambda: result.executor.shutdown(wait=True))
        self.addCleanup(lambda: result.documents.shutdown(wait=True))
        result.migration.result(timeout=3)
        return result

    def finish_downloads(self, library: cache.TemplateLibrary) -> None:
        _, pending = wait(list(library.pending.values()), timeout=3)
        self.assertFalse(pending)

    def test_legacy_cache_is_verified_moved_and_usable_offline(self) -> None:
        old = self.legacy / "example.json"
        old.write_text('{"nodes": []}')
        library = self.library()
        path = library.acquire("example.json", "first", online=False)
        self.assertEqual(path.read_text(), '{"nodes": []}')
        self.assertFalse(old.exists())
        with self.assertRaises(OSError):
            library.acquire("absent.json", "second", online=False)

    def test_failed_or_invalid_refresh_preserves_existing_cache(self) -> None:
        (self.legacy / "example.json").write_text('{"old":true}')
        library = self.library()
        with patch.object(cache, "urlopen", return_value=Download(b"<html>failure</html>")):
            path = library.acquire("example.json", "read", online=True)
            self.assertEqual(path.read_text(), '{"old":true}')
            self.finish_downloads(library)
            self.assertTrue(library.status()["errors"])
        self.assertEqual(path.read_text(), '{"old":true}')
        self.assertEqual(list(path.parent.glob(".nexus-*")), [])

    def test_interrupted_http_response_reports_failure_without_losing_old_template(self) -> None:
        (self.legacy / "example.json").write_text('{"nodes":[]}')
        library = self.library()
        with patch.object(cache, "urlopen", side_effect=IncompleteRead(b"partial")):
            path = library.acquire("example.json", "first", online=True)
            self.finish_downloads(library)
            self.assertTrue(library.status()["errors"])
        self.assertEqual(path.read_text(), '{"nodes":[]}')

    def test_template_download_caps_bytes_without_content_length(self) -> None:
        (self.legacy / "example.json").write_text('{"nodes":[]}')
        library = self.library()
        response = Download(b" " * 100)
        del response.headers["Content-Length"]
        with patch.object(cache, "MAX_DOWNLOAD_BYTES", 16), patch.object(cache, "urlopen", return_value=response), patch.object(response, "read", wraps=response.read) as read:
            path = library.acquire("example.json", "refresh", online=True)
            self.finish_downloads(library)
        read.assert_called_once_with(17)
        self.assertTrue(any("超过 1 GiB" in message for message in library.status()["errors"]))
        self.assertEqual(path.read_text(), '{"nodes":[]}')
        self.assertEqual(list(path.parent.glob(".nexus-*")), [])

    def test_cache_migration_failure_does_not_block_page_lifecycle(self) -> None:
        (self.root / "cache/index.json").mkdir(parents=True)
        (self.legacy / "example.json").write_text('{"nodes":[]}')
        library = cache.TemplateLibrary(self.root / "cache", self.legacy)
        self.addCleanup(lambda: library.executor.shutdown(wait=True))
        _, pending = wait([library.migration], timeout=3)
        self.assertFalse(pending)
        library.release_all()
        self.assertTrue(library.status()["errors"])
        self.assertTrue((self.legacy / "example.json").exists())

    def test_same_resource_shares_download_and_forced_refresh_finishes(self) -> None:
        library = self.library()
        with patch.object(cache, "urlopen", return_value=Download(b'{"new":true}', ETag='"v1"')) as download:
            library.acquire("example.json", "first", online=True, force=True)
            library.acquire("example.json", "second", online=True)
            self.finish_downloads(library)
            path = library.acquire("example.json", "first", online=True, force=True)
            self.assertEqual(path.read_text(), '{"new":true}')
            self.assertEqual(download.call_count, 1)

    def test_retry_waits_for_new_download_instead_of_reporting_previous_failure(self) -> None:
        (self.legacy / "example.json").write_text('{}')
        library = self.library()
        with patch.object(cache, "urlopen", return_value=Download(b"broken")):
            library.acquire("example.json", "failed", online=True, force=True)
            self.finish_downloads(library)
            with self.assertRaises(OSError):
                library.acquire("example.json", "failed", online=True, force=True)
            library.release("failed")
        started, complete = Event(), Event()

        def download(request, timeout):
            started.set()
            self.assertTrue(complete.wait(3))
            return Download(b'{"updated":true}')

        with patch.object(cache, "urlopen", side_effect=download):
            try:
                library.acquire("example.json", "retry", online=True, force=True)
                self.assertTrue(started.wait(3))
                self.assertIsNone(library.acquire("example.json", "retry", online=True, force=True))
            finally:
                complete.set()
            self.finish_downloads(library)
            path = library.acquire("example.json", "retry", online=True, force=True)
            self.assertEqual(path.read_text(), '{"updated":true}')

    def test_closed_library_cannot_publish_a_late_template_download(self) -> None:
        (self.legacy / "example.json").write_text('{"old":true}')
        library = self.library()
        started, release = Event(), Event()

        def download(request, timeout):
            started.set()
            self.assertTrue(release.wait(3))
            return Download(b'{"obsolete":true}')

        with patch.object(cache, "urlopen", side_effect=download):
            try:
                library.acquire("example.json", "old-window", online=True, force=True)
                self.assertTrue(started.wait(3))
                running = library.pending["example.json"]
                library.acquire("queued.json", "old-window-next", online=True)
                queued = library.pending["queued.json"]
                library.close()
                self.assertTrue(queued.cancelled())
            finally:
                release.set()
            running.result(timeout=3)
        self.assertEqual(library._path("example.json").read_text(), '{"old":true}')
        self.assertFalse(library._path("queued.json").exists())

    def test_stale_cache_uses_conditional_request_and_keeps_bytes_on_304(self) -> None:
        (self.legacy / "example.json").write_text('{"old":true}')
        library = self.library()
        library.index["example.json"]["etag"] = '"v1"'
        unchanged = HTTPError("https://cloud.comfy.org/templates/example.json", 304, "Not Modified", {}, io.BytesIO())
        with patch.object(cache, "urlopen", side_effect=unchanged) as download:
            path = library.acquire("example.json", "first", online=True)
            self.finish_downloads(library)
            self.assertEqual(library.status()["errors"], [])
            self.assertEqual(download.call_args.args[0].get_header("If-none-match"), '"v1"')
        self.assertEqual(path.read_text(), '{"old":true}')

    def test_clear_defers_in_use_cache_and_never_touches_user_materials(self) -> None:
        (self.legacy / "example.json").write_text('{}')
        library = self.library()
        material = self.root / "data/素材/image.png"
        material.parent.mkdir(parents=True)
        material.write_bytes(b"original")
        path = library.acquire("example.json", "first", online=False)
        self.assertEqual(library.clear()["deferred"], 1)
        self.assertTrue(path.exists())
        library.release("first")
        self.assertFalse(path.exists())
        self.assertEqual(material.read_bytes(), b"original")
        self.assertEqual(library.status()["bytes"], 0)

    def test_capacity_removes_oldest_released_cache(self) -> None:
        (self.legacy / "a.json").write_text('{}')
        (self.legacy / "b.json").write_text('{}')
        library = self.library()
        active = library.acquire("a.json", "first", online=False)
        library.max_bytes = 2
        self.assertLessEqual(library.status()["bytes"], 2)
        self.assertTrue(active.exists())
        self.assertFalse((library.files / "b.json").exists())

    def test_cached_reads_flush_recency_together_and_prune_after_releasing_a_pin(self) -> None:
        (self.legacy / "a.json").write_text('{}')
        library = self.library()
        with patch.object(cache, "write_object", wraps=cache.write_object) as write:
            for lease in ("first", "second"):
                active = library.acquire("a.json", lease, online=False)
            library.release("first")
            write.assert_not_called()
            library.release_all()
            write.assert_called_once()
        self.assertEqual(storage.read_object(library.index_path), library.index)

        active = library.acquire("a.json", "pinned", online=False)
        library.max_bytes = 1
        self.assertEqual(library.status()["bytes"], 2)
        self.assertTrue(active.exists())
        library.release("pinned")
        self.assertFalse(active.exists())

    def test_opening_a_template_does_not_wait_behind_its_preview_grid(self) -> None:
        library = self.library()
        previews = {"a.png": Event(), "b.png": Event()}
        release, document, logos = Event(), Event(), Event()

        def download(request, timeout):
            name = request.full_url.rsplit("/", 1)[1]
            if name in previews:
                previews[name].set()
                release.wait(3)
                return Download(b"\x89PNG\r\n\x1a\n")
            (logos if name == "index_logo.json" else document).set()
            return Download(b'{}')

        with patch.object(cache, "urlopen", side_effect=download):
            try:
                for name in previews:
                    self.assertIsNone(library.acquire(name, name, online=True))
                self.assertTrue(all(started.wait(2) for started in previews.values()))
                self.assertIsNone(library.acquire("index_logo.json", "logos", online=True))
                self.assertIsNone(library.acquire("a.json", "graph", online=True))
                self.assertTrue(document.wait(2))
                self.assertFalse(logos.is_set())
            finally:
                release.set()
            self.finish_downloads(library)

    def test_exclusive_write_and_move_fall_back_when_hard_links_unsupported(self) -> None:
        import errno
        import os
        store = storage.UserStorage(self.root / "exfat")
        with patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "not supported")):
            store.save_file("workflows/exfat.json", '{"ok":true}', overwrite=False)
            self.assertEqual((store.files / "workflows/exfat.json").read_text(), '{"ok":true}')
            with self.assertRaises(FileExistsError):
                store.save_file("workflows/exfat.json", '{"overwrite":true}', overwrite=False)
            self.assertEqual((store.files / "workflows/exfat.json").read_text(), '{"ok":true}')
            store.move_file("workflows/exfat.json", "workflows/moved.json", overwrite=False)
            self.assertFalse((store.files / "workflows/exfat.json").exists())
            self.assertEqual((store.files / "workflows/moved.json").read_text(), '{"ok":true}')
            store.save_file("workflows/other.json", '{"other":true}', overwrite=False)
            with self.assertRaises(FileExistsError):
                store.move_file("workflows/other.json", "workflows/moved.json", overwrite=False)
            self.assertEqual((store.files / "workflows/moved.json").read_text(), '{"ok":true}')
            self.assertEqual((store.files / "workflows/other.json").read_text(), '{"other":true}')


if __name__ == "__main__":
    unittest.main()
