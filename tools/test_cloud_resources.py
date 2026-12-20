# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import gzip
import importlib
import io
import json
import sys
import types
import unittest
from email.message import Message
from http.client import BadStatusLine
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('comfy_resource_tests')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
resources = importlib.import_module(package.__name__ + '.cloud_resources')


def response(data, mime, encoding=''):
    stream = io.BytesIO(data)
    stream.headers = Message()
    stream.headers['Content-Type'] = mime
    if encoding:
        stream.headers['Content-Encoding'] = encoding
    return stream


class CloudResourceTests(unittest.TestCase):
    def test_agent_and_consent_errors_keep_the_official_status_and_body(self):
        for path, status, code in [('/api/agent/identity', 403, 'insufficient_scope'), ('/api/global-settings/Comfy.AgentPanel.ConsentAccepted', 404, 'NOT_FOUND')]:
            body = {'code': code, 'message': 'official refusal'}
            headers = Message()
            headers['Content-Type'] = 'application/json'
            error = HTTPError('https://cloud.comfy.org' + path, status, '', headers, io.BytesIO(json.dumps(body).encode()))
            with self.subTest(path=path), patch.object(resources, 'build_opener') as opener:
                opener.return_value.open.side_effect = error
                result = resources.read_resource(path, 'test-token')
            self.assertEqual(result['status'], status)
            self.assertEqual(json.loads(result['data']), body)

    def test_asset_hash_alias_keeps_the_server_reference_and_does_not_invent_one(self):
        value = resources.normalize_assets({'assets': [{'id': 'one', 'asset_hash': 'server-reference', 'name': 'photo.png'}, {'id': 'two', 'hash': None, 'name': 'display-only.png'}]})
        self.assertEqual(value['assets'][0]['hash'], 'server-reference')
        self.assertNotIn('hash', value['assets'][1])

    def test_only_known_official_reads_are_allowed(self):
        for route in ['/api/assets?include_public=true', '/api/view?filename=a.png&type=input', '/api/experiment/models/vae', '/api/jobs?status=pending', '/api/files/mask-layers?filename=a.png', '/api/global_subgraphs/example']:
            self.assertEqual(resources.resource_route(route)[0], route)
        for route in ['https://evil.example/api/assets', '//evil.example/api/view', '/api/../oauth/token', '/api/%61ssets', '/api/jobs/../oauth/token', '/api/assets?access_token=secret']:
            with self.subTest(route=route), self.assertRaises(ValueError):
                resources.resource_route(route)

    def test_capabilities_are_real_and_do_not_enable_unimplemented_writes(self):
        features = {'agent': {'state': 'ready'}, 'assets': True, 'supports_model_type_tags': False, 'asset_deletion_enabled': True, 'model_upload_button_enabled': True, 'free_tier_balance': {'allowance': 5, 'remaining': 3, 'used': 2}}
        with patch.object(resources, 'build_opener') as opener:
            opener.return_value.open.return_value = response(gzip.compress(json.dumps(features).encode()), 'application/json', 'gzip')
            result = resources.read_resource('/api/features', 'credential')
        self.assertEqual(json.loads(result['data']), {'agent': {'state': 'ready'}, 'assets': True, 'supports_model_type_tags': False, 'free_tier_balance': {'allowance': 5, 'remaining': 3, 'used': 2}})

    def test_thumbnail_mime_comes_from_response_not_png_filename(self):
        data = b'\xff\xd8\xffjpeg'
        with patch.object(resources, 'build_opener') as opener:
            opener.return_value.open.return_value = response(data, 'image/jpeg')
            result = resources.read_resource('/api/view?filename=a.png&type=input&res=512', 'credential')
            request = opener.return_value.open.call_args.args[0]
        self.assertEqual(result, {'data': data, 'mime': 'image/jpeg', 'status': 200})
        self.assertEqual(request.get_header('Authorization'), 'Bearer credential')
        self.assertNotIn('credential', request.full_url)

    def test_stl_content_can_be_read_using_its_model_mime_type(self):
        with patch.object(resources, 'build_opener') as opener:
            opener.return_value.open.return_value = response(b'solid mesh', 'model/stl')
            result = resources.read_resource('/api/view?filename=mesh.stl&type=input', 'credential')
        self.assertEqual(result, {'data': b'solid mesh', 'mime': 'model/stl', 'status': 200})

    def test_response_size_is_bounded(self):
        with patch.object(resources, 'READ_LIMIT', 3), patch.object(resources, 'build_opener') as opener:
            opener.return_value.open.return_value = response(b'1234', 'image/jpeg')
            with self.assertRaisesRegex(ValueError, '过大'):
                resources.read_resource('/api/view?filename=a.png', 'credential')

    def test_account_switch_drops_inflight_results_and_preserves_new_account_cache(self):
        started, release = Event(), Event()
        def read(route, token, **kwargs):
            if token == 'old':
                started.set()
                release.wait(timeout=3)
            return {'data': token.encode(), 'mime': 'application/json', 'status': 200}
        service = resources.CloudResources()
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        route = '/api/assets'
        with patch.object(resources, 'read_resource', side_effect=read) as fetch:
            self.assertTrue(service.request('old-account', 'old', route)['pending'])
            self.assertTrue(started.wait(timeout=1))
            service.request('new-account', 'new', route)
            release.set()
            deadline = monotonic() + 2
            while monotonic() < deadline:
                result = service.request('new-account', 'new', route)
                if not result.get('pending'):
                    break
                sleep(0.01)
            self.assertEqual(result['data'], b'new')
            self.assertEqual(service.request('new-account', 'new', route)['data'], b'new')
            self.assertEqual(fetch.call_count, 2)

    def test_offline_and_closed_services_never_start_network_work(self):
        with patch.object(resources, 'read_resource') as fetch:
            service = resources.CloudResources(allowed=lambda: False)
            with self.assertRaises(ValueError):
                service.request('account', 'credential', '/api/assets')
            service.close()
            with self.assertRaises(ValueError):
                service.request('account', 'credential', '/api/assets')
            fetch.assert_not_called()

    def test_busy_reads_are_reported_as_queued_without_starting_more_downloads(self):
        service = resources.CloudResources()
        release = Event()
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        def read(route, token, **kwargs):
            release.wait(2)
            return {'data': b'{}', 'mime': 'application/json', 'status': 200}
        with patch.object(resources, 'read_resource', side_effect=read):
            states = [service.request('account', 'credential', '/api/jobs/item-' + str(i)) for i in range(4)]
            self.assertEqual(states, [{'pending': True}] * 4)
            self.assertEqual(service.request('account', 'credential', '/api/view?filename=preview.png'), {'pending': True, 'queued': True})
            self.assertNotIn('/api/view?filename=preview.png', service.jobs)
            release.set()

    def test_preview_and_blueprint_reads_leave_capacity_for_interactive_requests(self):
        service = resources.CloudResources()
        release = Event()
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        def read(*_args, **_kwargs):
            release.wait(2)
            return {'data': b'{}', 'mime': 'application/json', 'status': 200}
        with patch.object(resources, 'read_resource', side_effect=read):
            for route in ['/api/view?filename=a.png', '/api/view?filename=b.png', '/api/global_subgraphs/blueprint']:
                self.assertEqual(service.request('account', 'credential', route), {'pending': True})
            self.assertEqual(service.request('account', 'credential', '/api/assets/a/preview'), {'pending': True, 'queued': True})
            self.assertEqual(service.request('account', 'credential', '/api/features'), {'pending': True})
            release.set()

    def test_malformed_http_response_ends_pending_state_with_an_error(self):
        service = resources.CloudResources()
        self.addCleanup(service.close)
        with patch.object(resources, 'read_resource', side_effect=BadStatusLine('bad response')) as fetch:
            result = service.request('account', 'credential', '/api/assets')
            deadline = monotonic() + 2
            while result.get('pending') and monotonic() < deadline:
                sleep(0.01)
                result = service.request('account', 'credential', '/api/assets')
            self.assertIn('error', result)
            fetch.assert_called_once()

    def test_retries_timed_out_preview_reads_once(self):
        route = '/api/view?filename=photo.png&type=input'
        success = {'status': 200, 'mime': 'image/png', 'data': b'preview'}
        for retry_result in (success, TimeoutError()):
            with self.subTest(retry_result=retry_result):
                service = resources.CloudResources()
                self.addCleanup(service.close)
                with patch.object(resources, 'read_resource', side_effect=[URLError(TimeoutError()), retry_result]) as fetch:
                    result = service.request('account', 'credential', route)
                    deadline = monotonic() + 2
                    while result.get('pending') and monotonic() < deadline:
                        sleep(0.01)
                        result = service.request('account', 'credential', route)
                    self.assertEqual(fetch.call_count, 2)
                    if isinstance(retry_result, TimeoutError):
                        self.assertEqual(result['status'], 504)
                        self.assertIn('超时', result['error'])
                    else:
                        self.assertEqual(result['data'], b'preview')

    def test_upload_invalidates_media_without_restarting_pending_library_reads(self):
        service = resources.CloudResources()
        started, release = Event(), Event()
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        blueprint = '/api/global_subgraphs/example'
        models = '/api/assets?include_tags=models&limit=500'
        folders = '/api/experiment/models'
        media = '/api/view?filename=photo.png&type=input'
        routes = (blueprint, models, folders, media)
        calls = []
        def read(route, token, **kwargs):
            calls.append(route)
            version = calls.count(route)
            if len(calls) == len(routes):
                started.set()
            release.wait(2)
            return {'data': str(version).encode(), 'mime': 'application/json', 'status': 200}
        with patch.object(resources, 'read_resource', side_effect=read):
            for route in routes:
                service.request('account', 'credential', route)
            self.assertTrue(started.wait(1))
            service.invalidate('/api/upload/image')
            release.set()
            results = {}
            deadline = monotonic() + 2
            while monotonic() < deadline:
                results = {route: service.request('account', 'credential', route) for route in routes}
                if all(not value.get('pending') for value in results.values()):
                    break
                sleep(0.01)
            self.assertEqual(results[blueprint]['data'], b'1')
            self.assertEqual(results[media]['data'], b'2')
            self.assertEqual(calls.count(blueprint), 1)
            self.assertEqual(calls.count(models), 1)
            self.assertEqual(calls.count(folders), 1)
            self.assertEqual(calls.count(media), 2)

    def test_corrupt_compression_ends_pending_state_with_an_error(self):
        service = resources.CloudResources()
        self.addCleanup(service.close)
        with patch.object(resources, 'read_resource', side_effect=resources.zlib.error('corrupt compression')):
            result = service.request('account', 'credential', '/api/assets')
            deadline = monotonic() + 2
            while result.get('pending') and monotonic() < deadline:
                sleep(0.01)
                result = service.request('account', 'credential', '/api/assets')
            self.assertIn('error', result)

    def test_agent_html_or_empty_http_error_preserves_status_without_crashing(self):
        from email.message import Message
        from urllib.error import HTTPError
        from unittest.mock import Mock
        import io
        for body in (b'<!doctype html><html>502</html>', b''):
            with self.subTest(body=body):
                headers = Message()
                headers['Content-Type'] = 'text/html'
                error = HTTPError('https://cloud.comfy.org/api/agent/identity', 502, 'Bad Gateway', headers, io.BytesIO(body))
                opener = Mock()
                opener.open.side_effect = error
                with patch.object(resources, 'build_opener', return_value=opener):
                    result = resources.read_resource('/api/agent/identity', 'token')
                self.assertEqual(result['status'], 502)
                payload = json.loads(result['data'])
                self.assertIn('502', payload['error'])


if __name__ == '__main__':
    unittest.main()
