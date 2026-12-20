"""macOS test and unsigned distribution package text helpers."""

from __future__ import annotations

from pathlib import Path

from nexus_web.identity.runtime import (
    BLENDER_EXTENSION_ID,
    MACOS_RUNTIME_APP_NAME,
    MACOS_RUNTIME_ICON_FILE_NAME,
    PRODUCT_NAME,
)
from nexus_web.runtime.availability.package import usage_probe
from nexus_web.runtime.availability.package.macos import (
    MACOS_RUNTIME_HASH_CHECK_ENTRIES,
    MACOS_RUNTIME_IDENTITY_RELATIVE_PATH,
    MACOS_RUNTIME_REQUIRED_ENTRIES,
    current_macos_bridge_abi,
    expected_macos_runtime_identity,
)
from nexus_web.runtime.availability.package.metadata import CURRENT_WEB_PROTOCOL

from .._shared.standalone_notes import STANDALONE_INSTALL_NOTES
from .._shared.template_source import load_template, render_template

_TEMPLATE_ROOT = Path(__file__).with_name("templates")


def macos_readme_text(*, version: str, distribution: bool = False) -> str:
    if distribution:
        return f"""# Nexus UI Web Mac 无证书运行包

内容：

- `{MACOS_RUNTIME_APP_NAME}` 是 Mac 公共运行包。
- `安装运行包.command` 负责校验并安装运行包。
- 本目录不包含仓库内部验收扩展；框架源码和实际插件由发布者另行提供。

使用顺序：

1. 双击 `安装运行包.command`。如果系统拦截，先尝试打开一次，再进入“系统设置 → 隐私与安全性”，点击“仍要打开”，输入本机登录密码。
2. 安装发布者提供的实际 Blender 插件，并完全重启 Blender。
3. 在插件里打开 Web 窗口。如果后台程序再次被系统拦截，按上一步进入“隐私与安全性”手动允许，再重启 Blender。

授权与安装边界：

- 运行包会安装到当前用户的公共 `{PRODUCT_NAME}` 目录。
- {STANDALONE_INSTALL_NOTES}
- 运行包使用本地临时签名并经过严格完整性检查，不使用付费苹果开发者身份，也不做苹果公证。
- 安装脚本不会删除系统下载隔离标记，不会修改系统安全设置，也不会代替用户授权。
- 只有在确认文件来源可信时才应手动允许；受单位管理的 Mac 可能禁止放行。
"""

    return f"""# Nexus UI Web Mac 内部测试包

内容：

- `{BLENDER_EXTENSION_ID}-{version}.zip` 是 Blender 扩展安装包。
- `{MACOS_RUNTIME_APP_NAME}` 是本包自带的 Mac 运行包。
- `安装运行包.command` 只安装运行包，不安装插件、不选择 Blender 版本。

使用顺序：

1. 双击 `安装运行包.command`。如果系统拦截，先尝试打开一次，再进入“系统设置 → 隐私与安全性”，点击“仍要打开”，输入本机登录密码。
2. 在目标 Blender 里手动安装 `{BLENDER_EXTENSION_ID}-{version}.zip`，然后完全重启 Blender。
3. 在 Web 面板打开任意窗口。如果后台程序再次被系统拦截，按上一步进入“隐私与安全性”手动允许，再重启 Blender。

授权与安装边界：

- 运行包会安装到当前用户的公共 `{PRODUCT_NAME}` 目录。
- {STANDALONE_INSTALL_NOTES}
- 运行包使用本地临时签名并经过严格完整性检查，不使用付费苹果开发者身份，也不做苹果公证。
- 安装脚本不会删除系统下载隔离标记，不会修改系统安全设置，也不会代替用户授权。
- 只有在确认文件来源可信时才应手动允许；受单位管理的 Mac 可能禁止放行。
- 这是内部测试包；通过同样的手动授权流程验收后，才能作为发行候选。
"""


def macos_install_command_text() -> str:
    expected_identity = expected_macos_runtime_identity()
    identity_relative_path = "/".join(MACOS_RUNTIME_IDENTITY_RELATIVE_PATH)
    probe_source = Path(usage_probe.__file__)
    python_source = render_template(
        load_template(_TEMPLATE_ROOT, _MACOS_INSTALLER_PYTHON_TEMPLATE_NAME),
        {
            "__USAGE_PROBES__": load_template(probe_source.parent, probe_source.name).rstrip(),
            "__EXPECTED_PROTOCOL__": str(CURRENT_WEB_PROTOCOL),
            "__EXPECTED_BRIDGE_ABI__": str(current_macos_bridge_abi()),
            "__EXPECTED_CEF_VERSION__": repr(expected_identity.cef_version),
            "__EXPECTED_CHROMIUM_VERSION__": repr(expected_identity.chromium_version),
            "__EXPECTED_ICON_FILE_NAME__": repr(MACOS_RUNTIME_ICON_FILE_NAME),
            "__IDENTITY_RELATIVE_PATH__": repr(identity_relative_path),
            "__REQUIRED_ENTRIES__": repr(MACOS_RUNTIME_REQUIRED_ENTRIES),
            "__HASH_CHECK_ENTRIES__": repr(MACOS_RUNTIME_HASH_CHECK_ENTRIES),
        },
    )
    return render_template(
        load_template(_TEMPLATE_ROOT, _MACOS_INSTALL_COMMAND_TEMPLATE_NAME),
        {"__PYTHON_INSTALLER_SOURCE__": python_source.removesuffix("\n")},
    )


_MACOS_INSTALL_COMMAND_TEMPLATE_NAME = "runtime_installer.command"
_MACOS_INSTALLER_PYTHON_TEMPLATE_NAME = "runtime_installer.py.in"


__all__ = ["macos_install_command_text", "macos_readme_text"]
