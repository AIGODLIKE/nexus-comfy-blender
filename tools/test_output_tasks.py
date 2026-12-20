# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import io
import gzip
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from urllib.request import Request
from urllib.response import addinfourl
from urllib.error import HTTPError
from unittest.mock import patch
from threading import Event

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('nexus_output_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
module = importlib.import_module(package.__name__ + '.output_tasks')
OutputTasks = module.OutputTasks


class Cloud:
    key = 'test-secret'

    def __init__(self, *, fail=False, size=4):
        self.submissions = 0
        self.downloads = 0
        self.fail = fail
        self.size = size

    def request(self, path, body=None, **kwargs):
        if body is not None:
            self.submissions += 1
            if self.fail:
                raise OSError('connection lost')
            return {'id': 'job-1', 'urls': {'self': '/api/v2/jobs/job-1'}}
        return {'id': 'job-1', 'status': 'succeeded', 'outputs': [{'node_id': '2', 'id': 'asset-1', 'name': 'image.png', 'size_bytes': self.size, 'url': '/api/v2/assets/asset-1/content'}]}

    def submit(self, prompt, identity):
        return self.request('/api/v2/jobs', {'workflow': prompt}, submission_key=identity)

    def job(self, identity, url=None):
        return self.request(url or '/api/v2/jobs/' + identity)

    def download(self, output, path, allowance, *, on_bytes=None):
        self.downloads += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'data')
        if on_bytes is not None:
            on_bytes(4)
        return 4


class OutputTaskTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.tasks = OutputTasks(self.root)
        self.tasks.client = Cloud()
        self.tasks.connection = 'connected'
        self.tasks.defs = {'SaveImage': {}}
        self.outputs = [{'node': '2', 'media': 'image', 'usage': 'reference'}]
        self.prompt = {'2': {'class_type': 'SaveImage', 'inputs': {'images': ['1', 0]}}}

    def tearDown(self):
        self.tasks.pool.shutdown(wait=True)
        self.tasks.close()
        self.temporary.cleanup()

    def start(self):
        target = {'session': 'test', 'blend': '', 'scene': 'Scene', 'scene_uid': 1, 'objects': {}, 'collections': {}}
        identity = self.tasks.start(self.prompt, self.outputs, target, self.root / 'materials')
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        return identity

    def test_download_resume_and_restart_never_resubmit_or_automatically_import(self):
        identity = self.start()
        self.assertEqual(self.tasks.records[identity]['status'], 'ready')
        self.assertEqual(self.tasks.client.submissions, 1)
        self.tasks.automatic.discard(identity)
        self.tasks.resume(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.client.submissions, 1)
        self.assertEqual(self.tasks.client.downloads, 1)
        restored = OutputTasks(self.root)
        try:
            self.assertEqual(restored.records[identity]['job'], 'job-1')
            self.assertFalse(restored.automatic)
            self.assertNotIn('test-secret', json.dumps(restored.records))
        finally:
            restored.close()

    def test_regular_workflow_finishes_with_previews_without_importing_into_blender(self):
        prompt = {**self.prompt, '1': {'class_type': 'Generator', 'inputs': {}}}
        identity = self.tasks.start(prompt, [], None, self.root / 'materials', preview=True, request_id='a' * 32, workflow='workflows/example.json', sources={'2': {'node': '1', 'slot': 0, 'media': 'image'}})
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        record = self.tasks.records[identity]
        self.assertEqual(record['status'], 'complete')
        self.assertEqual(record['files'][0]['name'], 'image.png')
        self.assertNotIn(identity, self.tasks.automatic)
        self.assertEqual(self.tasks.start(self.prompt, [], None, self.root / 'materials', preview=True, request_id='a' * 32), identity)
        self.assertEqual(self.tasks.client.submissions, 1)
        restored = OutputTasks(self.root)
        try:
            self.assertEqual(restored.records[identity]['status'], 'complete')
            self.assertEqual(restored.records[identity]['workflow'], 'workflows/example.json')
            self.assertEqual(restored.records[identity]['sources'], {'2': {'node': '1', 'slot': 0, 'media': 'image'}})
            self.assertFalse(restored.load_errors)
        finally:
            restored.close()

    def test_following_an_agent_job_receives_results_once_without_submitting_generation(self):
        self.tasks.account = 'account-1'
        identity = self.tasks.follow('job-1', 'workflows/agent.json', self.root / 'materials')
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'complete')
        self.assertEqual(self.tasks.records[identity]['files'][0]['name'], 'image.png')
        self.assertEqual(self.tasks.follow('job-1', 'workflows/agent.json', self.root / 'materials'), identity)
        self.assertEqual(self.tasks.client.submissions, 0)
        self.assertEqual(self.tasks.client.downloads, 1)

    def test_saved_view_matches_type_folder_and_most_recent_result(self):
        self.tasks.records = {
            'old': {'id': 'old', 'account': 'account', 'created': 1, 'files': [{'node': '2', 'asset': 'old', 'name': 'image.png'}], 'node_outputs': {'2': {'images': [{'id': 'old', 'filename': 'image.png', 'subfolder': 'first', 'type': 'output'}]}}},
            'new': {'id': 'new', 'account': 'account', 'created': 2, 'files': [{'node': '2', 'asset': 'new', 'name': 'image.png'}], 'node_outputs': {'2': {'images': [{'id': 'new', 'filename': 'image.png', 'subfolder': 'second', 'type': 'output'}]}}},
            'latest': {'id': 'latest', 'account': 'account', 'created': 3, 'files': [{'node': '2', 'asset': 'latest', 'name': 'image.png'}], 'node_outputs': {'2': {'images': [{'id': 'latest', 'filename': 'image.png', 'subfolder': 'second', 'type': 'output'}]}}}
        }
        self.assertEqual(self.tasks.saved_resource('account', '/api/view?filename=image.png&subfolder=first&type=output')[0]['id'], 'old')
        self.assertEqual(self.tasks.saved_resource('account', '/api/view?filename=image.png&subfolder=second&type=output')[0]['id'], 'latest')
        self.assertIsNone(self.tasks.saved_resource('account', '/api/view?filename=image.png&subfolder=second&type=temp'))
        self.assertIsNone(self.tasks.saved_resource('account', '/api/view?filename=image.png&subfolder=missing&type=output'))

    def test_editor_history_keeps_status_but_sends_results_for_the_requested_workflow(self):
        item = {'node': '2', 'asset': 'image-asset', 'name': 'saved.png'}
        node_outputs = {'2': {'images': [{'filename': 'saved.png'}]}}
        self.tasks.account = 'account'
        self.tasks.records = {
            name: {'id': name, 'account': 'account', 'workflow': name, 'files': [item], 'node_outputs': node_outputs}
            for name in ('first', 'second')
        }
        self.tasks.active.add('second')
        records = {task['id']: task for task in self.tasks.editor_snapshot('first')['tasks']}
        self.assertEqual(records['first']['node_outputs'], node_outputs)
        self.assertEqual(records['second']['node_outputs'], {})
        self.assertTrue(records['second']['active'])
        records['first']['files'][0]['placement'] = {'ready': True}
        self.assertNotIn('placement', item)
        self.assertEqual(self.tasks.editor_snapshot('second')['tasks'][1]['node_outputs'], node_outputs)

    def test_model_content_cannot_be_used_as_an_image_thumbnail(self):
        self.tasks.records = {'model': {'id': 'model', 'account': 'account', 'created': 1, 'files': [{'node': '2', 'asset': 'model-asset', 'mime': 'model/gltf-binary', 'name': 'model.glb'}]}}
        self.assertIsNotNone(self.tasks.saved_resource('account', '/api/assets/model-asset/content'))
        self.assertIsNone(self.tasks.saved_resource('account', '/api/assets/model-asset/preview'))
        self.assertIsNone(self.tasks.saved_resource('account', '/api/assets/model-asset/thumbnail'))
        self.assertIsNone(self.tasks.saved_resource('account', '/api/view?asset_id=model-asset&res=512'))

    def test_hashed_image_previews_reuse_saved_assets_for_the_same_account(self):
        item = {'node': '2', 'asset': 'image-asset', 'mime': 'image/png', 'name': 'saved.png'}
        self.tasks.records = {'task': {'id': 'task', 'account': 'account', 'created': 1, 'files': [item]}}
        route = '/api/view?asset_id=image-asset&filename=' + 'a' * 64 + '.png&res=512'
        self.assertEqual(self.tasks.saved_resource('account', route)[1], item)
        self.assertIsNone(self.tasks.saved_resource('different-account', route))

    def test_followed_job_recovers_its_actual_branch_for_existing_result_import(self):
        client = module.CloudClient('', token_provider=lambda: 'account-token')
        self.tasks.client, self.tasks.account = client, 'account'
        workflow = {'prompt': {'1': {'class_type': 'Generator', 'inputs': {}}, '2': {'class_type': 'SaveImage', 'inputs': {'images': ['1', 0]}}}, 'extra_data': {'api_key_comfy_org': 'server-secret'}}
        with patch.object(client, 'request', side_effect=[
            {'id': 'job-1', 'status': 'completed', 'outputs': {}, 'workflow': workflow},
            {'job_id': 'job-1', 'assets': [{'id': 'asset-1', 'node_id': '2', 'name': 'image.png', 'size': 4, 'mime_type': 'image/png'}], 'pagination': {'has_more': False, 'total': 1}},
        ]) as request, patch.object(client, 'download', side_effect=Cloud().download):
            identity = self.tasks.follow('job-1', 'workflows/agent.json', self.root / 'materials')
            self.tasks.pool.submit(lambda: None).result(timeout=5)
        source = {'node': '1', 'slot': 0, 'media': 'image'}
        self.assertEqual(self.tasks.records[identity]['sources'], {'2': source})
        target = {'session': 'test', 'blend': '', 'scene': 'Scene', 'scene_uid': 1, 'objects': {}, 'collections': {}}
        imported = self.tasks.prepare_import('workflows/agent.json', source, {'node': 'added-later', 'media': 'image', 'usage': 'reference'}, target)
        self.assertEqual(self.tasks.records[imported]['files'][0]['asset'], 'asset-1')
        self.assertTrue(all(len(call.args) == 1 for call in request.call_args_list))
        self.assertNotIn('server-secret', json.dumps(self.tasks.records))

    def test_server_result_does_not_guess_between_multiple_input_branches(self):
        client = module.CloudClient('', token_provider=lambda: 'account-token')
        with patch.object(client, 'request', side_effect=[
            {'id': 'job-1', 'status': 'completed', 'outputs': {}, 'workflow': {'prompt': {'1': {}, '3': {}, '2': {'inputs': {'a': ['1', 0], 'b': ['3', 0]}}}}},
            {'job_id': 'job-1', 'assets': [{'id': 'asset-1', 'node_id': '2', 'name': 'image.png', 'size': 4}], 'pagination': {'has_more': False, 'total': 1}},
        ]):
            self.assertEqual(client.job('job-1')['sources'], {})

    def test_existing_import_selects_only_the_requested_media_kind(self):
        self.tasks.account = 'account'
        identity = self.start()
        record = self.tasks.records[identity]
        source = {'node': '1', 'slot': 0, 'media': 'image'}
        self.tasks._update(identity, workflow='workflow', sources={'2': source}, files=[*record['files'], {**record['files'][0], 'name': 'model.glb', 'asset': 'model-asset', 'mime': 'model/gltf-binary'}])
        imported = self.tasks.prepare_import('workflow', source, {'node': 'new-output', 'media': 'image', 'usage': 'reference'}, record['target'])
        self.assertEqual([item['asset'] for item in self.tasks.records[imported]['files']], ['asset-1'])


    def test_existing_result_import_reuses_local_files_and_survives_restart_without_submitting(self):
        self.tasks.account = 'account-1'
        identity = self.start()
        source = {'node': '1', 'slot': 0, 'media': 'image'}
        original = self.tasks._update(identity, workflow='workflows/example.json', sources={'2': source})
        spec = {'node': 'added-later', 'media': 'image', 'usage': 'reference'}
        imported = self.tasks.prepare_import('workflows/example.json', source, spec, original['target'])
        self.assertEqual(self.tasks.records[imported]['files'], original['files'])
        self.assertEqual(self.tasks.records[imported]['source_task'], identity)
        self.assertEqual(self.tasks.prepare_import('workflows/example.json', source, spec, original['target']), imported)
        with self.assertRaisesRegex(ValueError, '本机导入'):
            self.tasks.resume(imported)
        self.assertEqual(self.tasks.client.submissions, 1)
        self.assertEqual(self.tasks.client.downloads, 1)
        restored = OutputTasks(self.root)
        try:
            restored.account = 'account-1'
            self.assertFalse(restored.load_errors)
            self.assertEqual(restored.prepare_import('workflows/example.json', source, spec, original['target']), imported)
        finally:
            restored.close()

    def test_existing_import_uses_latest_matching_branch_and_never_another_account_or_workflow(self):
        self.tasks.account = 'account-1'
        identity = self.start()
        source = {'node': '1', 'slot': 0, 'media': 'image'}
        original = self.tasks._update(identity, workflow='workflows/example.json', sources={'2': source})
        latest = {**original, 'id': 'b' * 32, 'created': original['created'] + 1}
        self.tasks._save(latest)
        self.tasks._save({**latest, 'id': 'c' * 32, 'created': latest['created'] + 1, 'account': 'another-account'})
        self.tasks._save({**latest, 'id': 'd' * 32, 'created': latest['created'] + 2, 'sources': {'2': {**source, 'slot': 1}}})
        self.tasks._save({**latest, 'id': 'e' * 32, 'created': latest['created'] + 3, 'workflow': 'workflows/another.json'})
        spec = {'node': 'added-later', 'media': 'image', 'usage': 'reference'}
        imported = self.tasks.prepare_import('workflows/example.json', source, spec, original['target'])
        self.assertEqual(self.tasks.records[imported]['source_task'], latest['id'])
        saved_output = self.tasks.prepare_import('workflows/example.json', {'node': '2', 'slot': 0, 'media': 'image'}, spec, original['target'])
        self.assertEqual(self.tasks.records[saved_output]['source_task'], 'd' * 32)
        with self.assertRaisesRegex(ValueError, '没有已保存'):
            self.tasks.prepare_import('workflows/missing.json', source, spec, original['target'])
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_switching_accounts_hides_old_tasks_and_blocks_receiving_them(self):
        self.tasks.account = 'first-account'
        identity = self.start()
        self.tasks.account = 'second-account'
        self.assertEqual(self.tasks.snapshot()['tasks'], [])
        with self.assertRaisesRegex(ValueError, '原账号'):
            self.tasks.resume(identity)

    def test_other_accounts_cannot_confirm_a_submission_or_approve_its_download(self):
        self.tasks.account = 'first-account'
        identity = self.start()
        self.tasks.automatic.clear()
        self.tasks._update(identity, status='uncertain', job=None)
        self.tasks.account = 'second-account'
        with self.assertRaises(ValueError):
            self.tasks.confirm_absent(identity)
        self.assertEqual(self.tasks.records[identity]['status'], 'uncertain')
        self.tasks._update(identity, status='download_confirmation', job='job-1', download_bytes=module.DOWNLOAD_LIMIT + 1)
        with self.assertRaises(ValueError):
            self.tasks.confirm_download(identity)
        self.assertNotIn(identity, self.tasks.approved)

    def test_another_accounts_uncertain_submission_does_not_block_the_selected_account(self):
        self.tasks.account = 'first-account'
        self.tasks.client = Cloud(fail=True)
        identity = self.start()
        self.assertEqual(self.tasks.records[identity]['status'], 'uncertain')
        self.tasks.automatic.clear()
        self.tasks.account = 'second-account'
        self.tasks.client = Cloud()
        next_identity = self.start()
        self.assertEqual(self.tasks.records[next_identity]['status'], 'ready')
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_automatic_account_connection_preserves_a_manually_selected_api_connection(self):
        client = self.tasks.client
        self.tasks.auth_mode = 'api'
        self.tasks.connect('', token_provider=lambda: 'account-token', account='account-1', automatic=True)
        self.assertIs(self.tasks.client, client)
        self.assertEqual(self.tasks.auth_mode, 'api')

    def test_disconnecting_a_key_cannot_be_undone_by_its_pending_verification_or_account_restore(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def definitions(*args, **kwargs):
            entered.set()
            release.wait(2)
            return {'SaveImage': {}}
        with patch.object(module.CloudClient, 'definitions', side_effect=definitions):
            self.tasks.connect('session-key')
            self.assertTrue(entered.wait(2))
            self.tasks.disconnect_key()
            release.set()
            self.tasks.pool.submit(lambda: None).result(timeout=3)
        self.tasks.connect('', token_provider=lambda: 'account-token', account='account-1', automatic=True)
        state = self.tasks.snapshot()
        self.assertEqual(state['connection'], 'disconnected')
        self.assertEqual(state['authMode'], 'api')
        self.assertIsNone(state['account'])
        self.assertIsNone(self.tasks.client)

    def test_invalid_key_is_rejected_before_replacing_the_current_connection(self):
        with patch.object(module.CloudClient, 'definitions', return_value={'SaveImage': {}}):
            self.tasks.connect('working-key')
            self.tasks.pool.submit(lambda: None).result(timeout=3)
        previous = self.tasks.client
        for key in ('', 'has space', 'has\x00null', '密钥'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.tasks.connect(key)
        self.assertIs(self.tasks.client, previous)
        self.assertEqual(self.tasks.snapshot()['connection'], 'connected')
        response = addinfourl(io.BytesIO(b'{}'), {}, module.ORIGIN + '/api/user', 200)
        with patch.object(previous.opener, 'open', return_value=response):
            self.assertEqual(previous.request('/api/user'), {})

    def test_connection_retains_the_official_authorization_error(self):
        with patch.object(module.CloudClient, 'definitions', side_effect=module.CloudHTTPError(401)):
            self.tasks.connect('expired-key')
            self.tasks.pool.submit(lambda: None).result(timeout=3)
        self.assertIn('已失效', self.tasks.snapshot()['message'])
        self.assertNotIn('expired-key', self.tasks.snapshot()['message'])

    def test_automatic_reconnection_is_idempotent_while_account_work_is_active(self):
        self.tasks.account = 'account-1'
        self.tasks.auth_mode = 'account'
        self.tasks.active.add('active-task')
        client = self.tasks.client
        self.tasks.connect('', token_provider=lambda: 'account-token', account='account-1', automatic=True)
        self.assertIs(self.tasks.client, client)

    def test_account_results_with_null_node_outputs_still_use_the_asset_node_identity(self):
        client = module.CloudClient('', token_provider=lambda: 'account-token')
        with patch.object(client, 'request', side_effect=[
            {'id': 'job-1', 'status': 'completed', 'outputs': None},
            {'job_id': 'job-1', 'assets': [{'id': 'asset-1', 'node_id': '2', 'name': 'image.png', 'size': 4}], 'pagination': {'has_more': False, 'total': 1}},
        ]):
            result = client.job('job-1')
        self.assertEqual(result['outputs'][0]['node_id'], '2')
        self.assertEqual(result['node_outputs'], {})

    def test_malformed_account_result_pagination_fails_without_submitting_anything(self):
        client = module.CloudClient('', token_provider=lambda: 'account-token')
        with patch.object(client, 'request', side_effect=[
            {'id': 'job-1', 'status': 'completed', 'outputs': {}},
            {'job_id': 'job-1', 'assets': [], 'pagination': {'total': 'invalid'}},
        ]) as request:
            with self.assertRaisesRegex(ValueError, '分页无效'):
                client.job('job-1')
        self.assertTrue(all(len(call.args) == 1 for call in request.call_args_list))

    def test_received_outputs_remain_available_when_a_later_file_fails(self):
        client = self.tasks.client
        result = client.job('job-1')
        result['node_outputs'] = {'2': {'3d': [{'filename': 'mesh.glb', 'id': 'asset-1'}]}}
        result['outputs'].append({**result['outputs'][0], 'id': 'asset-2', 'node_id': '3', 'name': 'later.png'})
        download = client.download
        def receive(output, *args, **kwargs):
            if output['id'] == 'asset-2':
                raise OSError('connection lost')
            return download(output, *args, **kwargs)
        with patch.object(client, 'job', return_value=result), patch.object(client, 'download', side_effect=receive):
            identity = self.tasks.start(self.prompt, [], None, self.root / 'materials', preview=True)
            self.tasks.pool.submit(lambda: None).result(timeout=5)
        record = self.tasks.snapshot()['tasks'][0]
        self.assertEqual(record['id'], identity)
        self.assertEqual(record['status'], 'receive_error')
        self.assertEqual(record['node_outputs'], result['node_outputs'])
        self.assertEqual([f['asset'] for f in record['files']], ['asset-1'])

    def test_malformed_result_node_is_rejected_before_any_download(self):
        client = self.tasks.client
        result = client.job('job-1')
        result['outputs'].append({**result['outputs'][0], 'id': 'asset-2', 'node_id': None})
        with patch.object(client, 'job', return_value=result):
            identity = self.tasks.start(self.prompt, [], None, self.root / 'materials', preview=True)
            self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(client.downloads, 0)
        self.assertEqual(self.tasks.records[identity]['status'], 'receive_error')
        self.assertIn('未开始下载', self.tasks.records[identity]['message'])

    def test_account_requests_use_refreshed_bearers_and_the_supported_job_protocol(self):
        requests = []
        tokens = iter(['first-token', 'refreshed-token', 'refreshed-token'])
        replies = iter([
            {'prompt_id': 'job-1'},
            {'id': 'job-1', 'status': 'completed', 'outputs': {'2': {'text': ['done']}, '3': {'images': [{'asset_id': 'asset-1'}]}, '4': {'images': [{'id': 'asset-1'}]}}},
            {'job_id': 'job-1', 'assets': [{'id': 'asset-1', 'node_id': '2', 'name': 'result.png', 'size': 4, 'mime_type': 'image/png'}], 'pagination': {'has_more': False, 'total': 1}},
        ])
        def respond(request, **kwargs):
            requests.append(request)
            return addinfourl(io.BytesIO(json.dumps(next(replies)).encode()), {}, request.full_url, 200)
        client = module.CloudClient('', token_provider=lambda: next(tokens))
        client.opener = types.SimpleNamespace(open=respond)
        self.assertEqual(client.submit(self.prompt, 'request-1', client_id='editor-client'), {'id': 'job-1'})
        job = client.job('job-1')
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['outputs'][0]['size_bytes'], 4)
        self.assertEqual({item['node_id'] for item in job['outputs']}, {'3', '4'})
        self.assertEqual(job['node_outputs']['2']['text'], ['done'])
        self.assertEqual(requests[0].full_url, 'https://cloud.comfy.org/api/prompt')
        submitted = json.loads(requests[0].data)
        self.assertEqual(submitted['client_id'], 'editor-client')
        self.assertEqual(submitted['prompt'], self.prompt)
        self.assertEqual(submitted['extra_data'], {'comfy_usage_source': 'nexus-comfy', 'auth_token_comfy_org': 'first-token'})
        self.assertEqual(requests[0].get_header('Authorization'), 'Bearer ' + submitted['extra_data']['auth_token_comfy_org'])
        self.assertEqual(requests[1].get_header('Authorization'), 'Bearer refreshed-token')
        self.assertTrue(all(request.get_header('X-api-key') is None for request in requests))

    def test_account_submission_does_not_persist_node_credentials(self):
        requests = []
        def respond(request, **kwargs):
            requests.append(request)
            return addinfourl(io.BytesIO(b'{"prompt_id":"job-1"}'), {}, request.full_url, 200)
        client = module.CloudClient('', token_provider=lambda: 'account-token')
        client.opener = types.SimpleNamespace(open=respond)
        self.tasks.client, self.tasks.account = client, 'account'
        original = json.dumps(self.prompt, sort_keys=True)
        with patch.object(client, 'job', return_value={'id': 'job-1', 'status': 'succeeded', 'outputs': [], 'node_outputs': {}}):
            identity = self.tasks.start(self.prompt, [], None, self.root / 'materials', preview=True, workflow='workflows/partner.json', client_id='editor-client')
            self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'complete')
        self.assertEqual(json.loads(requests[0].data)['extra_data']['auth_token_comfy_org'], 'account-token')
        self.assertEqual(json.dumps(self.prompt, sort_keys=True), original)
        self.assertNotIn('account-token', json.dumps(self.tasks.snapshot()))
        self.assertNotIn('account-token', (self.tasks.root / (identity + '.json')).read_text())

    def test_account_submission_waits_for_authorization_before_sending(self):
        for token in (None, ''):
            with self.subTest(token=token):
                client = module.CloudClient('', token_provider=lambda: token)
                with patch.object(client.opener, 'open') as request, self.assertRaisesRegex(ValueError, '账号授权正在恢复'):
                    client.submit(self.prompt, 'request-1')
                request.assert_not_called()

    def test_api_key_submission_keeps_the_v2_contract(self):
        requests = []
        def respond(request, **kwargs):
            requests.append(request)
            return addinfourl(io.BytesIO(b'{"id":"job-1"}'), {}, request.full_url, 200)
        client = module.CloudClient('test-secret')
        client.opener = types.SimpleNamespace(open=respond)
        self.assertEqual(client.submit(self.prompt, 'request-1'), {'id': 'job-1'})
        self.assertEqual(requests[0].full_url, 'https://cloud.comfy.org/api/v2/jobs')
        self.assertEqual(requests[0].get_header('Idempotency-key'), 'request-1')
        self.assertEqual(requests[0].get_header('Authorization'), 'Bearer test-secret')
        self.assertEqual(requests[0].get_header('X-api-key'), 'test-secret')
        self.assertEqual(json.loads(requests[0].data), {'workflow': self.prompt, 'extra_data': {'api_key_comfy_org': 'test-secret'}})

    def test_unknown_submission_cannot_be_resubmitted(self):
        self.tasks.client = Cloud(fail=True)
        identity = self.start()
        self.assertEqual(self.tasks.records[identity]['status'], 'uncertain')
        with self.assertRaises(ValueError):
            self.tasks.resume(identity)
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_missing_download_is_received_again_without_generating(self):
        identity = self.start()
        path = Path(self.tasks.records[identity]['files'][0]['path'])
        path.unlink()
        self.tasks.resume(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(path.read_bytes(), b'data')
        self.assertEqual(self.tasks.client.submissions, 1)
        self.assertEqual(len(self.tasks.records[identity]['files']), 1)

    def test_changed_download_is_not_accepted_even_with_the_same_size(self):
        identity = self.start()
        path = Path(self.tasks.records[identity]['files'][0]['path'])
        path.write_bytes(b'edit')
        self.tasks.resume(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'receive_error')
        self.assertEqual(path.read_bytes(), b'edit')

    def test_known_job_is_recoverable_without_its_query_url(self):
        identity = self.start()
        self.tasks.records[identity].pop('job_url')
        self.tasks.resume(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'ready')
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_invalid_manual_job_can_be_corrected_without_losing_the_original_record(self):
        self.tasks.client = Cloud(fail=True)
        identity = self.start()
        self.tasks.resume(identity, job='wrong-job')
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertIsNone(self.tasks.records[identity]['job'])
        self.tasks.resume(identity, job='job-1')
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'ready')
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_automatic_import_pending_keeps_the_page_polling(self):
        identity = self.start()
        self.assertTrue(self.tasks.snapshot()['tasks'][0]['active'])
        self.tasks.automatic.discard(identity)
        self.assertFalse(self.tasks.snapshot()['tasks'][0]['active'])

    def test_malformed_history_does_not_break_status_or_allow_a_new_paid_job(self):
        folder = self.root / 'output-tasks'
        folder.mkdir()
        path = folder / 'damaged.json'
        path.write_text(json.dumps({'id': 'damaged', 'job': None, 'status': 'submitting', 'outputs': None, 'target': {}, 'directory': '', 'files': None, 'imported': [], 'message': ''}))
        damaged_source = folder / 'damaged-source.json'
        damaged_source.write_text(json.dumps({
            'id': 'damaged-source', 'job': None, 'status': 'submitting', 'preview': True,
            'created': 1, 'bytes': 0, 'outputs': [], 'directory': str(self.root),
            'files': [], 'imported': [], 'message': '',
            'sources': {'2': {'node': '1', 'slot': 0, 'media': ['image']}},
        }))
        restored = OutputTasks(self.root)
        try:
            self.assertEqual(restored.snapshot()['tasks'], [])
            self.assertTrue(restored.snapshot()['message'])
            restored.client, restored.defs, restored.connection = Cloud(), self.tasks.defs, 'connected'
            with self.assertRaises(ValueError):
                restored.start(self.prompt, self.outputs, {}, self.root / 'materials')
            self.assertTrue(path.exists())
            self.assertTrue(damaged_source.exists())
        finally:
            restored.close()

    def test_reconnecting_cannot_submit_using_the_previous_account(self):
        entered, release = Event(), Event()
        def definitions(client):
            entered.set()
            release.wait(5)
            return {'SaveImage': {}}
        with patch.object(module.CloudClient, 'definitions', definitions):
            self.tasks.connect('replacement-secret')
            self.assertTrue(entered.wait(5))
            try:
                with self.assertRaises(ValueError):
                    self.tasks.start(self.prompt, self.outputs, {}, self.root / 'materials')
            finally:
                release.set()
                self.tasks.pool.submit(lambda: None).result(timeout=5)

    def test_disk_failure_after_submission_retains_the_known_job_for_recovery(self):
        write = module.write_object
        def fail_after_acceptance(path, record):
            if record.get('job'):
                raise OSError('disk full')
            write(path, record)
        with patch.object(module, 'write_object', fail_after_acceptance):
            identity = self.start()
        self.assertEqual(self.tasks.records[identity]['job'], 'job-1')
        self.tasks.resume(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.records[identity]['status'], 'ready')
        self.assertEqual(self.tasks.client.submissions, 1)

    def test_unwritable_initial_journal_does_not_create_a_phantom_paid_task(self):
        with patch.object(module, 'write_object', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.start()
        self.assertEqual(self.tasks.records, {})
        self.assertEqual(self.tasks.client.submissions, 0)

    def test_duplicate_key_response_does_not_authorize_another_paid_submission(self):
        with patch.object(self.tasks.client, 'request', side_effect=module.CloudHTTPError(422)):
            identity = self.start()
        self.assertEqual(self.tasks.records[identity]['status'], 'uncertain')
        with self.assertRaises(ValueError):
            self.tasks.start(self.prompt, self.outputs, {}, self.root / 'materials')

    def test_failed_transfer_still_counts_toward_the_download_confirmation_limit(self):
        class Reply(io.BytesIO):
            headers = {'Content-Length': '4'}
        client = module.CloudClient('test-secret')
        client.opener = types.SimpleNamespace(open=lambda *args, **kwargs: Reply(b'abc'))
        with self.assertRaises(ValueError):
            client.download({'url': '/api/v2/assets/a/content', 'size_bytes': 4}, self.root / 'partial.png', 1024, on_bytes=self.tasks._received_bytes)
        self.assertEqual(self.tasks.downloaded, 3)

    def test_large_results_wait_for_explicit_download_confirmation(self):
        self.tasks.client = Cloud(size=module.DOWNLOAD_LIMIT + 1)
        identity = self.start()
        self.assertEqual(self.tasks.records[identity]['status'], 'download_confirmation')
        self.assertEqual(self.tasks.client.downloads, 0)
        self.tasks.confirm_download(identity)
        self.tasks.pool.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.tasks.client.submissions, 1)
        self.assertEqual(self.tasks.client.downloads, 1)

    def test_unsupported_usage_is_rejected_before_cloud_submission(self):
        self.outputs[0]['usage'] = 'overwrite-material'
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(self.tasks.client.submissions, 0)

    def test_fetches_documented_catalog_and_retains_required_savers(self):
        requests = []
        def respond(request, **kwargs):
            requests.append(request)
            data = json.dumps({'SaveImage': {'name': 'SaveImage'}, 'OtherNode': {'name': 'OtherNode'}}).encode()
            return addinfourl(io.BytesIO(gzip.compress(data)), {'Content-Encoding': 'gzip'}, request.full_url, 200)
        client = module.CloudClient('test-secret')
        client.opener = types.SimpleNamespace(open=respond)
        self.assertEqual(client.definitions(), {'SaveImage': {'name': 'SaveImage'}})
        self.assertEqual(requests[0].full_url, 'https://cloud.comfy.org/api/object_info')
        self.assertEqual(requests[0].get_header('Accept-encoding'), 'gzip')

    def test_compressed_generation_refusal_preserves_the_official_reason(self):
        client = module.CloudClient('test-secret')
        body = gzip.compress(json.dumps({'error': {'type': 'FREE_TIER_EXHAUSTED'}}).encode())
        error = HTTPError('https://cloud.comfy.org/api/prompt', 429, '', {'Content-Encoding': 'gzip'}, io.BytesIO(body))
        with patch.object(client.opener, 'open', side_effect=error), self.assertRaisesRegex(module.CloudHTTPError, '免费运行次数已用完'):
            client.submit(self.prompt, 'request-1')

    def test_interrupted_download_does_not_publish_a_partial_file(self):
        class Reply(io.BytesIO):
            headers = {'Content-Length': '4'}
        client = module.CloudClient('test-secret')
        client.opener = types.SimpleNamespace(open=lambda *args, **kwargs: Reply(b'abc'))
        target = self.root / 'result.png'
        with self.assertRaises(ValueError):
            client.download({'url': '/api/v2/assets/a/content', 'size_bytes': 4}, target, 1024)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.glob('.nexus-*.part')), [])

    def test_unknown_job_blocks_generation_until_user_checks_it(self):
        self.tasks.client = Cloud(fail=True)
        identity = self.start()
        with self.assertRaises(ValueError):
            self.tasks.start(self.prompt, self.outputs, {}, self.root / 'materials')
        self.tasks.confirm_absent(identity)
        self.assertEqual(self.tasks.records[identity]['status'], 'failed')

    def test_download_redirect_does_not_leak_credentials(self):
        request = Request('https://cloud.comfy.org/api/v2/assets/a/content', headers={'Authorization': 'Bearer test-secret', 'X-API-Key': 'test-secret'})
        redirected = module.CloudRedirects().redirect_request(request, None, 302, '', {}, 'https://storage.example/file')
        self.assertIsNone(redirected.get_header('Authorization'))
        self.assertIsNone(redirected.get_header('X-api-key'))
        with self.assertRaises(ValueError):
            module.CloudRedirects().redirect_request(request, None, 302, '', {}, 'http://storage.example/file')

    def test_prompt_redirect_does_not_forward_node_credentials(self):
        request = Request('https://cloud.comfy.org/api/prompt', data=b'{"extra_data":{"auth_token_comfy_org":"account-token"}}', headers={'Authorization': 'Bearer account-token', 'Content-Type': 'application/json'})
        redirects = module.CloudRedirects()
        redirected = redirects.redirect_request(request, None, 302, '', {}, 'https://storage.example/other')
        self.assertEqual(redirected.get_method(), 'GET')
        self.assertIsNone(redirected.data)
        self.assertIsNone(redirected.get_header('Authorization'))
        with self.assertRaises(HTTPError):
            redirects.redirect_request(request, None, 307, '', {}, 'https://storage.example/other')

    def test_late_cancel_failure_does_not_overwrite_completed_task(self):
        from time import sleep
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        class SlowCancel(Cloud):
            def cancel(self, identity):
                entered.set()
                release.wait(2)
                raise OSError('network down')
        self.tasks.client = SlowCancel()
        self.tasks.records['task-1'] = {
            'id': 'task-1', 'account': self.tasks.account, 'status': 'generating',
            'job': 'job-1', 'created': 1, 'bytes': 0, 'directory': str(self.root),
            'outputs': [], 'files': [], 'imported': [], 'message': '', 'preview': True,
        }
        self.tasks.active.add('task-1')
        self.tasks.cancel('task-1')
        self.assertTrue(entered.wait(2))
        self.tasks._update('task-1', status='complete', message='运行完成，结果已保存。')
        self.tasks.active.discard('task-1')
        release.set()
        sleep(0.05)
        self.assertEqual(self.tasks.records['task-1']['status'], 'complete')
        self.assertEqual(self.tasks.records['task-1']['message'], '运行完成，结果已保存。')

    def test_non_string_error_type_does_not_raise_type_error(self):
        client = module.CloudClient('test-secret')
        for payload in ({'error': {'type': ['list']}}, {'error': 42}):
            with self.subTest(payload=payload):
                error = HTTPError('https://cloud.comfy.org/api/prompt', 500, '', {}, io.BytesIO(json.dumps(payload).encode()))
                with patch.object(client.opener, 'open', side_effect=error), self.assertRaises(module.CloudHTTPError):
                    client.submit(self.prompt, 'request-non-string')


if __name__ == '__main__':
    unittest.main()
