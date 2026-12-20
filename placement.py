# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import hashlib
import json
import math
import struct
import zlib
from dataclasses import asdict, replace
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory

import bpy

from .nexus_web import WebDragFeedback, WebDragPreview, WebDragTarget
from .cloud_resources import READ_LIMIT
from .output_tasks import output_media, saved_file_valid
from .storage import atomic_write, contained_path
from .studio_placement import StudioPlacement, studio_package
from .placement_import import import_placement, resolve_destination, freeze_destination, restore_destination
from .placement_view import target_context

FORMATS = {
    'image': {'.png', '.jpg', '.jpeg', '.webp', '.exr', '.tif', '.tiff', '.bmp'},
    'model': {'.glb', '.gltf'},
    'video': {'.mp4', '.mov', '.webm', '.mkv', '.avi'},
    'audio': {'.wav', '.mp3', '.flac', '.ogg', '.opus', '.m4a', '.aac'},
}


def _icon(path, media):
    size = 96
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            if media == 'audio':
                mark = abs(y - 48) < 8 + 22 * abs(math.sin(x / 9)) and 20 < x < 76 and x % 9 < 5
            elif media == 'model':
                mark = abs(abs(x - 48) + abs(y - 48) - 30) < 3 or abs(x - 48) < 2 and 48 < y < 78
            else:
                mark = 30 < x < 68 and abs(y - 48) < (68 - x) * .65
            rows.extend((238, 242, 248, 240) if mark else (39, 47, 61, 230))
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def file_stamp(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def image_preview(path, preview):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        if image.source != 'FILE':
            raise ValueError('此素材不是可放置的静态图片。')
        width, height = image.size
        if min(width, height) <= 0 or not image.has_data:
            raise ValueError('图片无法解码。')
        source_format = image.file_format
        ratio = min(180 / width, 180 / height, 1)
        image.scale(max(1, round(width * ratio)), max(1, round(height * ratio)))
        image.file_format = 'PNG'
        image.filepath_raw = str(preview)
        image.save()
        return source_format
    finally:
        bpy.data.images.remove(image)


def prepare_file(item, directory):
    path = Path(item['path'])
    media = output_media(item)
    if media not in FORMATS or path.suffix.lower() not in FORMATS[media]:
        raise ValueError('此文件格式暂不支持放置。')
    stamp = file_stamp(path)
    if stamp is None or not saved_file_valid(item):
        raise ValueError('已保存的文件不存在。')
    preview = directory / (item['sha256'] + '.png')
    info = {'media': media, 'preview': str(preview)}
    if media == 'image':
        image_preview(path, preview)
    else:
        _icon(preview, media)
    if media in {'audio', 'video'}:
        import aud
        try:
            sound = aud.Sound.file(str(path))
            sample_rate, _channels = sound.specs
            seconds = sound.length / sample_rate if sample_rate > 0 else 0
        except aud.error:
            if media == 'audio':
                raise ValueError('声音无法解码。') from None
            seconds = 0
        info.update(has_audio=seconds > 0, audio_seconds=seconds)
        if media == 'video':
            clip = bpy.data.movieclips.load(str(path), check_existing=False)
            try:
                seconds = clip.frame_duration / clip.fps if clip.fps > 0 else 0
            finally:
                bpy.data.movieclips.remove(clip)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('无法读取媒体时长。')
        info['seconds'] = seconds
    if stamp != file_stamp(path):
        raise ValueError('素材文件在准备期间已变化，请重新准备后放置。')
    info['stamp'] = stamp
    info['digest'] = item['sha256']
    return info


def prepared_file_valid(item, metadata):
    path = Path(item['path'])
    if file_stamp(path) != tuple(metadata['stamp']) or item['sha256'] != metadata['digest']:
        raise ValueError('素材文件已变化，请重新准备后放置。')


def current_placement_task(tasks, workflow):
    latest = max((task for task in tasks if task.get('workflow') == workflow and not task.get('local_import')),
                 key=lambda task: task.get('created', 0), default=None)
    return latest if latest and not latest.get('preview_cleared') else None


def prepare_input_image(attachment, preview_directory):
    if attachment is None or not 0 < attachment.stat().st_size <= READ_LIMIT:
        raise ValueError('当前输入图片不可用。')
    data = attachment.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    preview = preview_directory / (digest + '.png')
    source_format = image_preview(attachment, preview)
    suffix = {
        'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp', 'BMP': '.bmp',
        'TIFF': '.tif', 'OPEN_EXR': '.exr', 'OPEN_EXR_MULTILAYER': '.exr', 'HDR': '.hdr',
    }.get(source_format)
    if not suffix:
        raise ValueError('当前输入图片格式不支持放置。')
    item = {'name': digest + suffix, 'sha256': digest, 'size': len(data)}
    metadata = {'media': 'image', 'preview': str(preview), 'digest': digest}
    return item, metadata, data


def save_input_image(item, material_root, data):
    path = contained_path(material_root, '对比输入/' + item['name'])
    item['path'] = str(path)
    if not path.exists():
        try:
            atomic_write(path, data, overwrite=False)
        except FileExistsError:
            pass
    stamp = file_stamp(path)
    if not stamp or not saved_file_valid(item) or stamp != file_stamp(path):
        raise ValueError('输入图片保存失败或已变化。')
    return stamp


class Placement:
    def __init__(self, plugin, outputs, window_key):
        self.plugin, self.outputs, self.window_key = plugin, outputs, window_key
        self.cache = {}
        self.pending = {}
        self.directory = TemporaryDirectory(prefix='nexus-comfy-placement-')
        self.context = None
        self.active = None
        self.studio = None
        self._prepare_timer = self.prepare
        self._poll_timer = self.tick

    def decorate(self, snapshot):
        account, workflow = self.context or (None, None)
        task = current_placement_task(snapshot['tasks'], workflow)
        self.pending.clear()
        if account and workflow and task:
            for item in task['files']:
                key = (task['id'], item['node'], item['asset'])
                cached = self.cache.get(key)
                stamp = file_stamp(Path(item['path']))
                if cached and (cached['stamp'] != stamp or cached['digest'] != item['sha256']):
                    self.cache.pop(key)
                    cached = None
                if cached is None:
                    self.pending[key] = dict(item)
                item['placement'] = {'ready': bool(cached and 'error' not in cached), 'reason': cached.get('error', '') if cached else '正在准备素材预览…', 'media': output_media(item)}
        snapshot['placementPending'] = bool(self.pending)
        if self.pending and not bpy.app.timers.is_registered(self._prepare_timer):
            bpy.app.timers.register(self._prepare_timer, first_interval=.01)

    def prepare(self):
        if not self.pending:
            return None
        key = next(iter(self.pending))
        item = self.pending.pop(key)
        stamp = file_stamp(Path(item['path']))
        try:
            self.cache[key] = prepare_file(item, Path(self.directory.name))
        except (OSError, ValueError, RuntimeError) as exc:
            self.cache[key] = {'error': str(exc), 'stamp': stamp, 'digest': item['sha256']}
        return .01 if self.pending else None

    def require_current_task(self, identity, workflow):
        with self.outputs.lock:
            owned = (record for record in self.outputs.records.values() if self.outputs.owns(record))
            latest = current_placement_task(owned, workflow)
            if latest is None or latest['id'] != identity:
                raise ValueError('当前结果已变化，请重新选择素材。')
            return latest

    def request(self, payload, *, attachment=None, material_root=None):
        command = payload.get('command')
        if command == 'context':
            context = (payload.get('account'), payload.get('workflow'))
            if context != self.context:
                self.cancel()
                self.pending.clear()
                self.context = context
            return {'ok': True}
        if command not in {'begin', 'begin_input'} or self.active is not None:
            raise ValueError('已有放置操作，或请求无效。')
        account, workflow = payload.get('account'), payload.get('workflow')
        if not account or not workflow or self.context != (account, workflow) or self.outputs.account != account:
            raise ValueError('账号或工作流已变化，请重新选择素材。')
        task = self.require_current_task(payload.get('id'), workflow)
        input_source = None
        if command == 'begin_input':
            if material_root is None or not task['files']:
                raise ValueError('素材尚未准备就绪。')
            item, prepared, data = prepare_input_image(attachment, Path(self.directory.name))
            input_source = (material_root, data)
        else:
            item = next((f for f in task['files'] if f['node'] == payload.get('node') and f['asset'] == payload.get('asset')), None)
            key = (task['id'], payload.get('node'), payload.get('asset'))
            prepared = self.cache.get(key)
            if item is None or prepared is None or 'error' in prepared:
                raise ValueError('素材尚未准备就绪。')
            prepared_file_valid(item, prepared)
        self.active = {'item': dict(item), 'metadata': dict(prepared), 'account': account, 'workflow': workflow,
                       'task': task['id'], 'blend': bpy.data.filepath, 'input': input_source}
        try:
            package = studio_package() if prepared['media'] in {'image', 'model'} else None
            if package:
                self.studio = StudioPlacement(package, item, prepared)
            preview = WebDragPreview(prepared['preview'], size=(72, 72)) if package else WebDragPreview(prepared['preview'])
            drag = self.plugin.begin_drag(self.window_key, preview=preview, mode='click', hide_source=True,
                                          validate_target=self.validate)
            self.active['drag'] = drag.drag_id
            if not bpy.app.timers.is_registered(self._poll_timer):
                bpy.app.timers.register(self._poll_timer, first_interval=.03)
        except Exception:
            self.cancel()
            raise
        return {'ok': True}

    def validate(self, target):
        if self.active is None:
            return WebDragFeedback(False, '放置已结束。')
        try:
            self.active.pop('destination', None)
            if self.studio is not None:
                self.studio.clear_target()
                if target and target.area_type == 'VIEW_3D' and not target.over_web:
                    window, area, region = target_context(target)
                    with bpy.context.temp_override(window=window, area=area, region=region):
                        # Studio owns a single WINDOW region. In quad view use the actual quadrant.
                        if not bpy.context.space_data.region_quadviews:
                            destination, feedback = self.studio.destination(bpy.context, target)
                            self.active['destination'] = freeze_destination(destination)
                            return feedback
            destination, feedback = resolve_destination(target, self.active['metadata']['media'], self.active['metadata'])
            self.active['destination'] = freeze_destination(destination)
            return replace(feedback, label=self.active['item']['name'][:60] + ' · ' + feedback.label)
        except (ValueError, RuntimeError, ReferenceError) as exc:
            return WebDragFeedback(False, str(exc))

    def tick(self):
        active = self.active
        if active is None:
            return None
        try:
            if active['account'] != self.outputs.account or self.context != (active['account'], active['workflow']) or active['blend'] != bpy.data.filepath:
                self.cancel()
                return None
            state = self.plugin.drag_state(active['drag'])
            if state is None or state.phase == 'cancelled':
                self.active = None
                if state is not None and state.reason in {'validation_failed', 'preview_failed'}:
                    raise ValueError('素材放置预览失败，请重新选择素材。')
                return None
            if state.phase == 'dragging':
                studio = self.studio
                if studio is not None and studio.package not in bpy.context.preferences.addons:
                    raise ValueError('InfHeartOS 已停用，请重新放置素材。')
                if studio is not None and studio.app is not None and (
                        studio.app.is_closed() or studio.app.should_exit() or not studio.app.interface_visible):
                    self.cancel()
                    return None
                if studio is not None and studio.target is not None:
                    window, area, region = target_context(studio.target)
                    with bpy.context.temp_override(window=window, area=area, region=region):
                        if studio.app is None or not studio.app.is_owned_context(bpy.context):
                            studio.attach(bpy.context)
                            if 'RUNNING_MODAL' not in bpy.ops.nexus_comfy.placement_input('INVOKE_DEFAULT'):
                                raise ValueError('无法启用三维视图放置操作。')
                return .03
            self.active = None
            if state.target is None or 'destination' not in active:
                raise ValueError('放置目标已失效，请重新选择落点。')
            self.require_current_task(active['task'], active['workflow'])
            window, area, region = target_context(state.target)
            window.cursor_set('WAIT')
            try:
                if active.get('input') is not None:
                    material_root, data = active['input']
                    active['metadata']['stamp'] = save_input_image(active['item'], material_root, data)
                with bpy.context.temp_override(window=window, area=area, region=region):
                    result = bpy.ops.nexus_comfy.place_result('EXEC_DEFAULT', True, payload=json.dumps({'item': active['item'], 'metadata': active['metadata'], 'target': asdict(state.target)}), destination=json.dumps(active['destination']))
                if 'FINISHED' not in result:
                    raise ValueError('素材未能放置。')
            finally:
                window.cursor_set('DEFAULT')
        except Exception as exc:
            # A failing external callback must not strand the hidden window or its drag.
            self.cancel()
            if not self.plugin.disposed:
                self.plugin.show_window(self.window_key)
                self.plugin.bridge().event.emit('plugin.nexus_comfy.placement_error', {'message': str(exc)})
        finally:
            if self.active is None:
                self.end_studio()
        return None

    def end_studio(self):
        studio, self.studio = self.studio, None
        if studio is not None:
            studio.close()

    def cancel(self):
        active, self.active = self.active, None
        try:
            self.end_studio()
        finally:
            if active and active.get('drag') and not self.plugin.disposed:
                self.plugin.cancel_drag(active['drag'])

    def close(self):
        try:
            self.cancel()
        finally:
            for callback in (self._prepare_timer, self._poll_timer):
                if bpy.app.timers.is_registered(callback):
                    bpy.app.timers.unregister(callback)
            self.pending.clear()
            self.cache.clear()
            self.directory.cleanup()


class NEXUS_COMFY_OT_placement_input(bpy.types.Operator):
    bl_idname = 'nexus_comfy.placement_input'
    bl_label = '调整素材放置方向'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        from . import _placement
        if _placement is None or _placement.studio is None:
            return {'CANCELLED'}
        self.owner = _placement
        self.studio = _placement.studio
        self.studio.observer = self
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if self.owner.studio is not self.studio or self.studio.observer is not self:
            return {'FINISHED', 'PASS_THROUGH'}
        if event.value == 'PRESS' and event.type in {'ESC', 'RIGHTMOUSE'}:
            self.owner.cancel()
            return {'FINISHED'}
        if event.type in {'LEFT_ALT', 'RIGHT_ALT', 'MOUSEMOVE', 'LEFTMOUSE', 'INBETWEEN_MOUSEMOVE'}:
            self.studio.alt = bool(event.alt)
        if self.studio.wheel(event):
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}


class NEXUS_COMFY_OT_place_result(bpy.types.Operator):
    bl_idname = 'nexus_comfy.place_result'
    bl_label = '放置 Comfy 素材'
    bl_options = {'INTERNAL', 'UNDO'}
    __annotations__ = {
        'payload': bpy.props.StringProperty(options={'HIDDEN'}),
        'destination': bpy.props.StringProperty(options={'HIDDEN'}),
    }

    def execute(self, context):
        del context
        try:
            data = json.loads(self.payload)
            item = data['item']
            prepared_file_valid(item, data['metadata'])
            target = WebDragTarget(**data['target'])
            if self.destination:
                destination = restore_destination(json.loads(self.destination))
            else:
                destination, _ = resolve_destination(target, data['metadata']['media'], data['metadata'])
                self.destination = json.dumps(freeze_destination(destination))
            import_placement(Path(item['path']), data['metadata']['media'], data['metadata'], target, destination=destination)
        except (ValueError, OSError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}
