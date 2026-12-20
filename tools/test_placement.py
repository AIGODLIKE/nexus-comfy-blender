# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import base64
import importlib
import json
import math
import os
import struct
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from threading import RLock
from unittest.mock import patch

import bpy
from mathutils import Vector, Quaternion

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('nexus_placement_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
placement = importlib.import_module(package.__name__ + '.placement')
imports = importlib.import_module(package.__name__ + '.placement_import')
tasks = importlib.import_module(package.__name__ + '.output_tasks')
drag_contract = importlib.import_module(package.__name__ + '.nexus_web.contracts.drag')
ASSETS = ROOT / 'ComfyUI_frontend/browser_tests/assets'


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.scene = bpy.context.scene
        self.window = bpy.context.window
        self.area = next(a for a in self.window.screen.areas if a.type == 'VIEW_3D')
        self.region = next(r for r in self.area.regions if r.type == 'WINDOW')
        self.original_scene = self.window.workspace.sequencer_scene
        self.before = set(bpy.data.objects)

    def tearDown(self):
        self.window.workspace.sequencer_scene = self.original_scene
        self.area.type = 'VIEW_3D'
        bpy.data.batch_remove(set(bpy.data.objects) - self.before)
        if self.scene.sequence_editor:
            self.scene.sequence_editor_clear()
        self.directory.cleanup()

    def file(self, name):
        path = ASSETS / name
        return {'path': str(path), 'name': name, 'size': path.stat().st_size, 'sha256': tasks.file_digest(path)}

    def target(self, area_type='VIEW_3D', x=100, y=100):
        return placement.WebDragTarget(self.window.as_pointer(), self.area.as_pointer(), area_type, x, y)

    def test_preparation_releases_temporary_images_and_reads_media_duration(self):
        images, clips = set(bpy.data.images), set(bpy.data.movieclips)
        for name, kind in [('agent/asset-grid-repro-a.png', 'image'), ('plain_video.mp4', 'video'), ('silence.wav', 'audio')]:
            with self.subTest(kind=kind):
                info = placement.prepare_file(self.file(name), Path(self.directory.name))
                self.assertEqual(info['media'], kind)
                self.assertTrue(Path(info['preview']).is_file())
                if kind != 'image':
                    self.assertGreater(info['seconds'], 0)
                if kind == 'audio':
                    with wave.open(str(ASSETS / name)) as audio:
                        self.assertAlmostEqual(info['seconds'], audio.getnframes() / audio.getframerate())
                    self.assertEqual(info['audio_seconds'], info['seconds'])
        self.assertEqual(set(bpy.data.images), images)
        self.assertEqual(set(bpy.data.movieclips), clips)

    def test_replacement_with_preserved_mtime_invalidates_prepared_file(self):
        directory = Path(self.directory.name)
        path = directory / 'source.png'
        original = (ASSETS / 'agent/asset-grid-repro-a.png').read_bytes()
        path.write_bytes(original)
        item = dict(self.file(str(path)), node='1', asset='asset')
        controller = placement.Placement(None, None, 'test')
        self.addCleanup(controller.close)
        controller.context = ('account', 'workflow')
        snapshot = {'tasks': [{'id': 'task', 'workflow': 'workflow', 'files': [item]}]}
        controller.decorate(snapshot)
        controller.prepare()
        controller.decorate(snapshot)
        self.assertTrue(item['placement']['ready'])
        metadata = controller.cache[('task', '1', 'asset')]
        placement.prepared_file_valid(item, metadata)

        replacement = directory / 'replacement.png'
        replacement.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        stat = path.stat()
        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        replacement.replace(path)
        with self.assertRaisesRegex(ValueError, '已变化'):
            placement.prepared_file_valid(item, metadata)
        controller.decorate(snapshot)
        self.assertTrue(snapshot['placementPending'])
        self.assertFalse(item['placement']['ready'])

    def test_placement_uses_only_current_run_and_can_place_its_original_input(self):
        material_root = Path(self.directory.name) / 'materials'
        old = {'id': 'old', 'workflow': 'edit', 'files': [], 'created': 1}
        new = {**old, 'id': 'new', 'created': 2, 'directory': str(Path(self.directory.name) / 'previous-project'), 'files': [self.file('agent/asset-grid-repro-a.png')]}
        outputs = types.SimpleNamespace(records={'new': new, 'old': old}, lock=RLock(), account='account', owns=lambda task: True)
        target = self.target()
        plugin = unittest.mock.Mock(disposed=False)
        plugin.begin_drag.return_value = drag_contract.WebDragState('drag', 'dragging')
        plugin.drag_state.return_value = drag_contract.WebDragState('drag', 'dropped', target)
        controller = placement.Placement(plugin, outputs, 'test')
        self.addCleanup(controller.close)
        controller.context = ('account', 'edit')
        request = {'command': 'begin_input', 'account': 'account', 'workflow': 'edit', 'id': 'new'}
        original = ASSETS / 'agent/asset-grid-repro-a.png'
        with self.assertRaisesRegex(ValueError, '结果已变化'):
            controller.request({**request, 'command': 'begin', 'id': 'old'})
        controller.request(request, attachment=original, material_root=material_root)
        controller.cancel()
        self.assertFalse(material_root.exists())

        controller.request(request, attachment=original, material_root=material_root)
        self.assertTrue(controller.validate(target).allowed)
        new['preview_cleared'] = True
        controller.tick()
        self.assertFalse(material_root.exists())
        self.assertEqual(set(bpy.data.objects), self.before)
        with self.assertRaisesRegex(ValueError, '结果已变化'):
            controller.request(request, attachment=original, material_root=material_root)

        new['preview_cleared'] = False
        bpy.utils.register_class(placement.NEXUS_COMFY_OT_place_result)
        self.addCleanup(bpy.utils.unregister_class, placement.NEXUS_COMFY_OT_place_result)
        addon = importlib.import_module(package.__name__ + '.__init__')
        storage = types.SimpleNamespace(material_directory=lambda blend: material_root)
        context = types.SimpleNamespace(resource=types.SimpleNamespace(take=lambda ref: types.SimpleNamespace(path=original)))
        with patch.multiple(addon, _placement=controller, _storage=storage):
            for _ in range(2):
                self.assertEqual(addon._placement_request({**request, 'resourceId': 'portrait'}, context), {'ok': True})
                self.assertTrue(controller.validate(target).allowed)
                controller.tick()
        added = set(bpy.data.objects) - self.before
        self.assertEqual(len(added), 2)
        paths = {Path(obj.active_material.node_tree.nodes.active.image.filepath) for obj in added}
        self.assertEqual(len(paths), 1)
        selected = paths.pop()
        self.assertTrue(selected.is_relative_to(material_root))
        self.assertEqual(selected.read_bytes(), original.read_bytes())

    def test_input_storage_preserves_exr_bytes_and_rejects_a_changed_copy(self):
        with self.assertRaisesRegex(ValueError, '静态图片'):
            placement.prepare_input_image(ASSETS / 'plain_video.mp4', Path(self.directory.name))
        original = ASSETS / 'test_upload_image.exr'
        directory = Path(self.directory.name)
        attachment = directory / 'upload'
        attachment.write_bytes(original.read_bytes())
        item, metadata, data = placement.prepare_input_image(attachment, directory)
        self.assertEqual(Path(item['name']).suffix, '.exr')
        self.assertTrue(Path(metadata['preview']).is_file())
        placement.save_input_image(item, directory, data)
        saved = Path(item['path'])
        self.assertEqual(saved.read_bytes(), original.read_bytes())
        saved.write_bytes(b'edited by user')
        with self.assertRaisesRegex(ValueError, '已变化'):
            placement.save_input_image(item, directory, data)
        self.assertEqual(saved.read_bytes(), b'edited by user')

    def test_studio_image_replacement_uses_current_pixels_at_a_reused_path(self):
        path = Path(self.directory.name) / 'result.png'
        path.write_bytes((ASSETS / 'agent/asset-grid-repro-a.png').read_bytes())
        old = bpy.data.images.load(str(path), check_existing=False)
        self.addCleanup(bpy.data.images.remove, old)
        old.pack()
        incoming = ASSETS / 'agent/asset-grid-repro-b.png'
        path.write_bytes(incoming.read_bytes())
        expected = bpy.data.images.load(str(incoming), check_existing=False)
        self.addCleanup(bpy.data.images.remove, expected)
        self.assertNotEqual(tuple(old.pixels[:4]), tuple(expected.pixels[:4]))
        destination = {'kind': 'object', 'scene': self.scene, 'collection': self.scene.collection,
                       'studio': 'test', 'replace_uid': next(iter(self.before)).session_uid}
        with patch.object(imports, 'studio_board', return_value=None) as board:
            imports.import_placement(path, 'image', {}, self.target(), destination=destination)
        image = board.call_args.args[1]
        self.addCleanup(bpy.data.images.remove, image)
        self.assertNotEqual(image, old)
        self.assertEqual(tuple(image.pixels[:4]), tuple(expected.pixels[:4]))

    def test_context_change_cancels_and_disposal_does_not_reopen_a_dead_client(self):
        plugin = types.SimpleNamespace(disposed=False, cancel_drag=unittest.mock.Mock())
        controller = placement.Placement(plugin, None, 'test')
        controller.context = ('account', 'first')
        controller.active = {'drag': 'pending'}
        controller.request({'command': 'context', 'account': 'account', 'workflow': 'second'})
        self.assertIsNone(controller.active)
        plugin.cancel_drag.assert_called_once_with('pending')
        controller.active = {'drag': 'disposed'}
        plugin.disposed = True
        controller.close()
        self.assertIsNone(controller.active)
        self.assertFalse(Path(controller.directory.name).exists())
        plugin.cancel_drag.assert_called_once_with('pending')

    def test_only_active_workflow_results_are_prepared_for_placement(self):
        item = dict(self.file('agent/asset-grid-repro-a.png'), node='1', asset='asset')
        current = {'id': 'current', 'workflow': 'first', 'files': [dict(item)]}
        other = {'id': 'other', 'workflow': 'second', 'files': [dict(item)]}
        imported = {'id': 'imported', 'workflow': 'first', 'local_import': True, 'files': [dict(item)]}
        controller = placement.Placement(None, None, 'test')
        self.addCleanup(controller.close)

        controller.request({'command': 'context', 'account': 'account', 'workflow': 'first'})
        snapshot = {'tasks': [current, other, imported]}
        controller.decorate(snapshot)
        self.assertTrue(snapshot['placementPending'])
        self.assertFalse(current['files'][0]['placement']['ready'])
        self.assertNotIn('placement', other['files'][0])
        self.assertNotIn('placement', imported['files'][0])

        controller.request({'command': 'context', 'account': 'account', 'workflow': 'second'})
        controller.decorate(snapshot)
        with patch.object(placement, 'prepare_file', wraps=placement.prepare_file) as prepare:
            self.assertIsNone(controller.prepare())
            prepare.assert_called_once()
        controller.decorate(snapshot)
        self.assertFalse(snapshot['placementPending'])
        self.assertTrue(other['files'][0]['placement']['ready'])

    def test_placement_makes_textured_planes_and_selects_only_the_latest(self):
        path = Path(self.file('agent/asset-grid-repro-a.png')['path'])
        view = self.area.spaces.active.region_3d
        original = (view.view_rotation.copy(), view.view_perspective)
        rotation = Quaternion(Vector((1, 2, 3)).normalized(), .83)
        materials = set(bpy.data.materials)
        try:
            with patch.object(imports, 'surface_point', return_value=Vector((3, 4, 5))):
                for perspective in ('PERSP', 'ORTHO'):
                    view.view_rotation = rotation
                    view.view_perspective = perspective
                    imports.import_placement(path, 'image', {}, self.target())
        finally:
            view.view_rotation, view.view_perspective = original
        added = set(bpy.data.objects) - self.before
        self.assertEqual(len(added), 2)
        self.assertTrue(all(tuple(obj.location) == (3, 4, 5) for obj in added))
        self.assertTrue(all(abs(obj.rotation_quaternion.dot(rotation)) > 1 - 1e-6 for obj in added))
        self.assertTrue(all(obj.type == 'MESH' and obj.active_material not in materials for obj in added))
        for obj in added:
            texture = obj.active_material.node_tree.nodes.active
            self.assertTrue(texture.outputs['Alpha'].is_linked)
            self.assertAlmostEqual(obj.dimensions.x / obj.dimensions.y, texture.image.size[0] / texture.image.size[1])
        self.assertIn(bpy.context.active_object, added)
        self.assertEqual(bpy.context.selected_objects, [bpy.context.active_object])

    def test_cancel_restart_reuses_timers_and_close_unregisters_them(self):
        item = dict(self.file('agent/asset-grid-repro-a.png'), node='1', asset='asset')
        task = {'id': 'task', 'workflow': 'workflow', 'files': [item]}
        outputs = types.SimpleNamespace(records={'task': task}, lock=RLock(), account='account', owns=lambda _task: True)
        plugin = types.SimpleNamespace(disposed=False, cancel_drag=unittest.mock.Mock(), begin_drag=lambda *_args, **_kwargs: drag_contract.WebDragState('drag', 'dragging'))
        controller = placement.Placement(plugin, outputs, 'test')
        try:
            controller.context = ('account', 'workflow')
            controller.decorate({'tasks': [task]})
            self.assertTrue(bpy.app.timers.is_registered(controller._prepare_timer))
            controller.cache[('task', '1', 'asset')] = placement.prepare_file(item, Path(controller.directory.name))
            request = {'command': 'begin', 'account': 'account', 'workflow': 'workflow', 'id': 'task', 'node': '1', 'asset': 'asset'}
            controller.request(request)
            controller.cancel()
            with patch.object(bpy.app.timers, 'register', wraps=bpy.app.timers.register) as register:
                controller.request(request)
                register.assert_not_called()
            self.assertTrue(bpy.app.timers.is_registered(controller._poll_timer))
            plugin.cancel_drag.side_effect = RuntimeError('provider unavailable')
            with self.assertRaisesRegex(RuntimeError, 'provider unavailable'):
                controller.close()
        finally:
            controller.close()
        self.assertFalse(bpy.app.timers.is_registered(controller._prepare_timer))
        self.assertFalse(bpy.app.timers.is_registered(controller._poll_timer))

    def test_confirmed_placement_keeps_click_orientation_after_view_changes(self):
        item = self.file('agent/asset-grid-repro-a.png')
        target = self.target()
        plugin = types.SimpleNamespace(disposed=False, drag_state=lambda _id: drag_contract.WebDragState('drag', 'dropped', target))
        task = {'id': 'task', 'workflow': 'workflow'}
        outputs = types.SimpleNamespace(records={'task': task}, lock=RLock(), account='account', owns=lambda record: True)
        controller = placement.Placement(plugin, outputs, 'test')
        view = self.area.spaces.active.region_3d
        original = view.view_rotation.copy()
        rotation = Quaternion(Vector((1, 2, 3)).normalized(), .83)
        bpy.utils.register_class(placement.NEXUS_COMFY_OT_place_result)
        try:
            controller.context = ('account', 'workflow')
            metadata = placement.prepare_file(item, Path(controller.directory.name))
            controller.active = {'task': 'task', 'item': item, 'metadata': metadata, 'account': 'account', 'workflow': 'workflow', 'blend': bpy.data.filepath, 'drag': 'drag'}
            view.view_rotation = rotation
            with patch.object(imports, 'surface_point', return_value=Vector((3, 4, 5))):
                self.assertTrue(controller.validate(target).allowed)
            view.view_rotation = Quaternion()
            controller.tick()
            added = set(bpy.data.objects) - self.before
            self.assertEqual(len(added), 1)
            obj = added.pop()
            self.assertEqual(tuple(obj.location), (3, 4, 5))
            self.assertGreater(abs(obj.rotation_quaternion.dot(rotation)), 1 - 1e-6)
        finally:
            view.view_rotation = original
            controller.close()
            bpy.utils.unregister_class(placement.NEXUS_COMFY_OT_place_result)

    def test_shader_insertion_uses_the_edit_tree_without_changing_links(self):
        self.area.type = 'NODE_EDITOR'
        space = self.area.spaces.active
        space.tree_type = 'ShaderNodeTree'
        tree = bpy.data.node_groups.new('Placement nested material', 'ShaderNodeTree')
        try:
            space.path.start(tree)
            target = self.target('NODE_EDITOR')
            destination, feedback = imports.resolve_destination(target, 'image', {})
            self.assertTrue(feedback.allowed)
            self.assertEqual(destination['tree'], tree)
            materials = set(bpy.data.materials)
            imports.import_placement(Path(self.file('agent/asset-grid-repro-a.png')['path']), 'image', {}, target)
            self.assertEqual([n.bl_idname for n in tree.nodes], ['ShaderNodeTexImage'])
            self.assertIsNotNone(tree.nodes[0].image)
            self.assertEqual(len(tree.links), 0)
            self.assertEqual(set(bpy.data.materials), materials)
            space.shader_type = 'WORLD'
            with self.assertRaises(ValueError):
                imports.resolve_destination(target, 'image', {})
        finally:
            bpy.data.node_groups.remove(tree)

    def test_local_view_includes_new_image_and_every_part_of_a_model(self):
        with bpy.context.temp_override(window=self.window, area=self.area, region=self.region):
            cube = self.scene.objects["Cube"]
            cube.select_set(True)
            bpy.context.view_layer.objects.active = cube
            bpy.ops.view3d.localview(frame_selected=False)
            try:
                viewport = bpy.context.space_data
                self.assertTrue(viewport.local_view)
                for filename, media in [('agent/asset-grid-repro-a.png', 'image'), ('animated_triangle.glb', 'model')]:
                    imports.import_placement(ASSETS / filename, media, {}, self.target())
                added = set(bpy.data.objects) - self.before
                self.assertEqual(len(added), 2)
                self.assertTrue(all(obj.local_view_get(viewport) for obj in added))
            finally:
                bpy.ops.view3d.localview(frame_selected=False)

    def test_model_anchor_and_animation_without_a_placement_parent(self):
        position = Vector((7, 8, 9))
        destination = {'kind': 'object', 'scene': self.scene, 'collection': self.scene.collection, 'position': position, 'rotation': Quaternion()}
        with patch.object(imports, 'resolve_destination', return_value=(destination, None)):
            imports.import_placement(ASSETS / 'animated_triangle.glb', 'model', {}, self.target())
        created = set(bpy.data.objects) - self.before
        self.assertEqual(len(created), 1)
        roots = [obj for obj in created if obj.parent is None]
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0].type, 'MESH')
        self.assertEqual(bpy.context.active_object, roots[0])
        bpy.context.view_layer.update()
        bounds = [obj.matrix_world @ Vector(corner) for obj in created if obj.type == 'MESH' for corner in obj.bound_box]
        anchor = (min(p.x for p in bounds) / 2 + max(p.x for p in bounds) / 2, min(p.y for p in bounds) / 2 + max(p.y for p in bounds) / 2, min(p.z for p in bounds))
        for actual, expected in zip(anchor, position):
            self.assertAlmostEqual(actual, expected, places=4)
        self.assertTrue(any(obj.animation_data for obj in created))

    def test_turned_multiroot_model_preserves_root_motion_and_authored_hierarchy(self):
        raw = (ASSETS / 'animated_triangle.glb').read_bytes()
        length = struct.unpack_from('<I', raw, 12)[0]
        model = json.loads(raw[20:20 + length])
        buffer = raw[28 + length:]
        model['bufferViews'].append({'buffer': 0, 'byteOffset': len(buffer), 'byteLength': 24})
        buffer += struct.pack('<6f', 0, 0, 0, 2, 0, 0)
        model['buffers'][0] = {'byteLength': len(buffer), 'uri': 'data:application/octet-stream;base64,' + base64.b64encode(buffer).decode()}
        model['accessors'].append({'bufferView': 3, 'componentType': 5126, 'count': 2, 'type': 'VEC3'})
        model['animations'][0]['samplers'].append({'input': 1, 'output': 3, 'interpolation': 'LINEAR'})
        model['animations'][0]['channels'].append({'sampler': 1, 'target': {'node': 0, 'path': 'translation'}})
        model['nodes'] += [{'name': 'authored group', 'children': [2]}, {'name': 'part', 'mesh': 0, 'translation': [3, 0, 0]}]
        model['scenes'][0]['nodes'] = [0]
        model['scenes'].append({'name': 'Partner scene', 'nodes': [1]})
        path = Path(self.directory.name) / 'moving.gltf'
        path.write_text(json.dumps(model))

        # Install the importer hook under this suite's isolated package name.
        prefs = bpy.context.preferences.addons
        entry = prefs.new()
        entry.module = package.__name__
        self.addCleanup(prefs.remove, entry)
        up = Vector((0, 0, 1))
        position = Vector((7, 8, 9))
        destination = {'kind': 'object', 'scene': self.scene, 'collection': self.scene.collection,
                       'position': position, 'rotation': Quaternion()}
        def meshes(added):
            return sorted((o for o in added if o.type == 'MESH'), key=lambda o: o.name)
        self.scene.frame_set(1)
        self.addCleanup(self.scene.frame_set, 1)
        scenes, collections = set(bpy.data.scenes), set(bpy.data.collections)
        imports.import_placement(path, 'model', {}, self.target(), destination=destination)
        self.assertEqual(set(bpy.data.scenes), scenes)
        self.assertEqual(set(bpy.data.collections), collections)
        reference = set(bpy.data.objects) - self.before
        angle = math.pi / 2
        landing = types.SimpleNamespace(spin=angle, align_to_normal=False, push=(), ground=False)
        module = types.SimpleNamespace(SceneDropPlacement=types.SimpleNamespace(from_json=lambda _: landing),
                                       record_model_extent=unittest.mock.Mock())
        with patch.object(package, 'glTF2ImportUserExtension', imports.glTF2ImportUserExtension, create=True), patch.object(imports, 'studio_module', return_value=module):
            imports.import_placement(path, 'model', {}, self.target(), destination={**destination, 'studio': 'test', 'landing': '{}'})
        added = set(bpy.data.objects) - reference - self.before
        self.assertEqual(len(added), 3)
        self.assertEqual(sum(o.type == 'EMPTY' for o in added), 1)
        self.assertTrue(any(o.parent and o.parent.type == 'EMPTY' for o in added))
        self.assertEqual(set(bpy.context.selected_objects), {o for o in added if not o.parent})
        turn = Quaternion(up, angle)
        for frame in (1, 12, 25):
            self.scene.frame_set(frame)
            for first, second in zip(meshes(reference), meshes(added), strict=True):
                for vertex in first.data.vertices:
                    expected = position + turn @ (first.matrix_world @ vertex.co - position)
                    self.assertLess((second.matrix_world @ vertex.co - expected).length, 1e-4)

    def test_sequence_uses_displayed_scene_and_rejects_overlap(self):
        other = bpy.data.scenes.new('Placement sequence scene')
        try:
            other.render.fps = 24
            self.window.workspace.sequencer_scene = other
            self.area.type = 'SEQUENCE_EDITOR'
            self.area.spaces.active.view_type = 'SEQUENCER'
            region = next(r for r in self.area.regions if r.type == 'WINDOW')
            x, y = region.view2d.view_to_region(20, 3.5, clip=False)
            target = self.target('SEQUENCE_EDITOR', x, y)
            info = placement.prepare_file(self.file('plain_video.mp4'), Path(self.directory.name))
            destination, _ = imports.resolve_destination(target, 'video', info)
            self.assertEqual(destination['scene'], other)
            imports.import_placement(ASSETS / 'plain_video.mp4', 'video', info, target)
            self.assertIsNone(self.scene.sequence_editor)
            strip = other.sequence_editor.strips[0]
            self.assertEqual(strip.channel, destination['channel'])
            self.assertEqual(strip.frame_final_duration, destination['length'])
            self.assertGreater(len(strip.retiming_keys), 0)
            with self.assertRaisesRegex(ValueError, '占用'):
                imports.resolve_destination(target, 'video', info)
        finally:
            self.window.workspace.sequencer_scene = self.original_scene
            bpy.data.scenes.remove(other)

    def test_failure_rolls_back_created_objects_and_images(self):
        destination = {'kind': 'object', 'scene': self.scene, 'collection': self.scene.collection, 'position': Vector((1, 2, 3)), 'rotation': Quaternion()}
        before_images = set(bpy.data.images)
        original = imports._create
        def fail_after_creation(*args):
            original(*args)
            raise ValueError('injected failure')
        with patch.object(imports, 'resolve_destination', return_value=(destination, None)), patch.object(imports, '_create', side_effect=fail_after_creation):
            with self.assertRaisesRegex(ValueError, 'injected failure'):
                imports.import_placement(ASSETS / 'agent/asset-grid-repro-a.png', 'image', {}, self.target())
        self.assertEqual(set(bpy.data.objects), self.before)
        self.assertEqual(set(bpy.data.images), before_images)

    def test_sequence_revalidates_frozen_targets_and_rolls_back_partial_video(self):
        self.area.type = 'SEQUENCE_EDITOR'
        target = self.target('SEQUENCE_EDITOR')
        destination = {'kind': 'sequence', 'scene': self.scene, 'frame': 20, 'channel': 3, 'length': 48, 'audio_length': 48}
        metadata = {'media': 'video', 'has_audio': True}
        editor = self.scene.sequence_editor_create()
        sound = editor.strips.new_sound('occupied audio track', str(ASSETS / 'silence.wav'), 4, 20)
        frozen = imports.restore_destination(imports.freeze_destination(destination))
        with self.assertRaisesRegex(ValueError, '占用'):
            imports.import_placement(ASSETS / 'plain_video.mp4', 'video', metadata, target, destination=frozen)
        editor.strips.remove(sound)
        editor.channels[3].lock = True
        with self.assertRaisesRegex(ValueError, '锁定'):
            imports.import_placement(ASSETS / 'plain_video.mp4', 'video', metadata, target, destination=frozen)
        editor.channels[3].lock = False
        sounds = set(bpy.data.sounds)
        def partial_video(*_args):
            editor.strips.new_movie('partial video', str(ASSETS / 'plain_video.mp4'), 3, 20)
            raise RuntimeError('injected audio failure')
        with patch.object(imports, '_create', side_effect=partial_video), self.assertRaisesRegex(RuntimeError, 'audio failure'):
            imports.import_placement(ASSETS / 'plain_video.mp4', 'video', metadata, target, destination=frozen)
        self.assertEqual(len(editor.strips), 0)
        self.assertEqual(set(bpy.data.sounds), sounds)


names = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
suite = unittest.defaultTestLoader.loadTestsFromNames(names, PlacementTests) if names else unittest.defaultTestLoader.loadTestsFromTestCase(PlacementTests)
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful():
    raise RuntimeError('Material placement acceptance failed')
