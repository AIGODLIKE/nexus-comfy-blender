# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import monotonic, sleep
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('comfy_write_tests')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
operations = importlib.import_module(package.__name__ + '.cloud_operations')
resources = importlib.import_module(package.__name__ + '.cloud_resources')


class Reply(io.BytesIO):
    status = 204


class CloudOperationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.service = operations.CloudOperations(self.root / 'staged')
        self.addCleanup(self.service.close)
        self.owner = ('session-1', 'window-1', 'account-1')

    def completed(self, request_id):
        deadline = monotonic() + 2
        while monotonic() < deadline:
            result = self.service.snapshot(request_id, self.owner)
            if not result.get('pending'):
                return result
            sleep(.005)
        self.fail('Operation did not finish')

    def test_rejects_unknown_targets_and_unscoped_queue_clear_before_network(self):
        with patch.object(operations, 'cloud_write') as network:
            for route in ['https://evil.example/api/assets', '/api/assets/../user', '/api/assets/a?token=secret', '/api/secrets']:
                with self.subTest(route=route), self.assertRaises(ValueError):
                    self.service.start('a' * 32, self.owner, route, 'DELETE', 'credential')
            result = self.service.start('b' * 32, self.owner, '/api/queue', 'POST', 'credential', body={'clear': True})
            self.assertEqual(result['status'], 400)
            network.assert_not_called()

    def test_agent_workflow_copy_is_created_once_without_replacing_an_existing_workflow(self):
        body = {'name': 'Local', 'workflow_json': {'version': 0.4, 'nodes': []}}
        response = {'status': 201, 'data': {'id': 'own-cloud'}}
        with patch.object(operations, 'cloud_write', return_value=response) as network:
            request = ('d' * 32, self.owner, '/api/workflows', 'POST', 'credential')
            self.service.start(*request, body=body)
            self.assertEqual(self.completed('d' * 32)['data']['id'], 'own-cloud')
            self.assertEqual(self.service.start(*request, body=body)['status'], 201)
            network.assert_called_once_with('/api/workflows', 'POST', 'credential', api_key=False, body=body, upload=None)
            with self.assertRaises(ValueError):
                operations.write_route('/api/workflows/existing', 'PUT')

    def test_upload_owns_bytes_after_attachment_is_released_and_never_replays(self):
        source = self.root / 'attachment'
        source.write_bytes(b'original image bytes')
        admitted, release = Event(), Event()

        def send(route, method, token, **kwargs):
            admitted.set()
            self.assertTrue(release.wait(2))
            self.assertEqual(kwargs['upload'][-1].read(), b'original image bytes')
            return {'status': 200, 'data': {'name': 'cloud-hash.png', 'subfolder': '', 'type': 'input'}}

        with patch.object(operations, 'cloud_write', side_effect=send) as network:
            request_id = 'c' * 32
            params = dict(attachment=source, name='photo.png', mime='image/png', fields={'type': 'input'})
            self.assertTrue(self.service.start(request_id, self.owner, '/api/upload/image', 'POST', 'credential', **params)['pending'])
            self.assertTrue(admitted.wait(1))
            source.unlink()
            self.assertTrue(self.service.start(request_id, self.owner, '/api/upload/image', 'POST', 'credential', **params)['pending'])
            release.set()
            self.assertEqual(self.completed(request_id)['data']['name'], 'cloud-hash.png')
            self.assertEqual(self.service.snapshot(request_id, ('other', 'window-1', 'account-1'))['status'], 404)
            network.assert_called_once()
        self.assertEqual(list((self.root / 'staged').iterdir()), [])

    def test_deleted_asset_success_does_not_parse_empty_json(self):
        with patch.object(operations, 'build_opener') as opener:
            opener.return_value.open.return_value = Reply()
            self.assertEqual(operations.cloud_write('/api/assets/private', 'DELETE', 'credential'), {'status': 204, 'data': None})

    def test_multipart_sends_the_actual_file_with_an_exact_body_length(self):
        with tempfile.TemporaryFile() as source:
            source.write(b'actual-file-bytes')
            source.flush()
            reply = Reply(b'{"name":"cloud.png"}')
            reply.status = 201
            with patch.object(operations, 'build_opener') as opener:
                opener.return_value.open.return_value = reply
                result = operations.cloud_write('/api/upload/image', 'POST', 'credential', upload=({'type': 'input'}, 'image', 'photo.png', 'image/png', source))
                request = opener.return_value.open.call_args.args[0]
                body = b''.join(request.data)
                self.assertEqual(int(request.get_header('Content-length')), len(body))
                self.assertIn(b'name="image"; filename="photo.png"\r\nContent-Type: image/png\r\n\r\nactual-file-bytes\r\n', body)
                self.assertLess(body.index(b'name="type"'), body.index(b'name="image"'))
                self.assertEqual(result, {'status': 201, 'data': {'name': 'cloud.png'}})

    def test_task_cancellation_does_not_wait_for_an_upload(self):
        source = self.root / 'attachment'
        source.write_bytes(b'bytes')
        started, release = Event(), Event()

        def send(route, method, token, **kwargs):
            if route == '/api/upload/image':
                started.set()
                self.assertTrue(release.wait(2))
                return {'status': 200, 'data': {'name': 'cloud.png'}}
            return {'status': 200, 'data': {'status': 'cancelled'}}

        with patch.object(operations, 'cloud_write', side_effect=send):
            self.service.start('f' * 32, self.owner, '/api/upload/image', 'POST', 'credential', attachment=source, name='photo.png')
            self.assertTrue(started.wait(1))
            try:
                state = self.service.start('1' * 32, self.owner, '/api/jobs/job-1/cancel', 'POST', 'credential')
                self.assertTrue(state.get('pending'))
                self.assertEqual(self.completed('1' * 32)['status'], 200)
                self.assertTrue(self.service.snapshot('f' * 32, self.owner)['pending'])
            finally:
                release.set()
                self.completed('f' * 32)

    def test_agent_turn_does_not_wait_for_an_upload_and_is_not_replayed(self):
        source = self.root / 'attachment'
        source.write_bytes(b'bytes')
        started, release = Event(), Event()
        def send(route, method, token, **kwargs):
            if route == '/api/upload/image':
                started.set()
                self.assertTrue(release.wait(2))
                return {'status': 200, 'data': {'name': 'cloud.png'}}
            return {'status': 202, 'data': {'message_id': 'accepted'}}
        with patch.object(operations, 'cloud_write', side_effect=send) as network:
            self.service.start('a' * 32, self.owner, '/api/upload/image', 'POST', 'credential', attachment=source, name='photo.png')
            self.assertTrue(started.wait(1))
            try:
                values = ('b' * 32, self.owner, '/api/agent/threads/chat-1/messages', 'POST', 'credential')
                self.service.start(*values, body={'message': 'hello'})
                self.assertEqual(self.completed('b' * 32)['status'], 202)
                self.assertEqual(self.service.start(*values, body={'message': 'hello'})['status'], 202)
                self.assertEqual(network.call_count, 2)
                self.assertTrue(self.service.snapshot('a' * 32, self.owner)['pending'])
            finally:
                release.set()
                self.completed('a' * 32)

    def test_stl_upload_uses_a_cloud_asset_reference_and_model_mime(self):
        source = self.root / 'mesh'
        source.write_bytes(b'solid mesh\nendsolid mesh')
        reply = {'status': 201, 'data': {'id': 'asset-1', 'asset_hash': 'blake3:server-content', 'name': 'display.stl'}}
        with patch.object(operations, 'cloud_write', return_value=reply) as send:
            self.service.start('2' * 32, self.owner, '/api/upload/image', 'POST', 'credential', attachment=source, name='mesh.stl')
            result = self.completed('2' * 32)
            request = send.call_args
            self.assertEqual(request.args[0], '/api/assets')
            self.assertEqual(request.kwargs['upload'][1:4], ('file', 'mesh.stl', 'model/stl'))
            self.assertEqual(result['status'], 200)
            self.assertEqual(result['data']['name'], 'blake3:server-content')
            self.assertEqual(result['data']['asset']['hash'], 'blake3:server-content')

    def test_public_or_immutable_asset_is_never_written(self):
        details = {'status': 200, 'data': json.dumps({'id': 'public', 'is_immutable': True}).encode()}
        with patch.object(resources, 'read_resource', return_value=details), patch.object(operations, 'cloud_write') as write:
            self.service.start('d' * 32, self.owner, '/api/assets/public', 'DELETE', 'credential')
            self.assertEqual(self.completed('d' * 32)['status'], 403)
            write.assert_not_called()

    def test_asset_write_stops_when_service_closes_or_network_is_disabled_during_verification(self):
        for stop in ('close', 'offline'):
            with self.subTest(stop=stop):
                service = operations.CloudOperations(self.root / 'staged')
                self.addCleanup(service.close)
                def details(*args, **kwargs):
                    if stop == 'close':
                        service.close()
                    else:
                        service.allowed = lambda: False
                    return {'status': 200, 'data': b'{"id":"private","tags":[]}'}
                with patch.object(resources, 'read_resource', side_effect=details), patch.object(operations, 'cloud_write', return_value={'status': 204, 'data': None}) as write:
                    self.service = service
                    service.start('a' * 32, self.owner, '/api/assets/private', 'DELETE', 'credential')
                    self.assertEqual(self.completed('a' * 32)['status'], 503)
                    write.assert_not_called()

    def test_batch_cancellation_stops_before_the_next_job_after_service_closure(self):
        def cancel(*args, **kwargs):
            self.service.close()
            return {'status': 200, 'data': {}}
        with patch.object(operations, 'cloud_write', side_effect=cancel) as write:
            self.service.start('b' * 32, self.owner, '/api/jobs/cancel', 'POST', 'credential', body={'job_ids': ['job-1', 'job-2']})
            result = self.completed('b' * 32)
            self.assertEqual(result['status'], 503)
            self.assertEqual(result['data']['accepted'], ['job-1'])
            write.assert_called_once_with('/api/jobs/job-1/cancel', 'POST', 'credential', api_key=False, body={})

    def test_network_failure_is_uncertain_and_does_not_repeat_or_keep_staging(self):
        source = self.root / 'attachment'
        source.write_bytes(b'bytes')
        with patch.object(operations, 'cloud_write', side_effect=OSError('lost response')) as write:
            self.service.start('e' * 32, self.owner, '/api/upload/image', 'POST', 'credential', attachment=source, name='photo.png', fields={})
            result = self.completed('e' * 32)
            self.assertEqual(result['status'], 502)
            self.assertEqual(result['data']['error']['type'], 'operation_uncertain')
            self.assertEqual(list((self.root / 'staged').iterdir()), [])
            write.assert_called_once()

    def test_agent_non_json_and_credential_bearing_http_errors_are_sanitized(self):
        from urllib.error import HTTPError
        from unittest.mock import Mock
        import io
        html_error = HTTPError('https://cloud.comfy.org/api/agent/threads', 502, 'Bad Gateway', {}, io.BytesIO(b'<!doctype html><html><body>502</body></html>'))
        opener = Mock()
        opener.open.side_effect = html_error
        with patch.object(operations, 'build_opener', return_value=opener):
            result = operations.cloud_write('/api/agent/threads', 'POST', 'secret-token', body={})
        self.assertEqual(result['status'], 502)
        self.assertNotIn('<html', result['data']['message'].lower())
        json_error = HTTPError('https://cloud.comfy.org/api/agent/threads', 403, 'Forbidden', {}, io.BytesIO(b'{"error":"bad secret-token"}'))
        opener.open.side_effect = json_error
        with patch.object(operations, 'build_opener', return_value=opener):
            result = operations.cloud_write('/api/agent/threads', 'POST', 'secret-token', body={})
        self.assertEqual(result['status'], 403)
        self.assertNotIn('secret-token', json.dumps(result['data']))


if __name__ == '__main__':
    unittest.main()
