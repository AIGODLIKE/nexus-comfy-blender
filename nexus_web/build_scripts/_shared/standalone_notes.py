"""Shared recovery instructions for standalone offline kits."""

STANDALONE_INSTALL_NOTES = (
    "安装脚本先将运行包复制到 `staging`，移入 `versions`，再写入 `current.json`。"
    "首次安装在写入指针前中断时，可重新运行同一离线包。"
    "脚本核对残留组件与原包的内容，遇到无法识别的文件会停止并保留现场。"
    "安装成功后会清理旧版本。替换已激活的有发行号组件需要更高版本。"
    "若 Blender 保存了原 ZIP 的安装记录，可在 Blender 中用原 ZIP 修复同版本。"
    "通过独立脚本完成安装的组件需要同版本修复时，请联系维护者。"
)
