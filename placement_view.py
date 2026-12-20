# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

import math

import bpy
from bpy_extras import view3d_utils
from mathutils import Vector
from mathutils.geometry import intersect_line_plane


def select_placement(context, objects, *, image=False):
    for obj in tuple(context.selected_objects):
        obj.select_set(False)
    for obj in objects:
        obj.select_set(True)
    context.view_layer.objects.active = objects[0]
    if image and context.space_data.shading.type == 'SOLID':
        context.space_data.shading.color_type = 'TEXTURE'


def target_context(target):
    if target is None or target.over_web:
        raise ValueError('请移到支持的编辑器空白区域。')
    window = next((w for w in bpy.context.window_manager.windows if w.as_pointer() == target.window_pointer), None)
    area = next((a for a in window.screen.areas if a.as_pointer() == target.area_pointer), None) if window else None
    if area is None or area.type != target.area_type:
        raise ValueError('目标编辑器已变化，请重新选择落点。')
    regions = [r for r in area.regions if r.type == 'WINDOW' and
               (target.region_pointer is None or r.as_pointer() == target.region_pointer)]
    if len(regions) != 1:
        raise ValueError('无法确定鼠标所在的视图区，请重新选择落点。')
    return window, area, regions[0]


def visible_hit(context, position, hit, point, normal, obj):
    if not hit or obj is None:
        return False, point, normal, None
    obj = obj.original
    if obj.visible_get(view_layer=context.view_layer, viewport=context.space_data):
        return True, point, normal, obj
    origin = view3d_utils.region_2d_to_origin_3d(context.region, context.region_data, position)
    direction = view3d_utils.region_2d_to_vector_3d(context.region, context.region_data, position)
    closest = None
    distance = math.inf
    for instance in context.evaluated_depsgraph_get().object_instances:
        obj = instance.object
        if obj.type != 'MESH' or not obj.original.visible_get(view_layer=context.view_layer, viewport=context.space_data):
            continue
        inverse = instance.matrix_world.inverted_safe()
        hit, local, normal, _index = obj.ray_cast(inverse @ origin, inverse.to_3x3() @ direction)
        if hit:
            world = instance.matrix_world @ local
            depth = (world - origin).length_squared
            if depth < distance:
                distance = depth
                closest = (world, (inverse.to_3x3().transposed() @ normal).normalized(), obj.original)
    return (True, *closest) if closest else (False, point, normal, None)


def surface_point(context, position):
    region, view = context.region, context.region_data
    if view is None:
        raise ValueError('此三维视图暂时不可放置。')
    origin = view3d_utils.region_2d_to_origin_3d(region, view, position)
    direction = view3d_utils.region_2d_to_vector_3d(region, view, position)
    hit, point, normal, _index, obj, _matrix = context.scene.ray_cast(context.evaluated_depsgraph_get(), origin, direction)
    hit, point, _, _ = visible_hit(context, position, hit, point, normal, obj)
    if hit:
        return point
    normal = view.view_rotation @ Vector((0, 0, 1))
    point = intersect_line_plane(origin, origin + direction, context.scene.cursor.location, normal)
    if point is None:
        raise ValueError('无法确定三维落点，请调整视图。')
    return point
