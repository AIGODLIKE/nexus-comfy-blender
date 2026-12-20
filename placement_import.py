# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import math
from contextvars import ContextVar
from pathlib import Path

import bpy
from bpy_extras import view3d_utils
from mathutils import Vector, Quaternion

from .blender_output import _check_gltf, image_plane, import_model_objects
from .studio_placement import replace_model, studio_board, studio_module
from .nexus_web import WebDragFeedback
from .placement_view import select_placement, surface_point, target_context


# The glTF importer applies rotation_after to both the bind pose and animated root channels.
_model_rotation = ContextVar('nexus_comfy_model_rotation', default=None)


class glTF2ImportUserExtension:
    def gather_import_node_before_hook(self, vnode, _node, gltf):
        request = _model_rotation.get()
        if request is None or gltf.filename != request['path']:
            return
        parent = gltf.vnodes.get(vnode.parent)
        if parent is None or parent.type == parent.DummyRoot:
            vnode.rotation_after = request['rotation'] @ vnode.rotation_after
            request['applied'] = True


def freeze_destination(destination):
    return {key: ({'uid': value.session_uid} if key in {'scene', 'collection', 'tree'} else list(value) if key in {'position', 'rotation'} else value) for key, value in destination.items()}


def restore_destination(snapshot):
    trees = [*bpy.data.node_groups, *(m.node_tree for m in bpy.data.materials if m.node_tree)]
    groups = {'scene': bpy.data.scenes, 'collection': [*bpy.data.collections, *(s.collection for s in bpy.data.scenes)], 'tree': trees}
    destination = dict(snapshot)
    for key, group in groups.items():
        if key not in snapshot:
            continue
        value = next((item for item in group if item.session_uid == snapshot[key]['uid']), None)
        if value is None or not value.is_editable:
            raise ValueError('原放置目标已失效，无法重做。')
        destination[key] = value
    if destination['kind'] == 'object':
        destination['position'] = Vector(snapshot['position'])
        destination['rotation'] = Quaternion(snapshot['rotation'])
    return destination


def sequence_ranges(destination, metadata):
    scene = destination['scene']
    editor = scene.sequence_editor
    if not scene.is_editable or editor and editor.meta_stack:
        raise ValueError('需要可编辑且不在合成片段内部的序列时间线。')
    frame, channel = destination['frame'], destination['channel']
    ranges = [(channel, destination['length'])]
    if metadata['media'] == 'video' and metadata['has_audio']:
        ranges.append((channel + 1, destination['audio_length']))
    if frame < -1048574 or frame + max(length for _, length in ranges) > 1048574 or channel < 1 or ranges[-1][0] > 128:
        raise ValueError('落点超出帧或通道范围。')
    for track, duration in ranges:
        if editor and (any(s.channel == track and s.frame_final_start < frame + duration and s.frame_final_end > frame for s in editor.strips) or any(c.number == track and c.lock for c in editor.channels)):
            raise ValueError('所需通道已占用或锁定，请选择空位。')
    return ranges


def resolve_destination(target, media, metadata):
    window, area, region = target_context(target)
    with bpy.context.temp_override(window=window, area=area, region=region):
        context = bpy.context
        point = (target.x, target.y)
        if area.type == 'NODE_EDITOR' and media == 'image':
            space = context.space_data
            tree = space.edit_tree
            if space.tree_type != 'ShaderNodeTree' or space.shader_type != 'OBJECT' or tree is None or not tree.is_editable:
                raise ValueError('需要可编辑的材质节点树；不支持世界节点。')
            previous = space.cursor_location.copy()
            space.cursor_location_from_region(round(point[0]), round(point[1]))
            position = tuple(space.cursor_location)
            space.cursor_location = previous
            return {'kind': 'node', 'tree': tree, 'position': position}, WebDragFeedback(True, '图像纹理 · 点击放置', marker=point)
        if area.type == 'VIEW_3D' and media in {'image', 'model'}:
            collection = context.collection
            if context.mode != 'OBJECT' or not context.scene.is_editable or collection is None or not collection.is_editable:
                raise ValueError('需要物体模式及可编辑的场景和集合。')
            position = surface_point(context, point)
            marker = view3d_utils.location_3d_to_region_2d(region, context.region_data, position)
            return {'kind': 'object', 'scene': context.scene, 'collection': collection, 'position': position, 'rotation': context.region_data.view_rotation.copy()}, WebDragFeedback(True, '图片平面 · 点击放置' if media == 'image' else '模型 · 点击放置', marker=tuple(marker) if marker else point)
        if area.type == 'SEQUENCE_EDITOR' and media in {'audio', 'video'}:
            scene = context.sequencer_scene
            if context.space_data.view_type == 'PREVIEW' or scene is None or not scene.is_editable:
                raise ValueError('请移到可编辑的视频序列时间线。')
            editor = scene.sequence_editor
            if editor and editor.meta_stack:
                raise ValueError('请先退出合成片段，再放置素材。')
            x, y = region.view2d.region_to_view(*point)
            frame, channel = round(x), math.floor(y)
            fps = scene.render.fps / scene.render.fps_base
            length = max(1, math.ceil(metadata['seconds'] * fps))
            audio_length = max(1, math.ceil(metadata.get('audio_seconds', metadata['seconds']) * fps))
            destination = {'kind': 'sequence', 'scene': scene, 'frame': frame, 'channel': channel, 'length': length, 'audio_length': audio_length}
            ranges = sequence_ranges(destination, metadata)
            left, bottom = region.view2d.view_to_region(frame, channel, clip=False)
            right, top = region.view2d.view_to_region(frame + max(length, audio_length), ranges[-1][0] + 1, clip=False)
            return destination, WebDragFeedback(True, f'第 {frame} 帧 · 通道 {channel}' + (' / ' + str(channel + 1) if len(ranges) == 2 else ''), bounds=(left, bottom, right, top))
        raise ValueError('此素材不支持放入当前编辑器。')


def import_placement(path: Path, media, metadata, target, *, destination=None):
    if destination is None:
        destination, _ = resolve_destination(target, media, metadata)
    window, area, region = target_context(target)
    with bpy.context.temp_override(window=window, area=area, region=region):
        if destination['kind'] == 'sequence':
            sequence_ranges(destination, metadata)
        elif destination['kind'] == 'node':
            if not destination['tree'].is_editable:
                raise ValueError('目标节点树已不可编辑。')
        else:
            scene, collection = destination['scene'], destination['collection']
            if bpy.context.mode != 'OBJECT' or bpy.context.scene != scene or not scene.is_editable or not collection.is_editable or collection not in (scene.collection, *scene.collection.children_recursive):
                raise ValueError('目标场景或集合已变化，无法放置。')
    groups = (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.images, bpy.data.sounds, bpy.data.armatures, bpy.data.cameras, bpy.data.lights, bpy.data.actions, bpy.data.collections, bpy.data.shape_keys, bpy.data.node_groups, bpy.data.scenes)
    before = {item for group in groups for item in group}
    tree = destination.get('tree')
    nodes = set(tree.nodes) if tree else set()
    selected_nodes = [n for n in nodes if n.select]
    active_node = tree.nodes.active if tree else None
    scene = destination.get('scene')
    had_editor = bool(scene and scene.sequence_editor)
    strips = set(scene.sequence_editor.strips) if had_editor else set()
    active_strip = scene.sequence_editor.active_strip if had_editor else None
    strip_selection = {s: (s.select, s.select_left_handle, s.select_right_handle) for s in strips}
    animation_scene = bpy.data.scenes[0] if media == 'model' else None
    animation_state = ([t.name for t in animation_scene.gltf2_animation_tracks], animation_scene.gltf2_animation_applied) if animation_scene and hasattr(animation_scene, 'gltf2_animation_tracks') else None
    with bpy.context.temp_override(window=window, area=area, region=region):
        selected = list(bpy.context.selected_objects)
        active = bpy.context.view_layer.objects.active
        try:
            placed = _create(path, media, metadata, destination)
            if placed:
                select_placement(bpy.context, placed, image=media == 'image')
        except Exception:
            if animation_state is not None:
                animation_scene.gltf2_animation_tracks.clear()
                for name in animation_state[0]:
                    animation_scene.gltf2_animation_tracks.add().name = name
                animation_scene.gltf2_animation_applied = animation_state[1]
            if tree:
                for node in set(tree.nodes) - nodes:
                    tree.nodes.remove(node)
                for node in nodes:
                    node.select = node in selected_nodes
                tree.nodes.active = active_node
            if scene and scene.sequence_editor:
                for strip in set(scene.sequence_editor.strips) - strips:
                    scene.sequence_editor.strips.remove(strip)
                scene.sequence_editor.active_strip = active_strip
                for strip, selected_state in strip_selection.items():
                    strip.select, strip.select_left_handle, strip.select_right_handle = selected_state
                if not had_editor:
                    scene.sequence_editor_clear()
            bpy.data.batch_remove({item for group in groups for item in group} - before)
            for obj in tuple(bpy.context.selected_objects):
                obj.select_set(False)
            for obj in selected:
                obj.select_set(True)
            bpy.context.view_layer.objects.active = active
            raise


def _create(path, media, metadata, destination):
    kind = destination['kind']
    if kind == 'sequence':
        editor = destination['scene'].sequence_editor_create()
        frame, channel = destination['frame'], destination['channel']
        if media == 'audio':
            strip = editor.strips.new_sound(path.stem, str(path), channel, frame)
            strip.frame_final_duration = destination['length']
        else:
            strip = editor.strips.new_movie(path.stem, str(path), channel, frame)
            strip.retiming_keys.add(timeline_frame=int(strip.frame_final_end))
            strip.retiming_keys[-1].timeline_frame = frame + destination['length']
            if metadata['has_audio']:
                sound = editor.strips.new_sound(path.stem, str(path), channel + 1, frame)
                sound.frame_final_duration = destination['audio_length']
        return
    if media == 'model':
        if 'replace_uid' in destination:
            _check_gltf(path)
            replace_model(bpy.context, path, destination)
            return
        return _place_model(path, destination)
    image = bpy.data.images.load(str(path), check_existing=False)
    if min(image.size) <= 0 or not image.has_data:
        raise ValueError('图片无法解码。')
    if bpy.data.filepath and path.is_relative_to(Path(bpy.data.filepath).parent):
        image.filepath = bpy.path.relpath(str(path))
    if kind == 'node':
        tree = destination['tree']
        for node in tree.nodes:
            node.select = False
        node = tree.nodes.new('ShaderNodeTexImage')
        node.image = image
        node.location = destination['position']
        node.select = True
        tree.nodes.active = node
        return
    if 'studio' in destination:
        obj = studio_board(bpy.context, image, path.stem, destination)
        if obj is None:
            return
    else:
        obj = image_plane(image, path.stem, destination['collection'], fit_unit=True)
        obj.location = destination['position']
        obj.rotation_mode = 'QUATERNION'
        obj.rotation_quaternion = destination['rotation']
    if bpy.context.space_data.local_view:
        obj.local_view_set(bpy.context.space_data, True)
    return [obj]


def _place_model(path, destination):
    landing = None
    rotation = Quaternion()
    if 'studio' in destination:
        module = studio_module(destination['studio'], 'studio.gui.scene_drop_placement')
        landing = module.SceneDropPlacement.from_json(destination['landing'])
        up = Vector((0, 0, 1))
        rotation = Quaternion(up, landing.spin)
        if landing.align_to_normal:
            rotation = up.rotation_difference(Vector(landing.normal).normalized()) @ rotation
    turned = abs(rotation.w) < 1 - 1e-10
    request = {'path': str(path), 'rotation': rotation, 'applied': False}
    token = _model_rotation.set(request if turned else None)
    try:
        created = import_model_objects(path, destination['collection'])
    finally:
        _model_rotation.reset(token)
    if turned and not request['applied']:
        raise ValueError('模型未能按预览方向导入。')
    if bpy.context.space_data.local_view:
        for obj in created:
            obj.local_view_set(bpy.context.space_data, True)
    bpy.context.view_layer.update()
    bounds = [obj.matrix_world @ Vector(corner) for obj in created if obj.type == 'MESH' for corner in obj.bound_box]
    if not bounds:
        bounds = [obj.matrix_world.translation.copy() for obj in created]
    unturn = rotation.inverted()
    unturned = [unturn @ point for point in bounds] if turned else bounds
    low = Vector(tuple(min(p[i] for p in unturned) for i in range(3)))
    high = Vector(tuple(max(p[i] for p in unturned) for i in range(3)))
    anchor = Vector(((low.x + high.x) / 2, (low.y + high.y) / 2, low.z))
    offset = destination['position'] - rotation @ anchor
    if landing is not None:
        if landing.push:
            push = Vector(landing.push)
            depth = max(p.dot(push) for p in bounds) - min(p.dot(push) for p in bounds)
            offset += push * (depth / 2 + module.BOARD_CLEARANCE)
        if landing.ground:
            offset.z += max(0.0, -min(p.z + offset.z for p in bounds))
    members = set(created)
    roots = [obj for obj in created if obj.parent not in members]
    for obj in roots:
        obj.delta_location += offset
    if landing is not None:
        extents = studio_module(destination['studio'], 'studio.assets.model_extents')
        try:
            extents.record_model_extent(str(path), high - low, raw=True)
        except OSError:
            pass  # A read-only preview cache does not invalidate a placed model.
    return sorted(roots, key=lambda obj: obj.type == 'EMPTY')
