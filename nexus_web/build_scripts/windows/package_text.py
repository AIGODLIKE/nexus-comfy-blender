"""Windows test and unsigned distribution package text helpers."""

from __future__ import annotations

from pathlib import Path

from nexus_web.identity.runtime import BLENDER_EXTENSION_ID, PRODUCT_NAME, WINDOWS_RUNTIME_DIR_NAME
from nexus_web.runtime.availability.package.metadata import CURRENT_WEB_PROTOCOL
from nexus_web.runtime.availability.package.windows import (
    WINDOWS_RUNTIME_HASH_CHECK_ENTRIES,
    WINDOWS_RUNTIME_REQUIRED_ENTRIES,
    current_windows_bridge_abi,
    expected_windows_runtime_identity,
)

from .._shared.standalone_notes import STANDALONE_INSTALL_NOTES
from .._shared.template_source import load_template, render_template

_TEMPLATE_ROOT = Path(__file__).with_name("templates")


def windows_readme_text(*, version: str, distribution: bool = False) -> str:
    if distribution:
        return f"""# Nexus UI Web Windows 无证书运行包

内容：

- `{WINDOWS_RUNTIME_DIR_NAME}` 是 Windows 公共运行包。
- `安装运行包.bat` 负责校验并安装运行包。
- 本目录不包含仓库内部验收扩展；框架源码和实际插件由发布者另行提供。

使用顺序：

1. 双击 `安装运行包.bat`，或在命令行运行它。
2. 安装发布者提供的实际 Blender 插件，并完全重启 Blender。

授权与安装边界：

- 运行包会安装到当前用户的公共 `{PRODUCT_NAME}` 目录。
- {STANDALONE_INSTALL_NOTES}
- 本项目不要求购买 Windows 代码签名证书；系统可能把新下载的文件标记为未知程序。
- 只有在确认文件来源可信且系统允许继续时，才按系统提示手动运行。
- 启用了严格应用控制或受单位管理的电脑可能禁止运行无签名程序，安装脚本不会绕过该限制。
"""

    return f"""# Nexus UI Web Windows 内部测试包

内容：

- `{BLENDER_EXTENSION_ID}-{version}.zip` 是 Blender 扩展安装包。
- `{WINDOWS_RUNTIME_DIR_NAME}` 是本包自带的 Windows 运行包。
- `安装运行包.bat` 只安装运行包，不安装插件、不选择 Blender 版本。

使用顺序：

1. 双击 `安装运行包.bat`，或在命令行运行它。
2. 在目标 Blender 里手动安装 `{BLENDER_EXTENSION_ID}-{version}.zip`。

授权与安装边界：

- 运行包会安装到当前用户的公共 `{PRODUCT_NAME}` 目录。
- {STANDALONE_INSTALL_NOTES}
- 本项目不要求购买 Windows 代码签名证书；系统可能把新下载的文件标记为未知程序。
- 只有在确认文件来源可信且系统允许继续时，才按系统提示手动运行。
- 启用了严格应用控制或受单位管理的电脑可能禁止运行无签名程序，安装脚本不会绕过该限制。
- 这是内部测试包；必须在真实 Windows 和 Blender 中验收后才能作为发行候选。
"""


def windows_install_bat_text() -> str:
    expected_identity = expected_windows_runtime_identity()
    powershell_source = render_template(
        load_template(_TEMPLATE_ROOT, _WINDOWS_INSTALLER_POWERSHELL_TEMPLATE_NAME),
        {
            "__RELEASE_GUARD__": load_template(_TEMPLATE_ROOT, "release_guard.ps1").rstrip(),
            "__EXPECTED_PROTOCOL__": str(CURRENT_WEB_PROTOCOL),
            "__EXPECTED_BRIDGE_ABI__": str(current_windows_bridge_abi()),
            "__EXPECTED_CEF_VERSION__": _powershell_single_quoted_text(expected_identity.cef_version),
            "__EXPECTED_CHROMIUM_VERSION__": _powershell_single_quoted_text(expected_identity.chromium_version),
            "__REQUIRED_ENTRIES__": _powershell_single_quoted_list(WINDOWS_RUNTIME_REQUIRED_ENTRIES),
            "__HASH_CHECK_ENTRIES__": _powershell_single_quoted_list(WINDOWS_RUNTIME_HASH_CHECK_ENTRIES),
        },
    )
    return render_template(
        load_template(_TEMPLATE_ROOT, _WINDOWS_INSTALL_BAT_TEMPLATE_NAME).removesuffix("\n"),
        {"__POWERSHELL_INSTALLER_SOURCE__": powershell_source},
    )


def _powershell_single_quoted_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _powershell_single_quoted_list(values: tuple[str, ...]) -> str:
    if not values:
        return "@()"
    return "@(" + ", ".join(_powershell_single_quoted_text(value) for value in values) + ")"


_WINDOWS_INSTALL_BAT_TEMPLATE_NAME = "runtime_installer.bat"
_WINDOWS_INSTALLER_POWERSHELL_TEMPLATE_NAME = "runtime_installer.ps1"


__all__ = ["windows_install_bat_text", "windows_readme_text"]
