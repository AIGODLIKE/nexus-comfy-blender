# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import struct
from pathlib import Path
from threading import current_thread, main_thread

import bpy

from .output_tasks import saved_file_valid


def capture_target(outputs: list[dict], session: str) -> dict:
    scene = bpy.context.scene
    if not scene.is_editable:
        raise ValueError('当前场景为只读，不能作为导入目标。')
    target = {'session': session, 'blend': bpy.data.filepath, 'scene': scene.name, 'scene_uid': scene.session_uid, 'objects': {}, 'collections': {}}
    sequence_targets = set()
    for output in outputs:
        if output['media'] == 'model' and bpy.context.mode != 'OBJECT':
            raise ValueError('请先切换到物体模式，再生成三维导入任务。')
        if output['usage'] == 'material':
            name = output.get('object') or (bpy.context.active_object.name if bpy.context.active_object else '')
            obj = scene.objects.get(name)
            if obj is None or not hasattr(obj.data, 'materials') or obj.library is not None or obj.data.library is not None or obj.mode != 'OBJECT':
                raise ValueError('材质用途需要当前场景中的可编辑对象，并切换到物体模式。')
            output['object'] = name
            target['objects'][name] = obj.session_uid
        if output['usage'] == 'sequence':
            position = (output['channel'], output['frame'])
            if position in sequence_targets:
                raise ValueError('多个输出使用了同一轨道和起始帧，请先分配不同轨道。')
            sequence_targets.add(position)
        if output['usage'] == 'sequence' and scene.sequence_editor is not None:
            if any(strip.channel == output['channel'] and strip.frame_final_end > output['frame'] for strip in scene.sequence_editor.strips):
                raise ValueError('目标轨道已有片段，请先选择空轨道或较晚的起始帧。')
        name = output.get('collection', '')
        if name and output['usage'] not in {'material', 'sequence'}:
            collection = bpy.data.collections.get(name)
            if collection is None or not collection.is_editable or (collection not in list(scene.collection.children_recursive) and collection != scene.collection):
                raise ValueError('指定集合不在当前场景中，或集合为只读。')
            target['collections'][name] = collection.session_uid
    return target


def resolve_target(record: dict, session: str):
    target = record['target']
    scene = bpy.data.scenes.get(target['scene'])
    if target['session'] != session or target['blend'] != bpy.data.filepath or scene is None or scene.session_uid != target['scene_uid'] or not scene.is_editable:
        raise ValueError('工程或场景已变化，文件已保留。请明确选择导入当前工程。')
    for name, uid in target['objects'].items():
        obj = scene.objects.get(name)
        if obj is None or obj.session_uid != uid:
            raise ValueError('原目标对象已失效，文件已保留，请重新选择目标。')
    for name, uid in target['collections'].items():
        collection = bpy.data.collections.get(name)
        if collection is None or collection.session_uid != uid or not collection.is_editable or (collection != scene.collection and collection not in list(scene.collection.children_recursive)):
            raise ValueError('原目标集合已失效，文件已保留，请重新选择目标。')
    return scene


def _image_material(obj, image, *, movie=False, board=False):
    if obj.mode != 'OBJECT':
        raise ValueError('请先将目标对象切换到物体模式，再导入材质。')
    if obj.data.users > 1:
        obj.data = obj.data.copy()
    material = bpy.data.materials.new('Nexus Comfy')
    material.use_nodes = True
    shader = next(n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    texture = material.node_tree.nodes.new('ShaderNodeTexImage')
    texture.image = image
    if movie:
        texture.image_user.use_auto_refresh = True
        texture.image_user.frame_duration = image.frame_duration
    material.node_tree.links.new(texture.outputs['Color'], shader.inputs['Base Color'])
    if board:
        material.node_tree.links.new(texture.outputs['Alpha'], shader.inputs['Alpha'])
        material.node_tree.nodes.active = texture
    obj.data.materials.append(material)
    obj.active_material_index = len(obj.data.materials) - 1
    if obj.type == 'MESH':
        for face in obj.data.polygons:
            face.material_index = obj.active_material_index


def image_plane(image, name, collection, *, fit_unit=False):
    aspect = image.size[0] / max(image.size[1], 1)
    half_height = 0.5 / max(1, aspect) if fit_unit else 1.0
    half_width = aspect * half_height
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-half_width, -half_height, 0), (half_width, -half_height, 0),
                      (half_width, half_height, 0), (-half_width, half_height, 0)], [], [(0, 1, 2, 3)])
    uv = mesh.uv_layers.new()
    for loop, coordinate in zip(uv.data, [(0, 0), (1, 0), (1, 1), (0, 1)]):
        loop.uv = coordinate
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    _image_material(obj, image, board=True)
    return obj


def _check_gltf(path: Path):
    if path.suffix.lower() == '.glb':
        with path.open('rb') as stream:
            header = stream.read(20)
            if len(header) != 20:
                raise ValueError('三维文件不完整。')
            magic, version, length, size, kind = struct.unpack('<4sIIII', header)
            if magic != b'glTF' or version != 2 or kind != 0x4E4F534A or length != path.stat().st_size or size > length - 20:
                raise ValueError('三维文件格式无效。')
            data = json.loads(stream.read(size))
    else:
        data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('buffers', []), list) or not isinstance(data.get('images', []), list):
        raise ValueError('三维文件资料无效。')
    for item in [*data.get('buffers', []), *data.get('images', [])]:
        if not isinstance(item, dict) or not isinstance(item.get('uri', ''), str):
            raise ValueError('三维文件资源地址无效。')
        uri = item.get('uri', '')
        if uri and not uri.startswith('data:'):
            from urllib.parse import unquote, urlsplit
            decoded = unquote(uri)
            parsed = urlsplit(decoded)
            if parsed.scheme or parsed.netloc or decoded.startswith(('/', '\\')) or '\\' in decoded:
                raise ValueError('三维文件的外部贴图或数据未齐全，文件已保留，未导入。')
            resource = (path.parent / decoded).resolve()
            if not resource.is_relative_to(path.parent.resolve()) or not resource.is_file():
                raise ValueError('三维文件的外部贴图或数据未齐全，文件已保留，未导入。')


def import_model_objects(path, collection):
    _check_gltf(path)
    objects = set(bpy.data.objects)
    scenes = set(bpy.data.scenes)
    collections = set(bpy.data.collections)
    result = bpy.ops.import_scene.gltf(filepath=str(path), import_scene_extras=False, disable_bone_shape=True,
                                       import_select_created_objects=False, import_scene_as_collection=False)
    created = [obj for obj in bpy.data.objects if obj not in objects]
    if 'FINISHED' not in result or not created:
        raise ValueError('三维文件没有可导入的对象，原文件已保留。')
    for obj in created:
        if collection not in obj.users_collection:
            collection.objects.link(obj)
        for owner in obj.users_collection:
            if owner != collection:
                owner.objects.unlink(obj)
    # A multi-scene glTF can create scenes even when importing into one collection.
    unused = {scene for scene in set(bpy.data.scenes) - scenes if not scene.objects}
    unused.update(group for group in set(bpy.data.collections) - collections if not group.objects and not group.children)
    if unused:
        bpy.data.batch_remove(unused)
    return created


def import_file(path: Path, output: dict, scene, collection, frame: int) -> int:
    if current_thread() is not main_thread():
        raise RuntimeError('Blender 导入必须在主线程执行。')
    data_groups = (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.images, bpy.data.sounds)
    if output['media'] == 'model':
        data_groups += (bpy.data.armatures, bpy.data.cameras, bpy.data.lights, bpy.data.actions, bpy.data.collections,
                        bpy.data.scenes, bpy.data.shape_keys, bpy.data.node_groups)
    before = {item for group in data_groups for item in group}
    had_editor = bool(scene.sequence_editor)
    strips = set(scene.sequence_editor.strips) if had_editor else set()
    target = scene.objects.get(output.get('object', '')) if output['usage'] == 'material' else None
    original_data = target.data if target else None
    slots = len(original_data.materials) if original_data else 0
    active_slot = target.active_material_index if target else 0
    faces = [face.material_index for face in original_data.polygons] if target and target.type == 'MESH' else []
    try:
        return _import_file(path, output, scene, collection, frame)
    except Exception:
        if target:
            target.data = original_data
            while len(original_data.materials) > slots:
                original_data.materials.pop(index=len(original_data.materials) - 1)
            target.active_material_index = active_slot
            if target.type == 'MESH':
                for face, index in zip(original_data.polygons, faces):
                    face.material_index = index
        if scene.sequence_editor:
            for strip in set(scene.sequence_editor.strips) - strips:
                scene.sequence_editor.strips.remove(strip)
            if not had_editor:
                scene.sequence_editor_clear()
        bpy.data.batch_remove({item for group in data_groups for item in group} - before)
        raise


def _import_file(path: Path, output: dict, scene, collection, frame: int) -> int:
    media, usage = output['media'], output['usage']
    suffix = path.suffix.lower()
    if media == 'model':
        if bpy.context.mode != 'OBJECT':
            raise ValueError('请先切换到物体模式，再导入三维文件。')
        if suffix not in {'.glb', '.gltf'}:
            raise ValueError('首版三维导入仅支持 GLB/glTF，文件已保留。')
        selected = list(bpy.context.selected_objects)
        active = bpy.context.view_layer.objects.active
        try:
            with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
                import_model_objects(path, collection)
        finally:
            for obj in bpy.context.selected_objects:
                obj.select_set(False)
            for obj in selected:
                obj.select_set(True)
            bpy.context.view_layer.objects.active = active
        return frame
    if media in {'audio', 'video'} and usage == 'sequence':
        allowed = {'.wav', '.mp3', '.flac', '.ogg', '.opus', '.m4a', '.aac'} if media == 'audio' else {'.mp4', '.mov', '.webm', '.mkv', '.avi'}
        if suffix not in allowed:
            raise ValueError('此声音或视频格式暂不支持，文件已保留。')
        editor = scene.sequence_editor_create()
        channel = output['channel']
        if any(strip.channel == channel and strip.frame_final_end > frame for strip in editor.strips):
            raise ValueError('目标轨道已有片段，请选择空轨道或较晚的起始帧。')
        strip = editor.strips.new_sound(path.stem, str(path), channel, frame) if media == 'audio' else editor.strips.new_movie(path.stem, str(path), channel, frame)
        return int(strip.frame_final_end)
    if media not in {'image', 'video'}:
        raise ValueError('不支持此结果类型，文件已保留。')
    if media == 'image' and suffix not in {'.png', '.jpg', '.jpeg', '.webp', '.exr', '.tif', '.tiff', '.bmp'}:
        raise ValueError('此图片格式暂不支持，文件已保留。')
    image = bpy.data.images.load(str(path), check_existing=False)
    if image.size[0] <= 0 or image.size[1] <= 0 or not image.has_data:
        raise ValueError('图片或视频无法解码，文件已保留，未导入。')
    if media == 'video' and image.source != 'MOVIE':
        raise ValueError('文件未能识别为视频，未创建材质。')
    if usage in {'reference', 'plane'}:
        reference = usage == 'reference'
        obj = image_plane(image, path.stem, collection, fit_unit=reference)
        obj.hide_render = reference
        if reference and bpy.context.window and bpy.context.window.scene == scene:
            area = bpy.context.area
            if area is None or area.type != 'VIEW_3D':
                area = next((a for a in bpy.context.window.screen.areas if a.type == 'VIEW_3D'), None)
            if area and area.spaces.active.shading.type == 'SOLID':
                area.spaces.active.shading.color_type = 'TEXTURE'
    elif usage == 'material':
        _image_material(scene.objects[output['object']], image, movie=media == 'video')
    else:
        raise ValueError('导入用途无效。')
    if bpy.data.filepath and path.is_relative_to(Path(bpy.data.filepath).parent):
        image.filepath = bpy.path.relpath(str(path))
    return frame


def store_import_progress(scene, record):
    entries = dict(scene.get('nexus_comfy_imports', {}))
    entries[record['id']] = json.dumps({key: record.get(key, [] if key == 'imported' else {}) for key in ('imported', 'frames', 'result_collections')})
    scene['nexus_comfy_imports'] = entries


def import_task(tasks, identity: str, session: str, *, retarget=False):
    record = tasks.records[identity]
    if record['status'] not in {'ready', 'import_error', 'complete'}:
        raise ValueError('文件尚未完整下载，不能导入。')
    if retarget:
        if record['imported']:
            raise ValueError('部分结果已导入，请在原工程处理剩余结果，避免混入其他工程。')
        outputs = [{**o, 'object': '', 'collection': ''} for o in record['outputs']]
        tasks._update(identity, target=capture_target(outputs, session), outputs=outputs, result_collections={}, frames={})
        record = tasks.records[identity]
    scene = resolve_target(record, session)
    if record.get('undo_tracked'):
        progress = json.loads(scene.get('nexus_comfy_imports', {}).get(identity, '{}'))
        imported = progress.get('imported', [])
        if record.get('importing') and record['importing'] not in imported:
            raise ValueError('上次导入结果不明，请先核对场景，避免重复导入。')
        record = tasks._update(identity, imported=imported, frames=progress.get('frames', {}), result_collections=progress.get('result_collections', {}), importing=None)
    else:
        if record.get('importing'):
            raise ValueError('上次导入结果不明，请先核对场景，避免重复导入。')
    outputs = {o['node']: o for o in record['outputs']}
    frames = dict(record.get('frames', {}))
    primary_files = [item for item in record['files'] if item['node'] in outputs and not (outputs[item['node']]['media'] == 'model' and Path(item['path']).suffix.lower() in {'.bin', '.png', '.jpg', '.jpeg', '.webp'})]
    if any(not any(item['node'] == node for item in primary_files) for node in outputs):
        raise ValueError('结果缺少可导入的主文件，素材已保留。')
    for item in record['files']:
        if not saved_file_valid(item):
            raise ValueError('已保存的素材文件已被移动或删除，请继续接收以恢复文件。')
    if not record.get('undo_tracked'):
        store_import_progress(scene, record)
        record = tasks._update(identity, undo_tracked=True)
    for item in primary_files:
        token = item['node'] + ':' + item['asset']
        if token in record['imported']:
            continue
        output = outputs[item['node']]
        path = Path(item['path'])
        saved_collection = record.get('result_collections', {}).get(item['node'])
        collection = bpy.data.collections.get(saved_collection['name']) if saved_collection else None
        if saved_collection and (collection is None or collection.session_uid != saved_collection['uid'] or collection not in list(scene.collection.children_recursive)):
            raise ValueError('本任务的结果集合已变化，未继续导入。')
        if output['usage'] in {'sequence', 'material'}:
            collection = scene.collection
        created_collection = None
        try:
            if collection is None:
                parent = bpy.data.collections.get(output.get('collection', '')) or scene.collection
                collection = bpy.data.collections.new('Nexus Comfy 结果')
                created_collection = collection
                parent.children.link(collection)
                tasks._update(identity, result_collections={**record.get('result_collections', {}), item['node']: {'name': collection.name, 'uid': collection.session_uid}})
            tasks._update(identity, importing=token)
            end = import_file(path, output, scene, collection, frames.get(item['node'], output['frame']))
        except Exception as exc:
            collections = dict(tasks.records[identity].get('result_collections', {}))
            if created_collection is not None and not created_collection.all_objects and not created_collection.children:
                bpy.data.collections.remove(created_collection)
                collections.pop(item['node'], None)
            tasks._update(identity, importing=None, status='import_error', message=str(exc), result_collections=collections)
            raise
        frames[item['node']] = end
        store_import_progress(scene, {**record, 'imported': [*record['imported'], token], 'frames': frames, 'result_collections': tasks.records[identity].get('result_collections', {})})
        record = tasks._update(identity, imported=[*record['imported'], token], importing=None, frames=frames, result_collections=tasks.records[identity].get('result_collections', {}))
    tasks._update(identity, status='complete', message='素材已导入 Blender。')
