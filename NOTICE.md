# 许可与版权范围

Nexus Comfy 将修改后的 ComfyUI 官方前端、Nexus UI Web 框架及 Blender 适配代码组合为演示插件。组合版本按 **GNU GPL 3.0（GPL-3.0-only）** 分发，完整文本见 [LICENSE](LICENSE)。这不改变各独立组件原有的授权范围。

## 组件

| 内容 | 来源与版权 | 许可 |
| --- | --- | --- |
| Blender 适配及本项目新增代码 | Copyright © 2026 ACGGIT、sunkanwei；保留各文件原有声明 | GPL-3.0-or-later；组合版本使用 GPL 3.0 |
| 修改后的官方前端 | [Comfy-Org/ComfyUI_frontend](https://github.com/Comfy-Org/ComfyUI_frontend)，基于 1.60.0 的固定源码；Comfy Org 与原贡献者 | GPL-3.0-only；独立子包保留各自声明 |
| 内嵌 Nexus UI Web | Copyright © 2026 ACGGIT；固定来源与文件摘要见 [框架来源](legal/framework.json) | Apache-2.0；参见 [框架声明](nexus_web/NOTICE.md) |
| LiteGraph | Copyright © 2013 Javi Agenjo，后续修改者见原项目 | [MIT](ComfyUI_frontend/src/lib/litegraph/LICENSE) |
| 官方工作流模板的随附默认工作流 | Copyright © 2023-present Comfy Org；[上游模板项目](https://github.com/Comfy-Org/workflow_templates) | [MIT](ComfyUI_frontend/public/legal/templates.txt) |
| 其他前端依赖、字体与图标 | 原权利人保留版权；构建时按实际版本生成清单及完整许可 | [网页许可材料](web/editor/legal/) |

官方前端的固定基线为 [5cb2899fc4bc5034513fbafae72b39265c4a213e](https://github.com/Comfy-Org/ComfyUI_frontend/tree/5cb2899fc4bc5034513fbafae72b39265c4a213e)。本项目在 2026 年 10—12 月修改了宿主界面、认证与资源传输、本机保存、云端任务、媒体交互和 Blender 结果导入，并更新了内嵌框架及资源适配器；移除专有 PP Formula 字体并使用 Inter。原有测试、配套素材与组件声明继续保留。本项目不代表上游官方版本。

## 素材与标志

上游随附素材的文件来源及摘要见 [素材清单](legal/media.json)，适用其所属源码目录的许可及独立声明；本项目不主张拥有第三方素材。Inter 使用 SIL Open Font License 1.1，Material Design Icons 字体使用 Apache 2.0，PrimeIcons 使用 MIT。图标集合的完整声明随网页提供。

Comfy、Blender、Nexus UI Web 及其他产品名称、标志和品牌图标用于识别所适配的产品，其商标权和品牌权益属于各自权利人。软件许可不授予商标权，也不表示官方合作、推荐或认可。随附的 Comfy 标志适配图（`web/comfyui-header.png`、`ComfyUI_frontend/public/nexus/comfyui.png`）与含 Blender 标志的放置图标（`ComfyUI_frontend/public/nexus/placement.svg`）中的第三方品牌标志归各自权利人所有，仅作产品识别与导入目标标识，不适用 GPL 代码再授权。

## 对应源码

完整源码包含本项目根目录代码、`ComfyUI_frontend/` 中的可编辑页面与依赖锁、`nexus_web/` 中的框架与原生构建材料、必要的品牌构建输入，以及 `tools/` 中的构建和交付工具。网页的精确依赖版本及许可见 `web/editor/legal/deps.json` 和 `deps.txt`。

分发安装包时，应同时提供同版完整源码存档或明确的固定源码下载地址，不以会移动的开发分支或仅提供压缩网页替代对应源码。内嵌桥接程序保留其原始构建证明；框架来源记录包含核对后的原生输入摘要，不将本次内嵌提交冒写成原始构建提交。构建说明见 [开发说明](docs/开发.md)。

大型运行组件由 Nexus UI Web 单独提供，其项目代码、CEF、Chromium 与其他第三方材料分别适用包内声明；本项目不重新许可这些组件，也不分发云端模型。组件的精确对应源码与公开下载条件需由组件发行者一并提供。

## English

Nexus Comfy is an independent Blender demonstration combining a modified ComfyUI frontend, Nexus UI Web and Blender integration code. The combined distribution is licensed under GPL-3.0-only. Component-specific GPL-3.0-or-later, MIT, Apache-2.0, OFL and other notices remain in force. Preserve this notice, the GPL text, the generated web dependency notices, and all component notices.

The frontend is based on upstream 1.60.0 at the immutable revision linked above, modified during October–December 2026 for the Blender host, authentication, resources, persistence, cloud execution, media import and embedded framework adapters. Complete corresponding source includes editable frontend source and lockfiles, framework/native source and build materials, and the project build tools. Distribute an exact source archive alongside any installer, or provide its fixed download address. Native build proofs retain their actual historical provenance. Trademarks and third-party brand marks (including the Comfy and Blender marks used in integration icons) remain with their respective owners and are not sublicensed under the GPL; no endorsement or affiliation is claimed. Comfy Cloud is a separate service governed by its own terms and fees. The software is provided without warranty as stated in the applicable licenses.
