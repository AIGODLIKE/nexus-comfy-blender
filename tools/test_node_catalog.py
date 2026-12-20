# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('comfy_node_tests')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
catalog = importlib.import_module(package.__name__ + '.node_catalog')
output = importlib.import_module(package.__name__ + '.output_tasks')
DEFINITIONS = {'KSampler': {'name': 'KSampler', 'input': {'required': {}}, 'output': ['LATENT']}}


class NodeCatalogTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.request = self.enterContext(patch.object(catalog, 'cloud_request', return_value=DEFINITIONS))
        self.service = catalog.NodeCatalog(Path(self.folder))
        self.addCleanup(self.close)

    def close(self):
        self.service.close()
        if self.service.worker:
            self.service.worker.join(timeout=3)
            self.assertFalse(self.service.worker.is_alive())

    def load(self, account='account-1', refresh_id=''):
        self.service.request(account, 'live-access-token', refresh_id=refresh_id)
        self.service.worker.join(timeout=3)
        self.assertFalse(self.service.worker.is_alive())
        return self.service.request(account, 'live-access-token', refresh_id=refresh_id)

    def test_verified_catalog_is_cached_without_credentials_and_reused_after_reopen(self):
        result = self.load()
        data = json.loads(result['path'].read_text())
        self.assertEqual(data['definitions'], DEFINITIONS)
        self.assertNotIn('live-access-token', result['path'].read_text())
        self.service.close()
        self.service = catalog.NodeCatalog(Path(self.folder))
        self.assertEqual(self.load()['count'], 1)
        self.request.assert_called_once_with('/api/object_info', token='live-access-token', compressed=True)

    def test_connection_and_editor_share_the_same_cold_catalog_download(self):
        saver = {'name': 'SaveImage', 'input': {}, 'output': []}
        entered, release = Event(), Event()
        tasks = output.OutputTasks(Path(self.folder), catalog=self.service)
        self.addCleanup(tasks.close)
        def download(*_args, **_kwargs):
            entered.set()
            release.wait(2)
            return {**DEFINITIONS, 'SaveImage': saver}
        self.request.side_effect = download
        self.service.request('account-1', 'live-access-token')
        try:
            self.assertTrue(entered.wait(2))
            tasks.connect('', account='account-1', token_provider=lambda: 'live-access-token')
        finally:
            release.set()
        tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertEqual(tasks.connection, 'connected')
        self.assertEqual(tasks.defs, {'SaveImage': saver})
        self.assertEqual(self.load()['count'], 2)
        self.request.assert_called_once()

    def test_a_warm_account_catalog_still_checks_the_connection(self):
        self.load()
        self.service.close()
        self.service = catalog.NodeCatalog(Path(self.folder))
        tasks = output.OutputTasks(Path(self.folder), catalog=self.service)
        self.addCleanup(tasks.close)
        with patch.object(output.CloudClient, 'request', return_value={'id': 'account-1'}) as request:
            tasks.connect('', account='account-1', token_provider=lambda: 'live-access-token')
            tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertEqual(tasks.connection, 'connected')
        request.assert_called_once_with('/api/user')
        self.request.assert_called_once()

    def test_reconnecting_an_api_key_does_not_treat_a_cached_catalog_as_authorization(self):
        tasks = output.OutputTasks(Path(self.folder), catalog=self.service)
        self.addCleanup(tasks.close)
        tasks.connect('test-key')
        tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertEqual(tasks.connection, 'connected')
        self.request.side_effect = ValueError('revoked')
        tasks.connect('test-key')
        tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertEqual(tasks.connection, 'disconnected')
        self.assertEqual(self.request.call_count, 2)

    def test_forced_refresh_runs_only_once_for_a_polling_request(self):
        self.load()
        result = self.load(refresh_id='retry-1')
        self.service.request('account-1', 'token', refresh_id='retry-1')
        self.assertEqual(result['count'], 1)
        self.assertEqual(self.request.call_count, 2)

    def test_api_key_catalog_uses_the_official_api_key_header(self):
        self.load(account='api:hashed-key')
        self.request.assert_called_once_with('/api/object_info', token='live-access-token', compressed=True, api_key=True)

    def test_account_caches_are_separate(self):
        first = self.load()
        second = self.load(account='account-2')
        self.assertNotEqual(first['path'], second['path'])
        self.assertEqual(self.request.call_count, 2)

    def test_failed_or_invalid_refresh_keeps_last_valid_catalog(self):
        first = self.load()
        original = first['path'].read_bytes()
        for number, failure in enumerate([OSError('offline'), {}]):
            with self.subTest(failure=number):
                if isinstance(failure, Exception): self.request.side_effect = failure
                else:
                    self.request.side_effect = None
                    self.request.return_value = failure
                result = self.load(refresh_id=str(number))
                self.assertTrue(result['warning'])
                self.assertEqual(first['path'].read_bytes(), original)

    def test_first_download_failure_does_not_create_a_fake_catalog(self):
        self.request.side_effect = OSError('offline')
        result = self.load()
        self.assertIn('error', result)
        self.assertNotIn('path', result)
        self.assertEqual(list(Path(self.folder).glob('*.json')), [])

    def test_first_save_failure_does_not_report_a_nonexistent_cache_as_ready(self):
        with patch.object(catalog, 'write_object', side_effect=OSError('disk full')):
            result = self.load()
        self.assertIn('error', result)
        self.assertNotIn('path', result)

    def test_a_cache_write_failure_does_not_block_an_online_connection(self):
        saver = {'name': 'SaveImage', 'input': {}, 'output': []}
        self.request.return_value = {'SaveImage': saver}
        tasks = output.OutputTasks(Path(self.folder), catalog=self.service)
        self.addCleanup(tasks.close)
        with patch.object(catalog, 'write_object', side_effect=OSError('disk full')):
            tasks.connect('test-key')
            tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertEqual(tasks.connection, 'connected')
        self.assertEqual(tasks.defs, {'SaveImage': saver})
        self.assertIn('error', self.service.request(tasks.account, 'test-key'))
        self.request.assert_called_once()

    def test_closing_drops_obsolete_downloads(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def download(*args, **kwargs):
            entered.set()
            release.wait(2)
            return DEFINITIONS
        self.request.side_effect = download
        self.service.request('account-1', 'token')
        self.assertTrue(entered.wait(2))
        worker = self.service.worker
        self.service.close()
        release.set()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(list(Path(self.folder).glob('*.json')), [])

    def test_account_switch_drops_the_previous_accounts_download(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def download(*args, **kwargs):
            if kwargs['token'] == 'old-token':
                entered.set()
                release.wait(2)
            return DEFINITIONS
        self.request.side_effect = download
        self.service.request('old-account', 'old-token')
        self.assertTrue(entered.wait(2))
        old_worker = self.service.worker
        result = self.load('new-account')
        release.set()
        old_worker.join(timeout=3)
        self.assertFalse(old_worker.is_alive())
        self.assertEqual(list(Path(self.folder).glob('*.json')), [result['path']])

    def test_network_policy_prevents_download(self):
        self.service.allowed = lambda: False
        result = self.load()
        self.assertIn('error', result)
        self.request.assert_not_called()

    def test_open_service_refreshes_its_memory_cache_after_expiry(self):
        with patch.object(catalog, 'time', return_value=1000) as clock:
            self.load()
            clock.return_value = 1000 + catalog.CACHE_SECONDS + 1
            self.load()
        self.assertEqual(self.request.call_count, 2)

    def test_empty_node_names_do_not_replace_valid_cache(self):
        first = self.load()
        original = first['path'].read_bytes()
        self.request.return_value = {'Broken': {'name': '', 'input': {}, 'output': []}}
        refreshed = self.load(refresh_id='invalid')
        self.assertTrue(refreshed['warning'])
        self.assertEqual(first['path'].read_bytes(), original)

    def test_http_exception_clears_pending_state_with_error(self):
        from http.client import RemoteDisconnected
        self.request.side_effect = RemoteDisconnected('closed')
        result = self.load()
        self.assertFalse(result.get('pending'))
        self.assertIn('error', result)


if __name__ == '__main__':
    unittest.main()
