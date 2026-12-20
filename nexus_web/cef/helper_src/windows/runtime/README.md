# Windows Nexus UI Web Runtime Helper

本目录是 Windows Nexus UI Web CEF runtime 源码。helper 负责 CEF 进程启动、控制协议、browser state、输入转发、WebUI bridge、D3D11 shared texture 复制、frame handoff、宿主租约和诊断输出。

## 目录边界

- `src/app/`:CEF app、browser / renderer process handler、命令行配置解析。
- `src/contract/`:helper 进程级启动配置和缩放几何；公共控制协议、browser state key 和 base64 位于 `../../common/contract/`。这里不得依赖 CEF、Windows API、D3D 或 Vulkan。
- `src/runtime/`:进程级 runtime owner。持有 surface registry、control channel server、event sink、browser state store、host lease、frame handoff 状态和诊断报告。
- `src/surface/`:CEF browser surface、CEF callback adapter、输入派发、browser state tracker、WebUI bridge 脚本和 V8 binding。这里不拥有 D3D/Vulkan 资源,也不直接发布帧描述。
- `src/frame/`:Windows 帧链路。负责 CEF D3D11 shared handle 复制、自有 NT shared handle、共享内存 frame handoff 和帧诊断。
- `src/win/`:UTF-8 / wide 转换、路径、目录和文件写入工具。
- `src/nexus_web_ui_runtime_windows.cpp`: Windows 入口。只保留 `CefExecuteProcess`、`CefInitialize`、message loop、shutdown 和 bootstrap entry。

## 依赖方向

```text
contract
win
frame   -> contract, win
surface -> contract
runtime -> contract, win, surface, frame
app     -> contract, runtime, surface
entry   -> app, contract, win
```

禁止反向依赖:

- `contract/` 不 include CEF、D3D、DXGI、Vulkan 或 `windows.h`。
- `surface/` 不调用 `CreateSharedHandle`、`DuplicateHandle`，也不通过文件路径发布 frame handoff。
- `frame/` 不解析 control command,不管理 CEF browser lifecycle。
- `win/` 不知道 Web protocol、CEF browser、ACK 或 WebUI。
- 入口文件不持有 surface map、browser map、frame handoff 状态或 runtime 状态。

## 行为约束

- 运行组件协议由 `nexus_web/runtime/availability/package/metadata.py` 的 `CURRENT_WEB_PROTOCOL` 与运行包身份卡共同校验。内部 ACK 使用文本格式，WebUI / IME 上行事件与帧描述使用各自的共享内存通道。
- helper 启动只进入持久 control helper 模式；第一个网页 surface 必须由 `create_surface` 控制命令创建。
- 启动参数只承载进程级配置，不承载 url、surface id、browser state、frame channel、frame file、尺寸或透明策略。
- Windows 帧描述的共享内存名称由 helper/native 从 `create_surface` 的 `frame_channel_id` 推导；正式路径不接受 host 提供的 frame path 或 frame key。
- `close_surface` 只关闭目标 surface;最后一个 surface 关闭后,只要控制通道仍有效,helper 继续等待。
- browser state 使用 per-key `CefRequestContext` 和 ref count;surface 的 key 创建后不能变。
- CEF accelerated paint 回调期内只读取原始 shared handle,随后立即复制到 helper 自有 texture。
- D3D11 设备状态由进程级 `WindowsFrameService` 复用,不放进单个 CEF surface；Vulkan 资源只由 Blender 侧原生桥接拥有。
- 宿主退出通过 host lease 和 Windows Job Object 双层兜底;helper 内只关闭自己持有的 handle。

## 构建

首次准备请先完成[基础开发环境](../../../../../docs/zh/质量门禁.md#首次准备开发环境)和[Windows 编译准备](../../../../../docs/zh/运行架构.md#维护者编译准备)，再使用下列构建入口。

构建脚本:

```powershell
nexus_web\build_scripts\windows\Build-NexusWebUIRuntime.ps1
```

脚本需要完整 CEF binary SDK、Python、CMake、Ninja 和 Visual Studio C++ 工具链。Python 默认使用仓库 `.venv`，也可通过 `-Python` 指定解释器。成功后构建脚本会把 helper 安装到指定 install root；本机使用由 `nexus_web/build_scripts/delivery/install_local_runtime.py` 的安装事务写入用户级公共运行组件目录，并更新 `current.json` 指针。

```text
%LOCALAPPDATA%\Nexus UI Web\runtime\packages\windows-x64\v1\...
```

构建用运行检查使用相同控制通道：启动运行组件后发送 `create_surface`，等待 ACK 和帧传递，最后发送 `quit`。
