# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Optional 3D placement integration with the enabled InfHeartOS add-on."""
from __future__ import annotations

import sys
from importlib import import_module
from types import SimpleNamespace

import bpy
from mathutils import Vector

from .nexus_web import WebDragFeedback
from .placement_view import select_placement, visible_hit


def studio_package():
    for addon in bpy.context.preferences.addons:
        module = sys.modules.get(addon.module)
        if getattr(module, 'bl_info', {}).get('name') == 'InfHeartOS':
            return addon.module
    return None


def studio_module(package, name):
    if package != studio_package():
        raise ValueError('InfHeartOS 已停用，请重新放置素材。')
    try:
        return import_module(f'{package}.src.{name}')
    except ImportError as exc:
        raise ValueError('当前 InfHeartOS 无法加载三维放置组件。') from exc


class StudioPlacement:
    """Nexus owns the cursor and confirmation across editors. Studio draws the 3D landing."""

    def __init__(self, package, item, metadata):
        self.package = package
        self.gui = studio_module(package, 'studio.gui.asset_drag')
        self.apps = studio_module(package, 'studio.panels.app').AIStudio
        self.raycast = studio_module(package, 'utils.move_event').ray_cast
        self.transfer = studio_module(package, 'utils.asset_transfer')
        self.alt = False
        self.replace_target = None
        self.payload = self.gui.AssetDragPayload(metadata['media'], item.get('path', ''), item['name'],
                                                source='external_file', preview_path=metadata['preview'])
        self.app = None
        self.renderer = None
        self.target = None
        self.landing = None
        self.observer = None

    def clear_target(self):
        self.target = self.landing = self.replace_target = None

    def attach(self, context):
        app = self.apps.get_instance(context)
        if app is None or app.is_closed():
            result = bpy.ops.bas.open_ai_studio('INVOKE_DEFAULT')
            app = self.apps.get_instance(context)
            if 'CANCELLED' in result or app is None or app.is_closed():
                raise ValueError('无法在这个三维视图打开 InfHeartOS。')
            app.set_scene_mode(True)
        elif not app.interface_visible or app.panel_entrance_transition.is_exiting:
            app.toggle_interface()
        if app.should_exit() or app.asset_drag.payload is not None:
            raise ValueError('InfHeartOS 正在结束或放置其他素材，请稍后重试。')
        if app.welcome_hub.visible:
            app.welcome_hub.dismiss()
        if self.app is not app:
            spin = self.renderer.spin if self.renderer is not None else 0.0
            self.detach()
            self.app = app
            self.renderer = self.gui.AssetDragController(app)
            self.renderer.payload = self.payload
            self.renderer.spin = spin
            app.draw_call_add(self.draw)

    def destination(self, context, target):
        self.target = target
        self.landing = None
        app = self.app
        if app is None or app.is_closed() or app.should_exit() or not app.is_owned_context(context):
            raise ValueError('正在准备三维放置…')
        region = context.region
        xy = (round(region.x + target.x), round(region.y + target.y))
        event = SimpleNamespace(type='LEFTMOUSE', value='PRESS', mouse_x=xy[0], mouse_y=xy[1],
                                mouse_region_x=target.x, mouse_region_y=target.y)
        if (not app.interface_visible or app.overlay_manager.native_popup_active
                or app.ui_surface_hit_test(event)):
            raise ValueError('请移到三维视图的空白区域或可放置的物体上。')
        hit, location, normal, obj, fallback = self.raycast(context, event)
        hit, location, normal, obj = visible_hit(context, (target.x, target.y), hit, location, normal, obj)
        placement = self.gui.scene_drop_placement_from_ray(context, hit, location, normal, fallback,
                                                           target=obj, media_kind=self.payload.media_kind)
        if obj is not None and self.alt:
            current = self.transfer.scene_asset_payload(context, obj)
            if (not obj.is_editable or obj not in context.selectable_objects or self.gui.is_locked(obj)
                    or obj.type not in {'MESH', 'POINTCLOUD'} or current is None
                    or not self.gui.scene_drop_replaceable(self.payload.media_kind, current.media_kind)):
                raise ValueError('此物体无法替换。')
            self.replace_target = obj
        if self.replace_target is not None:
            self.label = f'替换「{obj.name}」'
        elif placement.layer:
            self.label = f'叠放到「{obj.name}」前方'
        elif placement.stick:
            self.label = f'贴到「{obj.name}」表面'
        elif placement.push:
            self.label = f'放到「{obj.name}」前方'
        else:
            self.label = f'放到「{obj.name}」上' if obj is not None else '放到地面'
        placement = self.renderer._turned(placement)
        self.landing = placement
        collection = context.collection
        if context.mode != 'OBJECT' or not context.scene.is_editable or not collection or not collection.is_editable:
            self.landing = None
            raise ValueError('需要物体模式及可编辑的场景和集合。')
        destination = {'kind': 'object', 'scene': context.scene, 'collection': collection,
                       'position': Vector(placement.location), 'rotation': context.region_data.view_rotation.copy(),
                       'studio': self.package, 'landing': placement.to_json()}
        if self.replace_target is not None:
            destination['replace_uid'] = self.replace_target.session_uid
        elif placement.layer:
            destination['layer_uid'] = context.scene.objects[placement.layer].session_uid
        return destination, WebDragFeedback(True)

    def draw(self, _area):
        placement = self.landing
        if placement is None or self.renderer is None:
            return
        render = self.renderer
        if self.payload.media_kind == 'image':
            render.tex_id = self.gui.TexturePool.get_tex_id(self.payload.preview_path)
        render._scene_placement = placement
        render._scene_replace = self.replace_target
        render._scene_landing = render._landing(placement)
        hint = '滚轮旋转 · 单击放置 · Esc 取消' if placement.spins and not self.replace_target else '单击放置 · Esc 取消'
        render._scene_caption = render._spin_caption(('', 'accent', hint, ''), self.replace_target)
        point = self.app.region_to_imgui_position((self.target.x, self.target.y))
        name = self.replace_target.name if self.replace_target is not None else ''
        render._draw_scene_preview(point, self.label, True, name)

    def wheel(self, event):
        if self.renderer is None or self.landing is None or self.replace_target is not None:
            return False
        self.renderer._over_scene = True
        return self.renderer.handle_scene_wheel(event, ui_blocked=False)

    def detach(self):
        if self.app is not None:
            self.app.draw_call_remove(self.draw)
        self.observer = self.renderer = self.app = None

    def close(self):
        self.clear_target()
        self.detach()


def _replacement_target(context, destination):
    obj = next((obj for obj in context.selectable_objects if obj.session_uid == destination['replace_uid']), None)
    if (obj is None or not obj.is_editable
            or studio_module(destination['studio'], 'utils.object_lock').is_locked(obj)):
        raise ValueError('原替换目标已变化，请重新放置。')
    return obj


def studio_board(context, image, name, destination):
    package = destination['studio']
    drop = studio_module(package, 'ops.asset_drop')
    placement = drop.SceneDropPlacement.from_json(destination['landing'])
    target = _replacement_target(context, destination) if 'replace_uid' in destination else None
    if target is not None:
        current = drop.scene_asset_payload(context, target)
        if target.type not in {'MESH', 'POINTCLOUD'} or current is None or not drop.scene_drop_replaceable('image', current.media_kind):
            raise ValueError('此物体无法替换。')
    plane = studio_module(package, 'utils.image_plane').build_image_plane_from_image(context, image, display_name=name)
    collection = destination['collection']
    if collection not in plane.users_collection:
        collection.objects.link(plane)
        for owner in tuple(plane.users_collection):
            if owner != collection:
                owner.objects.unlink(plane)
    if target is not None:
        # Use the verified image already loaded from disk, including for replacement.
        if target.type == 'POINTCLOUD':
            restore = drop._swap_object(context, target, plane)
            discarded = target
        else:
            restore = drop._replace_contents(target, plane, 'image')
            discarded, plane = plane, target
        try:
            if context.space_data.local_view:
                plane.local_view_set(context.space_data, True)
            select_placement(context, [plane], image=True)
            bpy.data.objects.remove(discarded)
        except Exception:
            restore()
            raise
        return None
    if placement.layer:
        target = next((obj for obj in context.scene.objects if obj.session_uid == destination['layer_uid']), None)
        if target is None:
            raise ValueError('目标图片已变化，请重新放置。')
        drop._place_layer(context, plane, target, placement)
    elif placement.stick:
        drop._place_on_face(context, plane, placement)
    else:
        drop._place_new_asset(context, plane, placement, board=True)
    return plane


def replace_model(context, path, destination):
    obj = _replacement_target(context, destination)
    drop = studio_module(destination['studio'], 'ops.asset_drop')
    payload = drop.AssetDragPayload('model', str(path), path.name, source='external_file')
    result = bpy.ops.bas.drop_asset('EXEC_DEFAULT', False, payload_json=payload.to_bytes().decode(),
                                   target_name=obj.name, placement_json=destination['landing'])
    if 'FINISHED' not in result:
        raise ValueError('无法替换这个物体。')
