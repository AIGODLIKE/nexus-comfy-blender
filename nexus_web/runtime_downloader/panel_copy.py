"""Bilingual text shared by installation cards and CLI failure results."""

from __future__ import annotations

from typing import Final

_COPY: Final = {
    "title": ("NexusUI Web 运行组件", "NexusUI Web Runtime"),
    "prompt": ("安装运行组件后即可使用此插件。", "Install the runtime to use this add-on."),
    "update_available": (
        "运行组件有新版本。",
        "A runtime update is available.",
    ),
    "update_offline_forced": (
        "Blender 启动时已强制离线。请以联网模式重启后再更新。",
        "Blender was started offline. Restart with online access to update.",
    ),
    "update_source_unavailable": (
        "此更新的下载来源已变更或不可用。",
        "The download source for this update changed or is unavailable.",
    ),
    "install_available": (
        "可安装下载服务提供的兼容组件。",
        "A compatible runtime is available.",
    ),
    "current_version": ("当前版本：{version}", "Installed version: {version}"),
    "target_version": ("可用版本：{version}", "Available version: {version}"),
    "version_unknown": ("未记录", "Not recorded"),
    "update_size": ("下载大小：{size}", "Download size: {size}"),
    "fetch": ("正在获取安装信息…", "Finding a compatible runtime…"),
    "download": ("正在下载运行组件…", "Downloading the runtime…"),
    "paused": ("下载已暂停。", "Download paused."),
    "verify": ("正在校验下载文件…", "Verifying the download…"),
    "extract": ("正在解压运行组件…", "Extracting the runtime…"),
    "install": ("正在完成安装…", "Finishing installation…"),
    "start": ("正在启动运行组件…", "Starting the runtime…"),
    "done": ("运行组件已就绪，插件现在可以使用。", "Runtime installed. The add-on is ready."),
    "offline": (
        "Blender 当前不允许联网，请开启在线访问后重试。",
        "Blender is offline. Go online, then retry.",
    ),
    "offline_forced": (
        "本次被强制离线，请选择本地安装包。",
        "Forced offline. Choose a local package.",
    ),
    "network": ("下载失败，请检查网络后重试。", "Download failed. Check connection and retry."),
    "incompatible": (
        "当前插件与该平台提供的组件不兼容。",
        "The available component is incompatible with this plug-in.",
    ),
    "invalid_manifest": ("组件清单无效，请联系维护者。", "The component manifest is invalid. Contact the maintainer."),
    "no_package": ("没有可用于此电脑的运行组件。", "No compatible runtime is available."),
    "target_changed": ("原先选择的组件已变化，请重新选择。", "The selected component changed. Choose a package again."),
    "legacy_runtime_mismatch": (
        "旧插件需要另一版本的组件。请更新插件，现有组件已保留。",
        "The original plug-in needs a different runtime. Update the plug-in. The installed runtime was kept.",
    ),
    "shared_release_protected": (
        "已保留共享组件。请更新插件，或选择原安装包或更高版本的兼容包。",
        "Shared runtime kept. Update the plug-in or choose the original ZIP or a newer compatible release.",
    ),
    "shared_release_unverified": (
        "无法核实已装共享组件的版本，已保留现有安装。请选择原安装包或联系维护者。",
        "The installed shared runtime version could not be verified. It was kept. Choose the original ZIP or contact the maintainer.",
    ),
    "space": ("磁盘空间不足，请清理空间后重试。", "Not enough disk space. Free space and retry."),
    "invalid_package": (
        "安装包无效，请重新下载或选择其他安装包。",
        "Package invalid. Download or choose another.",
    ),
    "in_use": (
        "请关闭 Web 窗口及其它正在使用\nNexusUI Web 的 Blender。",
        "Close Web windows and other Blender instances\nusing NexusUI Web.",
    ),
    "waiting_for_use": (
        "请关闭 Web 窗口及其它正在使用\nNexusUI Web 的 Blender。",
        "Close Web windows and other Blender instances\nusing NexusUI Web.",
    ),
    "preparing_install": ("正在准备安装…", "Preparing installation…"),
    "install_error": ("安装失败，请重试。", "Installation failed. Please retry."),
    "start_error": ("安装完成，但运行组件未能启动。", "Installed, but the runtime could not start."),
    "frame_confirmation": (
        "验证期间请保持当前区域打开。\n关闭卡片可取消。",
        "Keep this area open during verification.\nClose the card to cancel.",
    ),
    "macos_approval": (
        "若 macOS 拦截，请在系统提示中确认。\n也可在“隐私与安全性”中选择“仍要打开”。\n系统放行后点“重试”。关闭卡片可取消。",
        "If macOS blocked the app, confirm its system prompt or use Open Anyway in Privacy & Security.\nRetry after approval. Close this card to cancel.",
    ),
    "worker": ("后台安装进程意外结束，请重试。", "The background installer stopped unexpectedly. Please retry."),
    "download_action": ("下载并安装", "Download & Install"),
    "pause_action": ("暂停", "Pause"),
    "resume_action": ("继续", "Resume"),
    "local_action": ("本地安装包…", "Local Package…"),
    "retry_action": ("重试", "Retry"),
    "reselect_action": ("重新选择安装包…", "Choose Another Package…"),
    "clear_cache_action": ("清空缓存", "Clear Cache"),
    "update_action": ("下载并更新", "Download & Update"),
    "install_server_action": ("下载并安装", "Download & Install"),
    "later_action": ("稍后", "Later"),
    "access_denied": ("下载服务拒绝访问，请联系管理员。", "The download service refused access."),
    "not_found": ("下载服务上的安装文件暂时不可用。", "The package is unavailable on the server."),
    "range": ("下载服务的分段响应异常，请稍后重试。", "The server returned an invalid download range."),
    "write": ("无法读写安装位置，请检查访问权限。", "Cannot access the installation location."),
    "directory_conflict": ("安装位置有未识别内容，请移出后重试。", "Move unknown contents out, then retry."),
    "transaction_conflict": ("安装状态存在冲突，已停止修改文件。", "Installation state conflicts. No further changes."),
    "cleanup": ("组件文件已就位，但清理尚未完成。", "Runtime files are in place; cleanup is incomplete."),
    "rolled_back": ("新组件未能启动，已恢复原安装状态。", "The new runtime failed; the previous state was restored."),
    "open_location_action": ("打开位置", "Open Location"),
    "details_action": ("复制详情", "Copy Details"),
}
