# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import sys
import tempfile
import json
import struct
from urllib.parse import parse_qs, urlsplit
import types
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from threading import RLock

import bpy

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('nexus_blender_output_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
outputs = importlib.import_module(package.__name__ + '.blender_output')
tasks_module = importlib.import_module(package.__name__ + '.output_tasks')
addon = importlib.import_module(package.__name__ + '.__init__')
web = importlib.import_module(package.__name__ + '.nexus_web')
ASSETS = ROOT / 'ComfyUI_frontend/browser_tests/assets'


class BlenderOutputTests(unittest.TestCase):
    def test_runtime_closes_every_service_even_when_placement_cancel_fails(self):
        services = {name: Mock() for name in (
            '_placement', '_outputs', '_templates', '_operations', '_resources', '_nodes', '_auth'
        )}
        plugin = Mock(disposed=False)
        services['_placement'].close.side_effect = RuntimeError('cancel failed')
        with patch.multiple(addon, **services, _plugin=plugin, _storage=Mock(), _page_ready=True):
            addon._watch_outputs()
            self.assertTrue(bpy.app.timers.is_registered(addon._output_tick))
            with self.assertRaisesRegex(RuntimeError, 'cancel failed'):
                addon._close_runtime()
            self.assertFalse(bpy.app.timers.is_registered(addon._output_tick))
            self.assertFalse(addon._page_ready)
            self.assertIsNone(addon._plugin)
            self.assertIsNone(addon._storage)
            for name, service in services.items():
                self.assertIsNone(getattr(addon, name))
                service.close.assert_called_once_with()
            plugin.dispose.assert_called_once_with()

    def test_warm_cloud_and_template_reads_reuse_the_window_resource(self):
        ledger = {}
        resources = Mock()
        def lookup(key, **_kwargs):
            if key not in ledger:
                raise web.WebOperationError(web.WebErrorInfo(web.WebErrorKind.NOT_FOUND, 'missing'))
            return ledger[key]
        def publish(key, **_kwargs):
            ledger[key] = {'resourceId': key}
            return ledger[key]
        resources.ref.side_effect = lookup
        resources.bytes.side_effect = publish
        resources.file.side_effect = publish
        context = types.SimpleNamespace(window_key='test')
        reader = Mock()
        state = {'status': 200, 'mime': 'application/json', 'data': b'{}', 'cache_id': 'first'}
        reader.request.side_effect = lambda *_args, **_kwargs: dict(state)
        path = Path(self.temporary.name) / 'workflow.json'
        path.write_text('{}')
        templates = Mock()
        templates.acquire.return_value = path
        plugin = types.SimpleNamespace(bridge=lambda: types.SimpleNamespace(resource=resources))
        with patch.object(addon, '_plugin', plugin), patch.object(addon, '_resources', reader), patch.object(addon, '_templates', templates), patch.object(addon, '_cloud_context', return_value=('account', 'token', False, 'revision')):
            cloud = addon._cloud_resource_request({'route': '/api/features'}, context)
            self.assertEqual(addon._cloud_resource_request({'route': '/api/features'}, context), cloud)
            self.assertEqual(resources.bytes.call_count, 1)
            state['cache_id'] = 'refreshed'
            self.assertNotEqual(addon._cloud_resource_request({'route': '/api/features'}, context)['ref'], cloud['ref'])
            self.assertEqual(resources.bytes.call_count, 2)
            first = addon._template_request({'lease': 'first', 'name': path.name}, context)
            self.assertEqual(addon._template_request({'lease': 'second', 'name': path.name}, context), first)
            self.assertEqual(resources.file.call_count, 1)
            path.write_text('{"changed":true}')
            self.assertNotEqual(addon._template_request({'lease': 'third', 'name': path.name}, context)['ref'], first['ref'])
            self.assertEqual(resources.file.call_count, 2)

    def test_cloud_identity_changes_invalidate_the_complete_resource_cache(self):
        resources = Mock()
        identities = [('account-1', 'token', False), ('account-1', 'token', False), ('account-2', 'token', False)]
        with patch.object(addon, '_resource_identity', side_effect=identities), patch.object(addon, 'granted_scopes', return_value={'comfy-cloud:files:read'}), patch.object(addon, '_cloud_signature', None), patch.object(addon, '_cloud_revision', 0), patch.object(addon, '_resources', resources):
            first = addon._cloud_context()
            self.assertEqual(addon._cloud_context(), first)
            resources.invalidate.assert_called_once_with()
            second = addon._cloud_context()
            self.assertNotEqual(second[0], first[0])
            self.assertEqual(resources.invalidate.call_args_list, [unittest.mock.call(), unittest.mock.call()])

    def test_disconnecting_a_key_works_offline_and_does_not_reuse_the_browser_account(self):
        self.tasks.auth_mode = 'api'
        self.tasks.account = 'api:test'
        self.tasks.connection = 'connected'
        self.tasks.client = types.SimpleNamespace(key='private-key')
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_cloud_revision', 0), patch.object(addon, 'bpy', types.SimpleNamespace(app=types.SimpleNamespace(online_access=False))):
            self.assertEqual(addon._output_connect({'disconnect': True}, None), {'started': True})
            self.assertEqual(addon._cloud_revision, 1)
        self.assertIsNone(self.tasks.client)
        self.assertEqual(self.tasks.auth_mode, 'api')

    def test_invalid_connection_does_not_invalidate_the_current_cloud_session(self):
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_cloud_revision', 9), patch.object(addon, 'bpy', types.SimpleNamespace(app=types.SimpleNamespace(online_access=True))):
            result = addon._output_connect({'key': 'invalid key'}, None)
            self.assertIn('error', result)
            self.assertEqual(addon._cloud_revision, 9)

    def test_agent_authorization_requires_the_complete_account_grant(self):
        native_grant = {'comfy-cloud:workflows:write', 'comfy-cloud:settings:read', 'comfy-cloud:settings:write'}
        for scopes, api_key, expected in [(set(), False, False), (native_grant, False, True), (native_grant - {'comfy-cloud:settings:write'}, False, False), (native_grant, True, False)]:
            with self.subTest(api_key=api_key, scopes=scopes), patch.object(addon, '_cloud_context', return_value=('account-1', 'test-token', api_key, 'session-1')), patch.object(addon, 'granted_scopes', return_value=scopes):
                self.assertEqual(addon._cloud_session({}, None)['agentAuthorized'], expected)

    def test_agent_write_uses_native_workflow_and_settings_grants(self):
        body = Path(self.temporary.name) / 'message.json'
        body.write_text(json.dumps({'content': 'connection test'}))
        resources = Mock()
        resources.take.return_value = types.SimpleNamespace(path=body)
        operations = Mock()
        operations.start.return_value = {'status': 202}
        context = types.SimpleNamespace(window_key='test', resource=resources)
        grant = {'comfy-cloud:workflows:write', 'comfy-cloud:settings:read', 'comfy-cloud:settings:write'}
        payload = {'session': 'revision', 'route': '/api/agent/threads/new/messages', 'method': 'POST', 'kind': 'json', 'requestId': 'request-id'}
        with patch.object(addon, '_cloud_context', return_value=('account', 'token', False, 'revision')), patch.object(addon, '_operations', operations), patch.object(addon, '_plugin', object()):
            for scopes, status in [(grant, 202), (grant - {'comfy-cloud:workflows:write'}, 403)]:
                with self.subTest(scopes=scopes), patch.object(addon, 'granted_scopes', return_value=scopes):
                    self.assertEqual(addon._cloud_operation(payload, context)['status'], status)
        operations.start.assert_called_once()
        operations.start.reset_mock()
        payload['route'] = '/api/workflows'
        with patch.object(addon, '_cloud_context', return_value=('account', 'token', False, 'revision')), patch.object(addon, '_operations', operations), patch.object(addon, '_plugin', object()):
            for scopes, status in [(grant, 202), (grant - {'comfy-cloud:workflows:write'}, 403)]:
                with self.subTest(scopes=scopes), patch.object(addon, 'granted_scopes', return_value=scopes):
                    self.assertEqual(addon._cloud_operation(payload, context)['status'], status)
        operations.start.assert_called_once()

    def test_completed_write_invalidates_only_the_recorded_resource_operation(self):
        for route, changed in [('/api/agent/run-mode', False), ('/api/global-settings', False), ('/api/workflows', False), ('/api/upload/image', True)]:
            with self.subTest(route=route):
                operations, resources = Mock(), Mock()
                operations.snapshot.return_value = {'status': 200, 'route': route}
                context = types.SimpleNamespace(window_key='test')
                with patch.object(addon, '_cloud_context', return_value=('account', 'token', False, 'revision')), patch.object(addon, '_operations', operations), patch.object(addon, '_resources', resources), patch.object(addon, '_plugin', object()):
                    result = addon._cloud_operation({'command': 'status', 'session': 'revision', 'requestId': 'operation'}, context)
                self.assertEqual(result['status'], 200)
                self.assertNotIn('route', result)
                self.assertEqual(resources.invalidate.called, changed)
                if changed:
                    resources.invalidate.assert_called_once_with(route)

    def test_restored_model_resources_use_saved_files_before_the_cloud_reader(self):
        record = self.record([{'node': 'saved', 'media': 'image', 'usage': 'reference'}])
        self.tasks._update('sample', account='account-1', files=[{**record['files'][0], 'mime': 'model/gltf-binary'}], node_outputs={'saved': {'3d': [{'id': '0', 'filename': 'hash.glb', 'subfolder': '3d', 'type': 'output'}]}})
        resources = Mock()
        resources.file.return_value = {'resourceId': 'local-model'}
        resources.ref.side_effect = [
            web.WebOperationError(web.WebErrorInfo(web.WebErrorKind.NOT_FOUND, 'missing')),
            resources.file.return_value,
        ]
        reader = Mock()
        reader.request.return_value = {'pending': True}
        context = types.SimpleNamespace(window_key='test')
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_resources', reader), patch.object(addon, '_plugin', types.SimpleNamespace(bridge=lambda: types.SimpleNamespace(resource=resources))), patch.object(addon, '_cloud_context', return_value=('account-1', 'test-token', False, 'session-1')):
            route = '/api/view?filename=hash.glb&type=output&subfolder=3d'
            reply = addon._cloud_resource_request({'route': route}, context)
            self.assertEqual(reply['status'], 200)
            self.assertEqual(reply['ref'], {'resourceId': 'local-model'})
            self.assertEqual(addon._cloud_resource_request({'route': route}, context), reply)
            reader.request.assert_not_called()
            self.assertIsNone(self.tasks.saved_resource('other-account', '/api/assets/0/content'))
            self.assertIsNone(self.tasks.saved_resource('account-1', '/api/view?filename=hash.glb&type=input'))
            self.assertIsNotNone(self.tasks.saved_resource('account-1', '/api/assets/0/content'))
            self.image_path.unlink()
            reply = addon._cloud_resource_request({'route': route}, context)
            self.assertTrue(reply['pending'])
            reader.request.assert_called_once()
        resources.file.assert_called_once()
        resources.bytes.assert_not_called()

    def test_execution_socket_rejects_stale_accounts_and_only_targets_the_official_endpoint(self):
        with patch.object(addon, '_cloud_context', return_value=('account-1', 'test-token', False, 'session-1')), patch.object(addon, 'bpy', types.SimpleNamespace(app=types.SimpleNamespace(online_access=True))):
            stale = addon._execution_socket({'account': 'old-account', 'clientId': 'client-1'}, None)
            self.assertIn('error', stale)
            self.assertNotIn('url', stale)
            self.assertIn('error', addon._execution_socket({'account': 'account-1', 'clientId': '../other'}, None))
            result = addon._execution_socket({'account': 'account-1', 'clientId': 'client-1'}, None)
        url = urlsplit(result['url'])
        self.assertEqual((url.scheme, url.netloc, url.path), ('wss', 'cloud.comfy.org', '/ws'))
        self.assertEqual(parse_qs(url.query), {'clientId': ['client-1'], 'token': ['test-token']})

    def test_status_never_republishes_previews_and_existing_import_does_not_duplicate_scene_objects(self):
        self.tasks.account = 'account-1'
        record = self.record([{'node': 'saved', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        record['files'][0]['mime'] = 'image/png'
        self.tasks._update('sample', account='account-1', created=1, workflow='workflows/test.json', sources={'saved': {'node': 'decode', 'slot': 0, 'media': 'image'}}, job='job-1', directory=self.temporary.name)
        response = Mock()
        response.bytes.return_value = {'resourceId': 'status'}
        response.ref.side_effect = web.WebOperationError(web.WebErrorInfo(web.WebErrorKind.NOT_FOUND, 'missing'))
        request = Path(self.temporary.name) / 'request.json'
        request.write_text(json.dumps({'command': 'status'}))
        context = types.SimpleNamespace(window_key='test', resource=types.SimpleNamespace(take=lambda _: types.SimpleNamespace(path=request)))
        plugin = types.SimpleNamespace(bridge=lambda: types.SimpleNamespace(resource=response))
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_auth', None), patch.object(addon, '_plugin', plugin), patch.object(addon, '_session', self.session), patch.object(addon, '_storage', addon.UserStorage(Path(self.temporary.name))):
            self.assertIn('ref', addon._output_request({'resourceId': 'request'}, context))
            addon._output_request({'resourceId': 'request'}, context)
            response.image.assert_not_called()
            response.file.assert_not_called()
            preview = addon._output_preview({'id': 'sample', 'asset': '0', 'node': 'saved'}, context)
            self.assertIn('ref', preview)
            response.image.assert_called_once()
            response.file.assert_not_called()
            spec = {'node': 'added-later', 'media': 'image', 'usage': 'reference'}
            request.write_text(json.dumps({'command': 'import_existing', 'account': 'account-1', 'workflow': 'workflows/test.json', 'source': {'node': 'decode', 'slot': 0, 'media': 'image'}, 'output': spec}))
            bpy.utils.register_class(addon.NEXUS_COMFY_OT_import_output)
            try:
                addon._output_request({'resourceId': 'request'}, context)
                result = json.loads(response.bytes.call_args.kwargs['data'])
                self.assertNotIn('error', result)
                self.assertEqual(len(self.scene.objects), 1)
                addon._output_request({'resourceId': 'request'}, context)
                self.assertEqual(len(self.scene.objects), 1)
                self.assertEqual(len(self.tasks.records), 2)
                self.assertEqual(self.tasks.records['sample']['imported'], [])
            finally:
                bpy.utils.unregister_class(addon.NEXUS_COMFY_OT_import_output)

    def test_signed_out_account_never_falls_back_to_an_empty_api_key_for_resources(self):
        auth = types.SimpleNamespace(lock=RLock(), snapshot=lambda: {'pending': False, 'state': {'status': 'signed_out'}})
        resource_service = types.SimpleNamespace(request=Mock(return_value={'pending': True}))
        self.tasks.auth_mode = 'account'
        self.tasks.connection = 'connected'
        self.tasks.account = 'old-account'
        self.tasks.client = types.SimpleNamespace(key='')
        with patch.object(addon, '_auth', auth), patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_resources', resource_service), patch.object(addon, '_plugin', object()):
            result = addon._cloud_resource_request({'route': '/api/features'}, None)
        self.assertIn('请先登录', result['error'])
        resource_service.request.assert_not_called()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.tasks = tasks_module.OutputTasks(Path(self.temporary.name))
        self.original = bpy.context.window.scene
        self.scene = bpy.data.scenes.new('Nexus Output Test')
        bpy.context.window.scene = self.scene
        self.session = 'test-session'
        self.image_path = Path(self.temporary.name) / 'image.png'
        image = bpy.data.images.new('Output sample', width=2, height=2)
        image.filepath_raw = str(self.image_path)
        image.file_format = 'PNG'
        image.save()
        bpy.data.images.remove(image)

    def tearDown(self):
        self.tasks.close()
        bpy.context.window.scene = self.original
        for obj in list(self.scene.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.scenes.remove(self.scene)
        self.temporary.cleanup()

    def record(self, specs):
        target = outputs.capture_target(specs, self.session)
        record = {'id': 'sample', 'status': 'ready', 'target': target, 'outputs': specs, 'files': [], 'imported': [], 'message': ''}
        names = {'image': 'test_upload_image.png', 'model': 'animated_triangle.glb', 'audio': 'silence.wav', 'video': 'plain_video.mp4'}
        for index, spec in enumerate(specs):
            path = self.image_path if spec['media'] == 'image' else ASSETS / names[spec['media']]
            record['files'].append({'node': spec['node'], 'asset': str(index), 'path': str(path), 'name': names[spec['media']], 'size': path.stat().st_size, 'sha256': tasks_module.file_digest(path)})
        self.tasks._save(record)
        return record

    def test_real_image_model_video_audio_and_duplicate_import(self):
        specs = [
            {'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1},
            {'node': 'model', 'media': 'model', 'usage': 'collection', 'frame': 1, 'channel': 1},
            {'node': 'video', 'media': 'video', 'usage': 'sequence', 'frame': 1, 'channel': 2},
            {'node': 'audio', 'media': 'audio', 'usage': 'sequence', 'frame': 1, 'channel': 3},
        ]
        self.record(specs)
        outputs.import_task(self.tasks, 'sample', self.session)
        record = self.tasks.records['sample']
        self.assertEqual(record['status'], 'complete')
        self.assertEqual(len(record['imported']), 4)
        board = next(o for o in self.scene.objects if o.type == 'MESH' and o.active_material
                     and o.active_material.node_tree.nodes.active.type == 'TEX_IMAGE')
        self.assertTrue(board.hide_render)
        self.assertFalse(any(o.type == 'EMPTY' for o in self.scene.objects))
        self.assertTrue(any(o.type == 'MESH' and o.animation_data for o in self.scene.objects))
        self.assertEqual({s.type for s in self.scene.sequence_editor.strips}, {'MOVIE', 'SOUND'})
        object_count = len(self.scene.objects)
        strip_count = len(self.scene.sequence_editor.strips)
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(len(self.scene.objects), object_count)
        self.assertEqual(len(self.scene.sequence_editor.strips), strip_count)

    def test_automatic_import_is_a_real_undoable_blender_operation(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        self.tasks.automatic.add('sample')
        addon._outputs, addon._session = self.tasks, self.session
        bpy.utils.register_class(addon.NEXUS_COMFY_OT_import_output)
        scene_name, original_name = self.scene.name, self.original.name
        try:
            bpy.ops.ed.undo_push(message='Before output import')
            addon._output_tick()
            self.assertEqual(self.tasks.records['sample']['status'], 'complete')
            self.assertEqual(len(self.scene.objects), 1)
            self.assertTrue(bpy.ops.ed.undo.poll())
            bpy.ops.ed.undo()
            self.assertEqual(len(bpy.data.scenes[scene_name].objects), 0)
            bpy.ops.ed.redo()
            self.assertEqual(len(bpy.data.scenes[scene_name].objects), 1)
            bpy.ops.ed.undo()
            bpy.ops.nexus_comfy.import_output('EXEC_DEFAULT', True, identity='sample')
            self.assertEqual(len(bpy.data.scenes[scene_name].objects), 1)
        finally:
            self.scene = bpy.data.scenes[scene_name]
            self.original = bpy.data.scenes[original_name]
            bpy.utils.unregister_class(addon.NEXUS_COMFY_OT_import_output)
            addon._outputs = None

    def test_journal_failure_after_scene_changes_keeps_the_import_undoable(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        self.tasks.automatic.add('sample')
        addon._outputs, addon._session = self.tasks, self.session
        bpy.utils.register_class(addon.NEXUS_COMFY_OT_import_output)
        write = tasks_module.write_object
        def full_disk(path, record):
            if record['imported']:
                raise OSError('disk full')
            write(path, record)
        try:
            bpy.ops.ed.undo_push(message='Before output import')
            with patch.object(tasks_module, 'write_object', full_disk):
                addon._output_tick()
            self.assertEqual(len(self.scene.objects), 1)
            self.assertEqual(len(self.tasks.records['sample']['imported']), 1)
            self.assertTrue(bpy.ops.ed.undo.poll())
        finally:
            bpy.utils.unregister_class(addon.NEXUS_COMFY_OT_import_output)
            addon._outputs = None

    def test_image_plane_has_uvs_and_material(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'plane', 'frame': 1, 'channel': 1}])
        outputs.import_task(self.tasks, 'sample', self.session)
        obj = next(o for o in self.scene.objects if o.type == 'MESH')
        self.assertEqual(len(obj.data.uv_layers), 1)
        self.assertEqual(len(obj.data.materials), 1)
        self.assertFalse(obj.hide_render)

    def test_material_appends_without_replacing_original(self):
        mesh = bpy.data.meshes.new('Target mesh')
        obj = bpy.data.objects.new('Target', mesh)
        self.scene.collection.objects.link(obj)
        original = bpy.data.materials.new('Original')
        mesh.materials.append(original)
        self.record([{'node': 'image', 'media': 'image', 'usage': 'material', 'object': obj.name, 'frame': 1, 'channel': 1}])
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(mesh.materials[0], original)
        self.assertEqual(len(mesh.materials), 2)

    def test_editing_target_mesh_is_rejected_before_paying_for_a_material_job(self):
        mesh = bpy.data.meshes.new('Editing mesh')
        obj = bpy.data.objects.new('Editing target', mesh)
        self.scene.collection.objects.link(obj)
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            with self.assertRaises(ValueError):
                outputs.capture_target([{'node': 'image', 'media': 'image', 'usage': 'material', 'object': obj.name}], self.session)
            self.assertEqual(len(mesh.materials), 0)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')

    def test_video_material_uses_a_movie_texture(self):
        mesh = bpy.data.meshes.new('Video target mesh')
        obj = bpy.data.objects.new('Video target', mesh)
        self.scene.collection.objects.link(obj)
        self.record([{'node': 'video', 'media': 'video', 'usage': 'material', 'object': obj.name, 'frame': 1, 'channel': 1}])
        outputs.import_task(self.tasks, 'sample', self.session)
        material = obj.data.materials[-1]
        texture = next(n for n in material.node_tree.nodes if n.type == 'TEX_IMAGE')
        self.assertEqual(texture.image.source, 'MOVIE')
        self.assertTrue(texture.image_user.use_auto_refresh)

    def test_gltf_with_external_buffer_imports(self):
        bpy.ops.import_scene.gltf(filepath=str(ASSETS / 'animated_triangle.glb'))
        target = Path(self.temporary.name) / 'mesh.gltf'
        bpy.ops.export_scene.gltf(filepath=str(target), export_format='GLTF_SEPARATE')
        for obj in list(self.scene.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        record = self.record([{'node': 'model', 'media': 'model', 'usage': 'collection', 'frame': 1, 'channel': 1}])
        self.tasks._update('sample', files=[{**record['files'][0], 'path': str(target), 'size': target.stat().st_size, 'sha256': tasks_module.file_digest(target)}])
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(self.tasks.records['sample']['status'], 'complete')
        self.assertTrue(any(obj.type == 'MESH' for obj in self.scene.objects))

    def test_changed_project_session_does_not_import(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        with self.assertRaises(ValueError):
            outputs.import_task(self.tasks, 'sample', 'another-session')
        self.assertEqual(len(self.scene.objects), 0)
        self.assertEqual(self.tasks.records['sample']['imported'], [])

    def test_audio_batch_keeps_return_order_and_advances_frames(self):
        record = self.record([{'node': 'audio', 'media': 'audio', 'usage': 'sequence', 'frame': 1, 'channel': 2}])
        self.tasks._update('sample', files=[record['files'][0], {**record['files'][0], 'asset': 'second'}])
        outputs.import_task(self.tasks, 'sample', self.session)
        strips = sorted(self.scene.sequence_editor.strips, key=lambda s: s.frame_start)
        self.assertEqual(len(strips), 2)
        self.assertEqual(strips[1].frame_start, strips[0].frame_final_end)

    def test_hidden_collection_from_previous_media_does_not_block_audio(self):
        self.record([{'node': 'audio', 'media': 'audio', 'usage': 'sequence', 'collection': 'Deleted previous image collection', 'frame': 1, 'channel': 2}])
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(self.tasks.records['sample']['target']['collections'], {})
        self.assertEqual(len(self.scene.sequence_editor.strips), 1)

    def test_deleted_target_does_not_mutate_another_object(self):
        mesh = bpy.data.meshes.new('Deleted mesh')
        obj = bpy.data.objects.new('Deleted target', mesh)
        self.scene.collection.objects.link(obj)
        self.record([{'node': 'image', 'media': 'image', 'usage': 'material', 'object': obj.name, 'frame': 1, 'channel': 1}])
        bpy.data.objects.remove(obj, do_unlink=True)
        with self.assertRaises(ValueError):
            outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(self.tasks.records['sample']['imported'], [])

    def test_linked_read_only_collection_is_rejected_before_generation(self):
        collection = bpy.data.collections.new('Library collection')
        library = Path(self.temporary.name) / 'library.blend'
        bpy.data.libraries.write(str(library), {collection})
        bpy.data.collections.remove(collection)
        with bpy.data.libraries.load(str(library), link=True) as (source, target):
            target.collections = source.collections
        linked = target.collections[0]
        self.scene.collection.children.link(linked)
        with self.assertRaises(ValueError):
            outputs.capture_target([{'node': 'image', 'media': 'image', 'usage': 'reference', 'collection': linked.name}], self.session)

    def test_explicit_retarget_after_restart_imports_into_current_scene(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        outputs.import_task(self.tasks, 'sample', 'new-session', retarget=True)
        self.assertEqual(self.tasks.records['sample']['status'], 'complete')
        self.assertEqual(len(self.scene.objects), 1)

    def test_corrupt_image_is_not_reported_as_imported(self):
        record = self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        corrupt = Path(self.temporary.name) / 'corrupt.png'
        corrupt.write_bytes(b'not an image')
        self.tasks._update('sample', files=[{**record['files'][0], 'path': str(corrupt), 'size': corrupt.stat().st_size, 'sha256': tasks_module.file_digest(corrupt)}])
        with self.assertRaises((ValueError, RuntimeError)):
            outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(self.tasks.records['sample']['status'], 'import_error')
        self.assertEqual(len(self.scene.objects), 0)

    def test_failed_plane_import_rolls_back_so_retry_does_not_duplicate(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'plane', 'frame': 1, 'channel': 1}])
        before = (len(bpy.data.meshes), len(bpy.data.materials), len(bpy.data.images))
        create_material = outputs._image_material
        def fail_after_material(*args, **kwargs):
            create_material(*args, **kwargs)
            raise RuntimeError('interrupted import')
        with patch.object(outputs, '_image_material', fail_after_material):
            with self.assertRaises(RuntimeError):
                outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(len(self.scene.objects), 0)
        self.assertEqual((len(bpy.data.meshes), len(bpy.data.materials), len(bpy.data.images)), before)
        self.assertEqual(len(self.scene.collection.children), 0)
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(len(self.scene.objects), 1)

    def test_modified_saved_file_does_not_enter_the_scene(self):
        self.record([{'node': 'image', 'media': 'image', 'usage': 'reference', 'frame': 1, 'channel': 1}])
        content = self.image_path.read_bytes()
        self.image_path.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
        with self.assertRaises(ValueError):
            outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(len(self.scene.objects), 0)

    def test_conflicting_sequence_targets_are_rejected_before_generation(self):
        specs = [
            {'node': 'audio', 'media': 'audio', 'usage': 'sequence', 'frame': 17, 'channel': 2},
            {'node': 'video', 'media': 'video', 'usage': 'sequence', 'frame': 17, 'channel': 2},
        ]
        with self.assertRaises(ValueError):
            outputs.capture_target(specs, self.session)
        self.assertIsNone(self.scene.sequence_editor)

    def test_failed_material_import_restores_shared_mesh_and_materials(self):
        mesh = bpy.data.meshes.new('Shared mesh')
        obj = bpy.data.objects.new('Target', mesh)
        other = bpy.data.objects.new('Other', mesh)
        self.scene.collection.objects.link(obj)
        self.scene.collection.objects.link(other)
        original = bpy.data.materials.new('Original')
        mesh.materials.append(original)
        self.record([{'node': 'image', 'media': 'image', 'usage': 'material', 'object': obj.name, 'frame': 1, 'channel': 1}])
        create_material = outputs._image_material
        def fail_after_material(*args, **kwargs):
            create_material(*args, **kwargs)
            raise RuntimeError('interrupted material')
        with patch.object(outputs, '_image_material', fail_after_material):
            with self.assertRaises(RuntimeError):
                outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(obj.data, mesh)
        self.assertEqual(other.data, mesh)
        self.assertEqual(list(mesh.materials), [original])
        outputs.import_task(self.tasks, 'sample', self.session)
        self.assertNotEqual(obj.data, other.data)
        self.assertEqual(len(other.data.materials), 1)

    def test_glb_cannot_load_external_data_outside_its_material_folder(self):
        folder = Path(self.temporary.name) / 'model'
        folder.mkdir()
        (folder.parent / 'outside.bin').write_bytes(b'data')
        payload = json.dumps({'asset': {'version': '2.0'}, 'buffers': [{'uri': '../outside.bin', 'byteLength': 4}]}).encode()
        payload += b' ' * (-len(payload) % 4)
        path = folder / 'model.glb'
        path.write_bytes(struct.pack('<4sIIII', b'glTF', 2, len(payload) + 20, len(payload), 0x4E4F534A) + payload)
        record = self.record([{'node': 'model', 'media': 'model', 'usage': 'collection', 'frame': 1, 'channel': 1}])
        self.tasks._update('sample', files=[{**record['files'][0], 'path': str(path), 'size': path.stat().st_size, 'sha256': tasks_module.file_digest(path)}])
        with self.assertRaises(ValueError):
            outputs.import_task(self.tasks, 'sample', self.session)
        self.assertEqual(self.tasks.records['sample']['imported'], [])
        self.assertEqual(len(self.scene.objects), 0)

    def test_glb_rejects_unc_and_absolute_uris_before_resolving(self):
        folder = Path(self.temporary.name) / 'unc_model'
        folder.mkdir()
        for bad_uri in (r'\\attacker\share\evil.bin', '//attacker/share/evil.bin', '/etc/passwd', 'file:///tmp/evil.bin', r'sub\evil.bin'):
            with self.subTest(uri=bad_uri):
                payload = json.dumps({'asset': {'version': '2.0'}, 'buffers': [{'uri': bad_uri, 'byteLength': 4}]}).encode()
                payload += b' ' * (-len(payload) % 4)
                path = folder / 'model.glb'
                path.write_bytes(struct.pack('<4sIIII', b'glTF', 2, len(payload) + 20, len(payload), 0x4E4F534A) + payload)
                with patch.object(Path, 'resolve', side_effect=AssertionError('resolve must not run on UNC/absolute URI')):
                    with self.assertRaises(ValueError):
                        outputs._check_gltf(path)

    def test_output_connect_and_request_sync_online_before_dispatch(self):
        self.tasks.online = False
        auth = types.SimpleNamespace(
            lock=RLock(),
            snapshot=lambda: {'state': {'status': 'signed_in', 'userId': 'u1', 'workspaceId': 'w1'}, 'canRun': True},
            access_token=lambda: 'token-1',
        )
        seen_online = []
        def fake_connect(*args, **kwargs):
            seen_online.append(self.tasks.online)
        online_bpy = types.SimpleNamespace(app=types.SimpleNamespace(online_access=True))
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_auth', auth), patch.object(addon, 'bpy', online_bpy), patch.object(self.tasks, 'connect', side_effect=fake_connect), patch.object(addon, '_watch_outputs'):
            reply = addon._output_connect({'account': True}, None)
        self.assertEqual(reply, {'started': True})
        self.assertEqual(seen_online, [True])
        # Signing out mid-status check must cleanly disconnect without raising ValueError.
        self.tasks.online = False
        self.tasks.auth_mode = 'account'
        self.tasks.account = '["u1","w1"]'
        self.tasks.connection = 'connected'
        calls = {'count': 0}
        def racing_snapshot():
            calls['count'] += 1
            if calls['count'] == 1:
                return {'state': {'status': 'signed_in', 'userId': 'u1', 'workspaceId': 'w1'}, 'canRun': True}
            return {'state': {'status': 'signed_out'}, 'canRun': False}
        racing_auth = types.SimpleNamespace(
            lock=RLock(),
            snapshot=racing_snapshot,
            access_token=Mock(side_effect=ValueError('请先登录账号。')),
        )
        request = Path(self.temporary.name) / 'status.json'
        request.write_text(json.dumps({'command': 'status'}))
        response = Mock()
        response.bytes.return_value = {'resourceId': 'res'}
        plugin = types.SimpleNamespace(bridge=lambda: types.SimpleNamespace(resource=response))
        context = types.SimpleNamespace(window_key='test', resource=types.SimpleNamespace(take=lambda _id: types.SimpleNamespace(path=request)))
        with patch.object(addon, '_outputs', self.tasks), patch.object(addon, '_auth', racing_auth), patch.object(addon, 'bpy', online_bpy), patch.object(addon, '_storage', Mock()), patch.object(addon, '_plugin', plugin):
            reply = addon._output_request({'resourceId': 'req'}, context)
        self.assertIn('ref', reply)
        self.assertTrue(self.tasks.online)
        payload = json.loads(response.bytes.call_args.kwargs['data'])
        self.assertNotIn('error', payload)
        self.assertEqual(self.tasks.connection, 'disconnected')

    def test_failed_sequence_import_clears_newly_created_sequence_editor(self):
        self.assertIsNone(self.scene.sequence_editor)
        spec = {'node': 'audio', 'media': 'audio', 'usage': 'sequence', 'frame': 1, 'channel': 1}
        broken = Path(self.temporary.name) / 'broken.wav'
        broken.write_bytes(b'not-a-wav')
        with patch.object(bpy.types.Sequences, 'new_sound', side_effect=RuntimeError('bad audio')) if hasattr(bpy.types, 'Sequences') else patch.object(outputs, '_import_file', side_effect=lambda *a, **k: (self.scene.sequence_editor_create(), (_ for _ in ()).throw(RuntimeError('bad audio')))):
            with self.assertRaises(RuntimeError):
                outputs.import_file(broken, spec, self.scene, self.scene.collection, 1)
        self.assertIsNone(self.scene.sequence_editor)



result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(BlenderOutputTests))
if not result.wasSuccessful():
    raise RuntimeError('Blender output acceptance failed')
