<h1 align="center">Nexus Comfy</h1>

<p align="center">Use the ComfyUI web editor inside Blender, run workflows on Comfy Cloud, and place results directly into your scene.</p>

<p align="center">
  <sub>Blender 5.1+ &nbsp;·&nbsp; macOS (Apple Silicon) / Windows x64 &nbsp;·&nbsp; GPL-3.0</sub>
</p>

<p align="center">
  <a href="../README.md">简体中文</a> &nbsp;·&nbsp;
  <a href="使用.md">Usage &amp; Details (中文)</a> &nbsp;·&nbsp;
  <a href="开发.md">Development &amp; Source</a> &nbsp;·&nbsp;
  <a href="../NOTICE.md">Licensing</a> &nbsp;·&nbsp;
  <a href="https://github.com/AIGODLIKE/nexus-comfy-blender/issues">Issues</a>
</p>

**Nexus Comfy** is an independent, open-source Blender 5.1+ extension built on [Nexus UI Web](https://github.com/AIGODLIKE/NexusUIWeb). It embeds an adapted official ComfyUI web editor directly inside Blender—no local compute server or AI model downloads required—so you can run workflows on Comfy Cloud and bring saved outputs straight into your scenes, materials, and video sequences.

## What You Can Do

- **Edit ComfyUI Workflows Inside Blender**: Browse official templates, build node graphs, and save local workflows and drafts in a movable, resizable floating editor without installing local AI models.
- **Cloud Execution with Local Persistence**: Run workflows on Comfy Cloud and save outputs locally; importing or placing saved results never re-runs or re-bills cloud generation.
- **One-Click Import & Viewport Placement**: Bring saved images, 3D models, video, and audio into the 3D Viewport, Shader Editor, or Video Sequencer with full undo/redo support.
- **Account & API Key Support**: Sign in with your Comfy Cloud account via the system browser or connect your own API key in settings.

## Quick Start

1. Download **`nexus_comfy-<version>.zip`** from [GitHub Releases](https://github.com/AIGODLIKE/nexus-comfy-blender/releases) (do not use GitHub's automatic source archive).
2. In Blender 5.1+, go to **Edit → Preferences → Get Extensions → Install from Disk…**, select the ZIP, and enable **Nexus Comfy**.
3. Click the yellow icon in the 3D Viewport header to open the editor. On first launch, follow the prompt to install the shared Nexus UI Web runtime if needed.
4. Connect your own Comfy Cloud account or API key, run a workflow, and use **Output to Blender** or **Place in Blender** to bring results into your project.

> For detailed account/key handling, data storage, OAuth scope notes, and platform verification records, see [Usage &amp; Details](使用.md). To build or package from source, see [Development &amp; Source](开发.md).

## Notes & Licensing

- **Free software, bring your own cloud account**: No shared credentials or free cloud allowance are included; Comfy Cloud charges are governed by Comfy's own terms and plans.
- **Independent community project**: Not an official Comfy or Blender product. Browser sign-in reuses the upstream local-web client flow and does not imply official endorsement.
- **License**: Combined distribution under **GNU GPL 3.0 (`GPL-3.0-only`)**, adapted from ComfyUI_frontend 1.60.0 with embedded Nexus UI Web retaining **Apache-2.0**. See [LICENSE](../LICENSE), [NOTICE.md](../NOTICE.md), [CONTRIBUTING.md](../CONTRIBUTING.md), and [SECURITY.md](../SECURITY.md).
