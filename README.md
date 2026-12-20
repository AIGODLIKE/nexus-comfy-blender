<h1 align="center">Nexus Comfy</h1>

<p align="center">在 Blender 中直接使用 ComfyUI 网页编辑器，通过 Comfy Cloud 生成并把素材放进场景。</p>

<p align="center">
  <sub>Blender 5.1+ &nbsp;·&nbsp; macOS（Apple 芯片） / Windows x64 &nbsp;·&nbsp; GPL-3.0</sub>
</p>

<p align="center">
  <a href="docs/English.md">English</a> &nbsp;·&nbsp;
  <a href="docs/使用.md">安装与使用说明</a> &nbsp;·&nbsp;
  <a href="docs/开发.md">开发与源码</a> &nbsp;·&nbsp;
  <a href="NOTICE.md">许可声明</a> &nbsp;·&nbsp;
  <a href="https://github.com/AIGODLIKE/nexus-comfy-blender/issues">问题反馈</a>
</p>

**Nexus Comfy** 是一个基于 [Nexus UI Web](https://github.com/AIGODLIKE/NexusUIWeb) 打造的开源 Blender 独立扩展。它把适配后的 ComfyUI 官方网页编辑器直接嵌进 Blender 中，免去本机部署算力和大模型的麻烦，直接连 Comfy Cloud 跑工作流，再把保存好的图片、模型、视频和音频放回你的场景、材质或剪辑时间线。

## 能帮你做什么

- **在 Blender 里直接编排 ComfyUI 工作流**：浏览官方模板、编辑节点图、管理本地工作流与草稿，窗口可自由拖动和缩放，不占本机显卡也不装本地大模型。
- **云端生成、结果稳妥存本机**：点击运行即提交至 Comfy Cloud，生成结果自动保存到本机素材目录，与导入动作分离，重复导入或放置不会再次扣费。
- **一键导入与点选放置到场景**：支持把已保存的图片、3D 模型、视频与音频导入或直接点选放到 3D 视图、材质节点树和视频序列时间线，全程支持一步撤销与重做。
- **登录与密钥双接入**：支持在系统浏览器登录自己的 Comfy Cloud 账号，或在设置中改用个人 API 密钥连接。

## 快速开始

1. 前往 [GitHub Releases](https://github.com/AIGODLIKE/nexus-comfy-blender/releases) 下载最新版本的 **`nexus_comfy-<版本>.zip`**（请勿使用 GitHub 自动生成的源码压缩包）。
2. 打开 Blender 5.1+，进入 **编辑 → 偏好设置 → 获取扩展**，点击右上角菜单选择 **从磁盘安装…**，选中 ZIP 并启用 **Nexus Comfy**。
3. 点击 3D 视图顶部的黄色图标打开编辑器；若首次使用提示缺少共享浏览器运行组件，按界面引导一键安装即可。
4. 点击编辑器右上角登录自己的 Comfy Cloud 账号（或填入个人 API 密钥），运行工作流后使用「输出到 Blender」或「放置到 Blender」把结果带进场景。

> 详细账号与密钥区别、数据流向、本地目录、登录接入边界与已验证平台范围见 [安装与使用说明](docs/使用.md)；前端构建与源码打包见 [开发与源码](docs/开发.md)。

## 使用须知与开源协议

- **软件免费，云端费用自理**：本扩展免费开源，不提供共享账号或免费额度，使用 Comfy Cloud 需自备官方账号/密钥并承担官方服务费用。
- **独立开源项目**：本项目并非 Comfy 或 Blender 官方产品；浏览器登录沿用上游本地网页客户端接入方式，不代表已获官方认证或背书。
- **开源许可**：组合分发采用 **GNU GPL 3.0（`GPL-3.0-only`）**，基于 ComfyUI 官方前端 1.60.0 适配，内嵌 Nexus UI Web 保留 **Apache-2.0** 许可，详见 [LICENSE](LICENSE)、[NOTICE.md](NOTICE.md)、[CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。
