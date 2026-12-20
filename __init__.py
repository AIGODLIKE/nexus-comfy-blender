# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Nexus Comfy viewport entry and embedded workflow editor."""

from __future__ import annotations

import json
import hashlib
from contextlib import ExitStack
from time import monotonic
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlencode

import bpy
import bpy.utils.previews

from .nexus_web import (
    WebBridgeContext,
    WebErrorKind,
    WebJSONValue,
    WebOperationError,
    WebPlugin,
    bind,
    register_provider,
    unregister_provider,
    web,
)
from .storage import UserStorage, read_object, storage_roots
from .output_tasks import OutputTasks, validate_outputs, saved_file_valid
from .blender_output import capture_target, import_task
from .placement_import import glTF2ImportUserExtension as glTF2ImportUserExtension
from .placement import Placement, NEXUS_COMFY_OT_place_result, NEXUS_COMFY_OT_placement_input
from .cloud_auth import AGENT_SCOPES, CloudAuth, granted_scopes
from .node_catalog import NodeCatalog
from .cloud_resources import CloudResources, resource_route
from .cloud_operations import CloudOperations, IMAGE_SUFFIXES, error_result
from .template_library import MIME_TYPES, TemplateLibrary

PLUGIN_ID = "nexus_comfy"
WINDOW_KEY = "connection_test"
_ROOT = Path(__file__).parent
_plugin: WebPlugin | None = None
_placement: Placement | None = None
_icons: bpy.utils.previews.ImagePreviewCollection | None = None
_templates: TemplateLibrary | None = None
_storage: UserStorage | None = None
_page_ready = False
_outputs: OutputTasks | None = None
_auth: CloudAuth | None = None
_nodes: NodeCatalog | None = None
_resources: CloudResources | None = None
_operations: CloudOperations | None = None
_cloud_signature = None
_cloud_revision = 0
_session = uuid4().hex


def _connection_status(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    del payload, context
    return {"connected": True, "blender": bpy.app.version_string}


def _reuse_resource(resources, key, publish, **options):
    try:
        return resources.ref(key, window_key=options["window_key"])
    except WebOperationError as exc:
        if exc.kind != WebErrorKind.NOT_FOUND:
            raise
    return publish(key, **options)


def _template_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    if _templates is None or _plugin is None:
        return {"error": "模板下载服务尚未就绪"}
    if not isinstance(payload, dict) or not isinstance(payload.get("lease"), str):
        return {"error": "模板请求无效。"}
    lease = payload["lease"]
    assert isinstance(lease, str)
    try:
        if payload.get("release") is True:
            _templates.release(lease)
            return {"ready": True}
        name = payload.get("name")
        if not isinstance(name, str):
            return {"error": "模板名称无效。"}
        path = _templates.acquire(name, lease, online=bpy.app.online_access, force=payload.get("force") is True)
        if path is None:
            return {"ready": False}
        resources = _plugin.bridge().resource
        mime = MIME_TYPES[path.suffix.lower()]
        options = {"path": path, "mime": mime, "window_key": context.window_key, "ttl_seconds": 300}
        stat = path.stat()
        version = json.dumps([name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
        key = "template:" + hashlib.sha256(version.encode()).hexdigest()
        publish = resources.image if mime in {"image/png", "image/jpeg", "image/webp", "image/gif"} else resources.file
        ref = _reuse_resource(resources, key, publish, **options)
        return {"ready": True, "ref": ref}
    except (OSError, ValueError, WebOperationError) as exc:
        return {"error": str(exc)}


def _storage_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    if _storage is None or _plugin is None:
        return {"error": "本机存储尚未就绪。"}
    try:
        if not isinstance(payload, dict) or not isinstance(payload.get("resourceId"), str):
            raise ValueError("存储请求无效。")
        resource_id = payload["resourceId"]
        assert isinstance(resource_id, str)
        attached = context.resource.take(resource_id)
        request = json.loads(attached.path.read_text(encoding="utf-8"))
        if not isinstance(request, dict) or not isinstance(request.get("route"), str):
            raise ValueError("存储请求内容无效。")
        method, body = request.get("method", "GET"), request.get("body")
        if method not in {"GET", "POST", "DELETE"} or (body is not None and not isinstance(body, str)):
            raise ValueError("存储请求格式无效。")
        status, value, is_text = _storage.request(request["route"], method, body)
    except FileExistsError:
        status, value, is_text = 409, {"error": "已有同名文件，未覆盖。"}, False
    except FileNotFoundError:
        status, value, is_text = 404, {"error": "找不到此文件。"}, False
    except (OSError, ValueError, WebOperationError) as exc:
        status, value, is_text = 500, {"error": f"本机保存失败，原记录已保留：{exc}"}, False
    encoded = json.dumps({"status": status, "body": value, "text": is_text}, ensure_ascii=False).encode("utf-8")
    ref = _plugin.bridge().resource.bytes(
        f"storage:{uuid4().hex}", data=encoded, mime="application/json", window_key=context.window_key, ttl_seconds=300,
    )
    return {"ref": ref}


def _storage_control(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    del context
    global _page_ready, _cloud_revision
    if _storage is None or _templates is None:
        return {"error": "本机存储尚未就绪。"}
    try:
        if not isinstance(payload, dict):
            raise ValueError("存储操作无效。")
        command = payload.get("command", "status")
        if command == "ready":
            _cloud_revision += 1
            _templates.release_all()
            _page_ready = True
            return {"ready": True}
        elif command == "configure":
            mode, directory = payload.get("mode"), payload.get("directory", "")
            if not isinstance(mode, str) or not isinstance(directory, str):
                raise ValueError("素材位置无效。")
            _storage.configure_materials(mode, directory)
        elif command == "open":
            folder = _storage.material_directory(bpy.data.filepath)
            folder.mkdir(parents=True, exist_ok=True)
            bpy.ops.wm.path_open(filepath=str(folder))
        elif command == "clear":
            _templates.clear()
        elif command == "refresh":
            if not bpy.app.online_access:
                raise ValueError("Blender 当前禁止联网，不能刷新模板。")
            _templates.refresh()
        elif command == "closing":
            _cloud_revision += 1
            _templates.release_all()
            return {"closed": True}
        elif command != "status":
            raise ValueError("未知存储操作。")
        preferences = read_object(_storage.preferences)
        return {
            "mode": preferences.get("mode", "project"),
            "directory": preferences.get("directory", ""),
            "resolvedDirectory": str(_storage.material_directory(bpy.data.filepath)),
            "cache": _templates.status(),
        }
    except (OSError, ValueError, RuntimeError) as exc:
        return {"error": str(exc)}


def _output_tick() -> float | None:
    if _outputs is None:
        return None
    _outputs.online = bpy.app.online_access
    for identity in list(_outputs.automatic):
        if not _outputs.owns(_outputs.records[identity]):
            _outputs.automatic.discard(identity)
            continue
        status = _outputs.records[identity]["status"]
        if status == "ready":
            try:
                bpy.ops.nexus_comfy.import_output('EXEC_DEFAULT', True, identity=identity)
            except (OSError, ValueError, RuntimeError) as exc:
                _outputs._update(identity, status="import_error", message=str(exc))
            _outputs.automatic.discard(identity)
        elif identity not in _outputs.active and status not in {"submitting", "generating", "downloading"}:
            _outputs.automatic.discard(identity)
    return 1.0 if _outputs.active or _outputs.automatic or _outputs.connection == "connecting" else None


def _watch_outputs() -> None:
    if not bpy.app.timers.is_registered(_output_tick):
        bpy.app.timers.register(_output_tick, first_interval=0.5, persistent=True)


def _output_connect(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    global _cloud_revision
    del context
    if _outputs is None:
        return {"error": "输出服务尚未就绪。"}
    try:
        _outputs.online = bpy.app.online_access
        if isinstance(payload, dict) and payload.get('disconnect') is True:
            _outputs.disconnect_key()
            _cloud_revision += 1
            return {'started': True}
        if not bpy.app.online_access:
            raise ValueError("Blender 当前禁止联网。")
        if isinstance(payload, dict) and payload.get('account') is True:
            auth, outputs = _auth, _outputs
            if auth is None or auth.snapshot()['state']['status'] != 'signed_in':
                raise ValueError('请先登录账号。')
            if not auth.snapshot()['canRun']:
                raise ValueError('请重新登录，授予云端任务运行权限。')
            user = auth.snapshot()['state']
            account = json.dumps([user['userId'], user.get('workspaceId', '')], ensure_ascii=False, separators=(',', ':'))
            def matches():
                snapshot = auth.snapshot()
                state = snapshot['state']
                return snapshot['canRun'] and state.get('userId') == user['userId'] and state.get('workspaceId', '') == user.get('workspaceId', '')
            def token():
                deadline = monotonic() + 30
                while matches() and monotonic() < deadline:
                    value = auth.access_token()
                    if value:
                        return value
                    if outputs.stop.wait(0.25):
                        break
                raise ValueError('账号已变化或授权暂不可用，请重新连接后继续接收。')
            outputs.connect('', account=account, token_provider=token, allowed=matches, automatic=payload.get('automatic') is True)
            if payload.get('automatic') is not True:
                _cloud_revision += 1
            _watch_outputs()
            return {'started': True}
        if not isinstance(payload, dict) or not isinstance(payload.get("key"), str):
            raise ValueError("请填写有效的 API 密钥。")
        _outputs.connect(payload["key"])
        _cloud_revision += 1
        _watch_outputs()
        return {"started": True}
    except (OSError, ValueError, RuntimeError) as exc:
        return {"error": str(exc)}


def _output_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    if _outputs is None or _storage is None or _plugin is None:
        return {"error": "输出服务尚未就绪。"}
    try:
        if not isinstance(payload, dict) or not isinstance(payload.get("resourceId"), str):
            raise ValueError("输出请求无效。")
        attached = context.resource.take(payload["resourceId"])
        request = json.loads(attached.path.read_text(encoding="utf-8"))
        if not isinstance(request, dict):
            raise ValueError("输出请求无效。")
        command = request.get("command", "status")
        new_task = None
        _outputs.online = bpy.app.online_access
        if _outputs.auth_mode == 'account' and _auth is not None:
            with _auth.lock:
                snapshot = _auth.snapshot()
                if command == 'status' and bpy.app.online_access and snapshot['state']['status'] == 'signed_in':
                    try:
                        _auth.access_token()
                    except ValueError:
                        pass
                    snapshot = _auth.snapshot()
            user = snapshot['state']
            account = json.dumps([user.get('userId'), user.get('workspaceId', '')], ensure_ascii=False, separators=(',', ':'))
            if user['status'] != 'signed_in' or not snapshot['canRun'] or account != _outputs.account:
                _outputs.disconnect_account()
        if command in {"start", "follow", "resume", "confirm_download", "cancel"} and not bpy.app.online_access:
            raise ValueError("Blender 当前禁止联网。")
        if command == "start":
            if request.get('account') != _outputs.account:
                raise ValueError('账号已变化，请确认当前账号后再运行。')
            outputs = validate_outputs(request.get("outputs"), allow_empty=True)
            target = capture_target(outputs, _session) if outputs else None
            new_task = _outputs.start(request.get("prompt"), outputs, target, _storage.material_directory(bpy.data.filepath), preview=True, request_id=request.get('requestId'), workflow=request.get('workflow'), sources=request.get('sources'), client_id=request.get('clientId'))
        elif command == 'follow':
            if request.get('account') != _outputs.account:
                raise ValueError('账号已变化，请确认当前账号后接收。')
            new_task = _outputs.follow(request.get('job'), request.get('workflow'), _storage.material_directory(bpy.data.filepath))
        elif command == 'import_existing':
            if request.get('account') != _outputs.account:
                raise ValueError('账号已变化，请确认当前账号后再导入。')
            output = validate_outputs([request.get('output')])[0]
            identity = _outputs.prepare_import(request.get('workflow'), request.get('source'), output, capture_target([output], _session))
            imported = bpy.ops.nexus_comfy.import_output('EXEC_DEFAULT', True, identity=identity)
            if 'FINISHED' not in imported or _outputs.records[identity]['status'] != 'complete':
                raise ValueError(_outputs.records[identity]['message'])
        elif command == 'cancel':
            identity = request.get('id')
            if not isinstance(identity, str):
                raise ValueError('任务编号无效。')
            _outputs.cancel(identity)
        elif command in {"resume", "confirm_download", "confirm_absent"}:
            identity = request.get("id")
            if not isinstance(identity, str):
                raise ValueError("任务编号无效。")
            if command == "confirm_absent":
                _outputs.confirm_absent(identity)
            elif command == "confirm_download":
                _outputs.confirm_download(identity)
            else:
                job = request.get("job")
                _outputs.resume(identity, job=job if isinstance(job, str) and job else None)
        elif command in {"import", "retarget"}:
            identity = request.get("id")
            if not isinstance(identity, str) or identity not in _outputs.records or not _outputs.owns(_outputs.records[identity]):
                raise ValueError("任务编号无效。")
            bpy.ops.nexus_comfy.import_output('EXEC_DEFAULT', True, identity=identity, retarget=command == "retarget")
        elif command != "status":
            raise ValueError("未知输出操作。")
        _outputs.online = bpy.app.online_access
        if command in {"start", "follow", "resume", "confirm_download"}:
            _watch_outputs()
        if _placement is not None and 'placementWorkflow' in request:
            _placement.request({'command': 'context', 'account': _outputs.account, 'workflow': request['placementWorkflow']})
        result = _outputs.editor_snapshot(request['placementWorkflow']) if 'placementWorkflow' in request else _outputs.snapshot()
        if _auth is not None:
            result['auth'] = _auth.snapshot()
        if _placement is not None:
            _placement.decorate(result)
        if new_task is not None:
            result["newTask"] = new_task
    except (OSError, ValueError, RuntimeError, WebOperationError) as exc:
        result = {"error": str(exc)}
    encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    ref = _plugin.bridge().resource.bytes(
        f"output:{uuid4().hex}", data=encoded, mime="application/json", window_key=context.window_key, ttl_seconds=300,
    )
    return {"ref": ref}


def _output_file_resource(task, item, context):
    if not saved_file_valid(item):
        raise FileNotFoundError('结果文件不存在，请先恢复已保存的文件。')
    resources = _plugin.bridge().resource
    mime = item.get('mime', 'application/octet-stream')
    publish = resources.image if mime in {'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/vnd.radiance'} else resources.file
    name = 'result:' + hashlib.sha256(json.dumps([task['id'], item['asset'], item['node'], item['sha256'], mime]).encode()).hexdigest()
    return _reuse_resource(resources, name, publish, path=Path(item['path']), mime=mime, window_key=context.window_key, ttl_seconds=3600)


def _placement_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    try:
        if _placement is None or not isinstance(payload, dict):
            raise ValueError('素材放置服务尚未就绪。')
        if payload.get('command') == 'begin_input':
            if _storage is None:
                raise ValueError('素材存储尚未就绪。')
            attached = context.resource.take(payload.get('resourceId', ''))
            return _placement.request(payload, attachment=attached.path, material_root=_storage.material_directory(bpy.data.filepath))
        return _placement.request(payload)
    except (OSError, ValueError, RuntimeError, WebOperationError) as exc:
        return {'error': str(exc)}


@bpy.app.handlers.persistent
def _placement_load_pre(_unused):
    if _placement is not None:
        _placement.cancel()
        _placement.context = None


def _output_preview(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    try:
        if _outputs is None or _plugin is None or not isinstance(payload, dict) or not all(isinstance(payload.get(key), str) for key in ('id', 'asset', 'node')):
            raise ValueError('结果服务尚未就绪。')
        task = _outputs.records.get(payload.get('id'))
        if task is None or _outputs.account is None or not _outputs.owns(task):
            raise ValueError('请连接生成此结果的原账号。')
        item = next((item for item in task['files'] if item['asset'] == payload.get('asset') and item['node'] == payload.get('node')), None)
        if item is None:
            raise ValueError('结果文件不存在，请先恢复已保存的文件。')
        return {'ref': _output_file_resource(task, item, context)}
    except (OSError, ValueError, WebOperationError) as exc:
        return {'error': str(exc)}


def _auth_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    global _cloud_revision
    del context
    try:
        if _auth is None or not isinstance(payload, dict):
            raise ValueError('账号登录服务尚未就绪。')
        command = payload.get('command')
        if command in {'start', 'cancel', 'logout'}:
            _cloud_revision += 1
            if _placement is not None:
                _placement.cancel()
        if command == 'start':
            _auth.start()
        elif command == 'restore':
            _auth.restore()
        elif command == 'cancel':
            _auth.cancel()
            if _outputs is not None and _auth.snapshot()['state']['status'] != 'signed_in':
                _outputs.disconnect_account()
        elif command == 'logout':
            _auth.sign_out()
            if _outputs is not None:
                _outputs.disconnect_account()
        elif command == 'token':
            workspace = payload.get('workspace')
            if not isinstance(workspace, str) or not workspace or len(workspace) > 256:
                raise ValueError('账号工作区无效。')
            return _auth.token(workspace)
        elif command != 'status':
            raise ValueError('账号登录请求无效。')
        return _auth.snapshot()
    except ValueError as exc:
        return {'error': str(exc)}


def _node_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    if _nodes is None or _auth is None or _plugin is None or not isinstance(payload, dict):
        return {'error': '节点资料服务尚未就绪。'}
    try:
        identity = _resource_identity()
        if identity is None:
            return {'pending': True}
        refresh_id = payload.get('refreshId', '')
        if not isinstance(refresh_id, str) or len(refresh_id) > 128:
            raise ValueError('节点资料请求无效。')
        account, token, _api_key = identity
        state = _nodes.request(account, token, refresh_id=refresh_id)
        path = state.pop('path', None)
        if path is not None:
            state['ref'] = _plugin.bridge().resource.file(
                'nodes:' + uuid4().hex, path=path, mime='application/json', window_key=context.window_key, ttl_seconds=300,
            )
            state['account'] = account
        return state
    except (ValueError, OSError, WebOperationError) as exc:
        return {'error': str(exc)}


def _resource_identity():
    if _auth is None:
        raise ValueError('账号服务尚未就绪。')
    if _outputs is not None and _outputs.auth_mode == 'api':
        if _outputs.connection != 'connected' or _outputs.client is None:
            raise ValueError('API 密钥尚未连接；未自动改用登录账号。请在“设置 → Blender 插件”的“云端连接”中选择连接方式。')
        return _outputs.account, _outputs.client.key, True
    with _auth.lock:
        snapshot = _auth.snapshot()
        if snapshot['pending']:
            return None
        if snapshot['state']['status'] == 'signed_in':
            token = _auth.access_token()
            if token is None:
                return None
            user = snapshot['state']
            account = json.dumps([user['userId'], user.get('workspaceId', '')], ensure_ascii=False, separators=(',', ':'))
            return account, token, False
    raise ValueError('请先登录账号，或在“设置 → Blender 插件”的“云端连接”中连接 API 密钥。')


def _cloud_context():
    global _cloud_signature, _cloud_revision
    identity = _resource_identity()
    if identity is None:
        return None
    account, token, api_key = identity
    signature = (account, api_key, tuple(sorted(granted_scopes(token))) if not api_key else None)
    if signature != _cloud_signature:
        _cloud_signature = signature
        _cloud_revision += 1
        if _resources is not None:
            _resources.invalidate()
    return account, token, api_key, f'{_session}:{_cloud_revision}'


def _execution_socket(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    del context
    try:
        if not bpy.app.online_access or not isinstance(payload, dict):
            raise ValueError('运行进度连接不可用。')
        client_id = payload.get('clientId')
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 128 or not all(c.isascii() and (c.isalnum() or c == '-') for c in client_id):
            raise ValueError('运行进度连接编号无效。')
        identity = _cloud_context()
        if identity is None:
            return {'pending': True}
        account, token, _api_key, _revision = identity
        if payload.get('account') != account:
            raise ValueError('账号已变化，请重新连接运行进度。')
        return {'url': 'wss://cloud.comfy.org/ws?' + urlencode({'clientId': client_id, 'token': token}), 'account': account}
    except ValueError as exc:
        return {'error': str(exc)}


def _cloud_session(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    del payload, context
    try:
        identity = _cloud_context()
        if identity is None:
            return {'pending': True}
        account, token, api_key, revision = identity
        scopes = granted_scopes(token) if not api_key else set()
        return {'account': account, 'revision': revision, 'apiKey': api_key, 'fileWrite': api_key or 'comfy-cloud:files:write' in scopes, 'assetWrite': api_key or 'comfy-cloud:assets:write' in scopes, 'agentAuthorized': not api_key and AGENT_SCOPES.issubset(scopes)}
    except ValueError as exc:
        return {'error': str(exc), 'signedOut': True}


def _cloud_operation(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    try:
        if _operations is None or _plugin is None or not isinstance(payload, dict):
            raise ValueError('云端写入服务尚未就绪。')
        identity = _cloud_context()
        if identity is None:
            return {'pending': True, 'notStarted': True}
        account, token, api_key, revision = identity
        if payload.get('session') != revision:
            return error_result(409, '身份已变化，此操作未继续；请核对云端已有结果。', 'session_changed')
        owner = (revision, context.window_key, account)
        request_id = payload.get('requestId')
        if payload.get('command') == 'status':
            state = _operations.snapshot(request_id, owner)
        else:
            route, method = payload.get('route'), payload.get('method')
            if not api_key:
                required = 'comfy-cloud:assets:write'
                if isinstance(route, str):
                    name = payload.get('name')
                    if route.startswith('/api/upload/') and isinstance(name, str) and Path(name).suffix.lower() in IMAGE_SUFFIXES:
                        required = 'comfy-cloud:files:write'
                    elif route == '/api/queue' or route.startswith(('/api/jobs/', '/api/v2/jobs/')):
                        required = 'comfy-cloud:jobs:write'
                    elif route.startswith('/api/agent/') or route == '/api/workflows':
                        required = AGENT_SCOPES
                    elif route == '/api/global-settings':
                        required = 'comfy-cloud:settings:write'
                if not (required if isinstance(required, frozenset) else {required}).issubset(granted_scopes(token)):
                    return error_result(403, '原登录授权没有此项写入权限，请在头像菜单重新登录并同意新增授权。', 'insufficient_scope')
            attachment = context.resource.take(payload.get('resourceId', ''))
            options = {'api_key': api_key}
            if payload.get('kind') == 'file':
                options.update(attachment=attachment.path, name=payload.get('name'), mime=payload.get('mime'), fields=payload.get('fields'))
            else:
                if attachment.path.stat().st_size > 1024 * 1024:
                    raise ValueError('写入参数过大。')
                options['body'] = json.loads(attachment.path.read_text(encoding='utf-8'))
            state = _operations.start(request_id, owner, route, method, token, **options)
        operation_route = state.pop('route', None)
        data = state.pop('data', None)
        if state.get('status') == 204:
            state['empty'] = True
        elif data is not None:
            state['ref'] = _plugin.bridge().resource.bytes('write:' + uuid4().hex, data=json.dumps(data, ensure_ascii=False).encode(), mime='application/json', window_key=context.window_key, ttl_seconds=300)
        if state.get('status') in {200, 201, 204} and _resources is not None and operation_route and not operation_route.startswith(('/api/agent/', '/api/global-settings', '/api/workflows')):
            _resources.invalidate(operation_route)
        return {**state, 'session': revision}
    except (ValueError, OSError, WebOperationError) as exc:
        return error_result(400, str(exc))


def _cloud_resource_request(payload: WebJSONValue, context: WebBridgeContext) -> WebJSONValue:
    try:
        if _resources is None or _plugin is None or not isinstance(payload, dict):
            raise ValueError('云端资源服务尚未就绪。')
        identity = _cloud_context()
        if identity is None:
            return {'pending': True, 'queued': True}
        account, token, api_key, revision = identity
        if payload.get('session') is not None and payload['session'] != revision:
            return {'error': '身份已变化，请重新读取。', 'status': 409}
        route, media = resource_route(payload.get('route'))
        saved = _outputs.saved_resource(account, route) if media and _outputs is not None else None
        if saved:
            task, item = saved
            try:
                ref = _output_file_resource(task, item, context)
            except FileNotFoundError:
                pass
            else:
                return {'ref': ref, 'status': 200, 'mime': item.get('mime', 'application/octet-stream'), 'account': account, 'session': revision}
        state = _resources.request(account, token, route, api_key=api_key, refresh=payload.get('refresh') is True)
        state.pop('expires', None)
        cache_id = state.pop('cache_id', None)
        data = state.pop('data', None)
        if data is not None:
            resources = _plugin.bridge().resource
            options = {'data': data, 'mime': state['mime'], 'window_key': context.window_key, 'ttl_seconds': 3600}
            name = 'cloud:' + hashlib.sha256(json.dumps([revision, cache_id]).encode()).hexdigest() if cache_id else 'cloud:' + uuid4().hex
            publish = resources.image if state['mime'] in {'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/vnd.radiance'} else resources.bytes
            state['ref'] = _reuse_resource(resources, name, publish, **options) if cache_id else publish(name, **options)
        state['account'] = account
        state['session'] = revision
        return state
    except (ValueError, OSError, WebOperationError) as exc:
        return {'error': str(exc)}


def _close_runtime() -> None:
    global _plugin, _templates, _storage, _outputs, _auth, _nodes, _resources, _operations, _placement, _page_ready
    with ExitStack() as cleanup:
        if _plugin is not None and not _plugin.disposed:
            cleanup.callback(_plugin.dispose)
        for service in (_auth, _nodes, _resources, _operations, _templates, _outputs, _placement):
            if service is not None:
                cleanup.callback(service.close)
        if bpy.app.timers.is_registered(_output_tick):
            cleanup.callback(bpy.app.timers.unregister, _output_tick)
        _plugin = _templates = _storage = _outputs = _auth = _nodes = _resources = _operations = _placement = None
        _page_ready = False


def _get_plugin() -> WebPlugin:
    global _plugin, _templates, _storage, _outputs, _auth, _nodes, _resources, _operations, _placement
    if _plugin is None or _plugin.disposed:
        _close_runtime()
        try:
            data_root, cache_root = storage_roots()
            _storage = UserStorage(data_root)
            _auth = CloudAuth(allowed=lambda: bpy.app.online_access)
            _nodes = NodeCatalog(cache_root / 'nodes', allowed=lambda: bpy.app.online_access)
            _outputs = OutputTasks(data_root, catalog=_nodes)
            _resources = CloudResources(allowed=lambda: bpy.app.online_access)
            _operations = CloudOperations(cache_root / 'uploads', allowed=lambda: bpy.app.online_access)
            _templates = TemplateLibrary(cache_root, _ROOT / "web/template-cache")
            _plugin = bind(PLUGIN_ID, root=_ROOT)
            _placement = Placement(_plugin, _outputs, WINDOW_KEY)
            _plugin.bridge().action("plugin.nexus_comfy.placement", _placement_request, permissions=('nexus_web.action.plugin.call', 'nexus_web.resource.write'))
            _plugin.bridge().action("plugin.nexus_comfy.connection", _connection_status)
            _plugin.bridge().action("plugin.nexus_comfy.auth", _auth_request)
            _plugin.bridge().action("plugin.nexus_comfy.nodes", _node_request)
            _plugin.bridge().action("plugin.nexus_comfy.cloud_resource", _cloud_resource_request)
            _plugin.bridge().action('plugin.nexus_comfy.cloud_session', _cloud_session)
            _plugin.bridge().action('plugin.nexus_comfy.execution_socket', _execution_socket)
            _plugin.bridge().action('plugin.nexus_comfy.cloud_operation', _cloud_operation, permissions=('nexus_web.action.plugin.call', 'nexus_web.resource.write'))
            _plugin.bridge().action("plugin.nexus_comfy.template", _template_request)
            _plugin.bridge().action(
                "plugin.nexus_comfy.storage", _storage_request,
                permissions=("nexus_web.action.plugin.call", "nexus_web.resource.write"),
            )
            _plugin.bridge().action("plugin.nexus_comfy.storage_control", _storage_control)
            _plugin.bridge().action("plugin.nexus_comfy.output_connect", _output_connect)
            _plugin.bridge().action("plugin.nexus_comfy.output_preview", _output_preview)
            _plugin.bridge().action(
                "plugin.nexus_comfy.output", _output_request,
                permissions=("nexus_web.action.plugin.call", "nexus_web.resource.write"),
            )
        except Exception as exc:
            try:
                _close_runtime()
            except Exception as cleanup_error:
                exc.add_note(f"Runtime cleanup failed: {cleanup_error}")
            raise
    return _plugin


class NEXUS_COMFY_OT_import_output(bpy.types.Operator):
    bl_idname = "nexus_comfy.import_output"
    bl_label = "导入 Comfy 云端结果"
    bl_options = {"INTERNAL", "UNDO"}
    __annotations__ = {
        "identity": bpy.props.StringProperty(options={"HIDDEN"}),
        "retarget": bpy.props.BoolProperty(default=False, options={"HIDDEN"}),
    }

    def execute(self, context):
        del context
        if _outputs is None or self.identity not in _outputs.records:
            self.report({"ERROR"}, "找不到输出任务。")
            return {"CANCELLED"}
        before = len(_outputs.records[self.identity]["imported"])
        try:
            import_task(_outputs, self.identity, _session, retarget=self.retarget)
        except (OSError, ValueError, RuntimeError) as exc:
            message = str(exc)
            try:
                _outputs._update(self.identity, status="import_error", message=message)
            except OSError:
                message = "导入记录无法保存。请恢复磁盘可写状态并核对场景；已完成的场景操作可撤销，勿重复导入。"
                _outputs.records[self.identity]["message"] = message
            self.report({"WARNING"}, message)
            return {"FINISHED"} if len(_outputs.records[self.identity]["imported"]) > before else {"CANCELLED"}
        return {"FINISHED"}


class NEXUS_COMFY_OT_open_window(bpy.types.Operator):
    """Open or close the Nexus Comfy workflow editor."""

    bl_idname = "nexus_comfy.open_window"
    bl_label = "Nexus Comfy"
    bl_description = "打开或收起 Nexus Comfy 节点工作流编辑器"

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context.area is not None and context.area.type in {"VIEW_3D", "NODE_EDITOR", "SEQUENCE_EDITOR"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        global _page_ready
        try:
            plugin = _get_plugin()
            if plugin.is_window_hidden(WINDOW_KEY):
                if not plugin.show_window(WINDOW_KEY):
                    raise ValueError('暂时无法恢复窗口，请在支持的编辑器中重试。')
                return {"FINISHED"}
            if _page_ready:
                try:
                    state = plugin.browser(WINDOW_KEY).state()
                    _page_ready = state.status not in {"closed", "error"}
                except WebOperationError as exc:
                    if exc.kind != WebErrorKind.NOT_FOUND:
                        raise
                    _page_ready = False
                if _page_ready:
                    plugin.bridge().event.emit("plugin.nexus_comfy.close_requested", {})
                    return {"FINISHED"}
            closed = plugin.close_window(WINDOW_KEY)
            if not closed.ok:
                detail = closed.message or "Nexus Comfy 窗口关闭失败"
                if closed.hint:
                    detail = f"{detail}（{closed.hint}）"
                self.report({"ERROR"}, detail)
                return {"CANCELLED"}
            if closed.closed:
                return {"FINISHED"}

            spec = web.window(
                web.local_app("web/editor/index.html"),
                title="Nexus Comfy",
                size=web.window_size((1180, 760), minimum=(800, 520), resizable=True),
                placement=web.window_placement("center"),
                transparent=True,
                resource_io=web.resource_io(imports=web.resource_imports(sources=('drop', 'paste_files', 'paste_image'))),
            )
            result = plugin.open_window(WINDOW_KEY, spec)
        except WebOperationError as exc:
            detail = exc.info.message or "Nexus Comfy 窗口操作失败"
            if exc.info.hint:
                detail = f"{detail}（{exc.info.hint}）"
            self.report({"ERROR"}, detail)
            return {"CANCELLED"}
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        if not result.ok:
            detail = result.message or "Nexus Comfy 窗口打开失败"
            if result.hint:
                detail = f"{detail}（{result.hint}）"
            self.report({"ERROR"}, detail)
            return {"CANCELLED"}
        space = context.space_data
        if isinstance(space, bpy.types.SpaceView3D) and space.show_region_ui:
            space.show_region_ui = False
        return {"FINISHED"}


def _draw_header(self: bpy.types.Header, context: bpy.types.Context) -> None:
    if context.area.type != 'VIEW_3D':
        if _plugin is None or _plugin.disposed or not _plugin.is_window_hidden(WINDOW_KEY):
            return
        if context.area.type == 'NODE_EDITOR' and context.space_data.tree_type != 'ShaderNodeTree':
            return
    if _icons is not None:
        self.layout.operator(
            NEXUS_COMFY_OT_open_window.bl_idname,
            text="",
            icon_value=_icons["comfyui"].icon_id,
        )


def register() -> None:
    global _icons
    register_provider()
    _icons = bpy.utils.previews.new()
    _icons.load("comfyui", str(_ROOT / "web" / "comfyui-header.png"), "IMAGE")
    bpy.utils.register_class(NEXUS_COMFY_OT_placement_input)
    bpy.utils.register_class(NEXUS_COMFY_OT_place_result)
    bpy.utils.register_class(NEXUS_COMFY_OT_import_output)
    bpy.utils.register_class(NEXUS_COMFY_OT_open_window)
    bpy.types.VIEW3D_HT_header.append(_draw_header)
    bpy.types.NODE_HT_header.append(_draw_header)
    bpy.types.SEQUENCER_HT_header.append(_draw_header)
    bpy.app.handlers.load_pre.append(_placement_load_pre)


def unregister() -> None:
    global _icons
    try:
        _close_runtime()
    finally:
        bpy.app.handlers.load_pre.remove(_placement_load_pre)
        bpy.types.NODE_HT_header.remove(_draw_header)
        bpy.types.SEQUENCER_HT_header.remove(_draw_header)
        bpy.types.VIEW3D_HT_header.remove(_draw_header)
        bpy.utils.unregister_class(NEXUS_COMFY_OT_open_window)
        bpy.utils.unregister_class(NEXUS_COMFY_OT_import_output)
        bpy.utils.unregister_class(NEXUS_COMFY_OT_place_result)
        bpy.utils.unregister_class(NEXUS_COMFY_OT_placement_input)
        if _icons is not None:
            bpy.utils.previews.remove(_icons)
            _icons = None
        unregister_provider()
