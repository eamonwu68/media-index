<div align="center">

<img src="assets/mediaindex-icon-256.png" width="96" alt="MediaIndex icon">

# MediaIndex · 素材索引台

**本地优先的图片素材理解与索引：让 AI 真正看懂你的素材，剪辑时找得到、选得出、调得动。**

[![CI](https://github.com/eamonwu68/media-index/actions/workflows/ci.yml/badge.svg)](https://github.com/eamonwu68/media-index/actions/workflows/ci.yml)
[![Release](https://img.shields.io/badge/release-v0.1.0-c8f56a)](https://github.com/eamonwu68/media-index/releases/tag/v0.1.0)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)](pyproject.toml)

</div>

> **English:** MediaIndex is a local-first image understanding index. It watches
> folders you choose, captions and tags screenshots/photos with a local vision
> model (Qwen3-VL via Ollama), stores the features in SQLite, and exposes them
> to AI assistants through MCP, a JSON CLI and a local HTTP API. Images only in
> v0.1.0; the database already has shot-level time ranges ready for video.

MediaIndex 把散落在文件夹里的截图、照片变成**可被 AI 理解和检索的素材**：

- 只读扫描你指定的文件夹，不改名、不移动、不写回原文件；
- 用本地视觉模型为每张图生成中文描述、七类标签、OCR 关键词和清晰度评分；
- 把结果写进 SQLite 特征库，并带一个本地 Web 控制台；
- 通过 **MCP / CLI / HTTP** 让 AI 助手直接用中文找到“适合做封面的深色界面图”这类素材；
- 支持夜间挂机：单线程批处理、每张落盘、断点续跑、分析时阻止 Windows 休眠。

整个识别过程在本机完成，不需要云 API，也不会上传素材。

## 目录

- [工作方式](#工作方式)
- [快速开始](#快速开始)
- [图形界面](#图形界面)
- [扫描范围与来源](#扫描范围与来源)
- [识别参数](#识别参数)
- [特征库](#特征库)
- [给 AI 调用](#给-ai-调用)
- [挂机、显存与可靠性](#挂机显存与可靠性)
- [隐私与边界](#隐私与边界)
- [开发与测试](#开发与测试)
- [版本与许可](#版本与许可)

## 工作方式

```
 你选择的文件夹（只读）
        │
        ▼
 第 1 步  扫描：扩展名 / 包含排除 / 递归 → SQLite 入队 → 缩略图
        │
        ▼
 第 2 步  视觉理解：Qwen3-VL 4B Instruct（Ollama，本机）
             中文 caption + summary + 7 类标签 + OCR + 质量分
        │
        ▼
 第 3 步  特征库：E:\... 可配置目录 → index.sqlite + thumbs/
        │
        ├── HTTP  http://127.0.0.1:8766/api/...
        ├── CLI   query.py search "…" → JSON
        └── MCP   search_assets / get_asset / list_sources / index_stats
                         │
                         ▼
              剪辑 AI / 任意 MCP 客户端
```

| 层 | 文件 | 说明 |
|---|---|---|
| 入口 | `app.py` | 确保 Ollama 在监听 → 启动后台服务与 worker → 可打开 Edge app 窗口 |
| 服务 | `mediaindex/server.py` | 标准库 HTTP 服务 + API + 静态前端 + 定时扫描 |
| 扫描 | `mediaindex/scanner.py` | 只读遍历、glob 过滤、缩略图、增量入队、missing 标记 |
| 理解 | `mediaindex/analyzer.py` | Ollama 请求、JSON schema、结果规范化、特征写回、显式卸载模型 |
| 队列 | `mediaindex/worker.py` | 单路串行、暂停/继续、断点续跑、防睡眠 |
| 存储 | `mediaindex/db.py` | SQLite schema、来源、搜索、事件、预留给视频的 `shots` |
| 前端 | `static/` | 原生 HTML/CSS/JS，无 CDN、无需 Node |

## 快速开始

### 环境要求

- Python **3.11 / 3.12**（CI 覆盖这两档；3.13 未验证）
- [Ollama](https://ollama.com/) 在监听（默认 `http://127.0.0.1:11434`）
- 推荐 **Qwen3-VL 4B Instruct**：`qwen3-vl:4b-instruct`
  - 需要支持 Qwen3-VL 的较新 Ollama（开发时使用 v0.40.24；老版本如 0.7.1 不认识该模型）
  - 4B Q4 约 3.6 GB 模型显存 + KV；8 GB 显存 / 16 GB 内存可跑，建议一次只做一张
  - 纯 CPU 也能启动，只是慢很多
- 默认是 Windows 体验；`app.py`、API、CLI、MCP 也兼容 macOS / Linux（Windows 启动器、Edge app 窗口、开始菜单脚本是 Windows 专用）

### 安装

```powershell
git clone https://github.com/eamonwu68/media-index.git
cd media-index
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 确保 Ollama 服务已启动后拉取视觉模型
ollama pull qwen3-vl:4b-instruct
```

macOS / Linux：

```bash
git clone https://github.com/eamonwu68/media-index.git
cd media-index
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
ollama pull qwen3-vl:4b-instruct
.venv/bin/python app.py --open
```

### 启动

Windows 下双击 **`start.cmd`**；它会在后台用 `pythonw` 启动服务并打开 Edge 的 app 窗口。`启动素材索引.cmd` 是同一入口的中文名。

也可以手动：

```powershell
.\.venv\Scripts\python.exe app.py --open
# 只启动服务、不开窗口
.\.venv\Scripts\python.exe app.py --no-open
```

- 界面：<http://127.0.0.1:8766>（仅本机 `127.0.0.1`，不对局域网开放）
- 关闭窗口**不会**停止后台服务；重新运行启动器会直接重新打开窗口
- 停止服务：结束监听 8766 端口的 python 进程，或重启电脑

### 可选：开始菜单快捷方式（Windows）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_start_menu.ps1
```

它会在当前用户的「开始菜单 → 程序」里创建带自定义图标的 `MediaIndex` 快捷方式。Windows 不允许脚本自动“固定到开始屏幕”，需要时请右键快捷方式 →「固定到“开始”」。

### 配置（可选）

数据默认写在：

- Windows：`%LOCALAPPDATA%\MediaIndex\`
- macOS / Linux：`$XDG_DATA_HOME/MediaIndex` 或 `~/.local/share/MediaIndex`

想放到别处，可以设置环境变量，或在项目根目录复制 `config.example.json` 为 **`config.local.json`**（已 gitignore）：

```json
{
  "data_dir": "D:/MediaIndex",
  "first_source": "D:/Screenshots"
}
```

环境变量 `MEDIAINDEX_DATA`、`MEDIAINDEX_FIRST_SOURCE`、`MEDIAINDEX_PORT`、`OLLAMA_URL` 优先于本地配置。`first_source` 只用于**首次**建库时自动添加一个默认来源；之后都在界面里管理。

> 从旧版本或自己的机器迁移：把 `config.local.json` 的 `data_dir` 指到原数据目录即可，`sources` 表里的已存来源不受影响。

## 图形界面

| 页面 | 能做什么 |
|---|---|
| **总览** | 已识别 / 队列 / 失败 / 总数；当前文件与用时；GPU 显存、利用率、温度、系统内存、Ollama 状态；最近识别；事件流 |
| **素材库** | 中文搜索（描述 / OCR / 标签 / 文件名）、状态筛选、来源筛选；卡片浏览；点开看大图、七类标签、OCR、质量分、路径、模型与耗时；可单张重新分析 |
| **来源与范围** | 每个来源的路径、扩展名、排除规则、递归与启用状态、上次扫描、各状态数量；添加 / 编辑 / 停用 / 重新扫描 / 移除索引 |
| **参数与模型** | 视觉模型、分析长边、上下文、每类标签上限、自定义整理指令、新素材自动分析、自动增量扫描间隔、重试失败、全部重新识别 |
| **给 AI 调用** | 一键复制 MCP 配置、CLI 命令、HTTP 地址 |

## 扫描范围与来源

「来源与范围」→「添加来源」：

| 字段 | 说明 |
|---|---|
| 名称 / 路径 | 任意存在的文件夹；同一路径只能建一个来源 |
| 类型 | **v0.1.0 仅 `image`**；`.mp4` 等会在扫描日志里记为“跳过视频” |
| 包含子文件夹 | 递归或仅顶层 |
| 包含扩展名 | 逗号/换行分隔的 glob，默认 `*.png, *.jpg, *.jpeg, *.webp, *.bmp` |
| 排除规则 | 可选 glob，例如 `*\temp\*`、`*.bak.png` |
| 启用 | 停用后不扫描、不领取任务，但索引保留 |

- 新来源只加入新增文件的队列，不改动已有索引；同一来源重扫是幂等的。
- 文件大小或 mtime 变化会重新入队；源文件消失会标 `missing`（不删记录、不删旧标签）。
- 移除来源只删除它在数据库里的记录与关联（不删原文件夹）；`thumbs/` 里的旧缩略图可能保留，可手动清理。
- 相同文件出现在两个来源时按路径分别登记（`assets.path` 唯一，所以同一路径不允许重复来源）。

## 识别参数

| 参数 | 默认 | 说明 |
|---|---:|---|
| 视觉模型 | `qwen3-vl:4b-instruct` | 下拉列表取自本机 Ollama 已安装模型 |
| 分析图片长边 | 768 px | 送给模型前等比缩小；越大越清楚也越慢，8 GB 显存推荐 768 |
| 上下文长度 | 4096 | 图片约占 1k tokens；8 GB 显存建议保持 4096 |
| 每类标签上限 | 5 | 7 类各自截断 |
| 温度 | 0.2 | API 可调，界面不暴露 |
| 自定义整理指令 | 视频剪辑导向 | 附在提示词末尾，说明用途偏好 |
| 新素材自动分析 | 开 | 发现新素材后自动入队处理；关掉后需手动点「开始识别」 |
| 自动增量扫描间隔 | 10 分钟 | 0 = 只在启动或手动扫描；自动分析关闭时也会扫描但不会处理 |

**固定标签体系（7 类）**

`subject` 主体 · `scene` 场景 · `composition` 构图与景别 · `lighting_color` 光线与色调 · `style` 风格与类型 · `mood` 情绪与氛围 · `usage` 剪辑用途

`usage` 白名单：`片头`、`开场铺垫`、`主体画面`、`空镜`、`转场`、`封面`、`背景`、`氛围镜头`、`参考素材`。由模型给出建议，最终是否采用由剪辑判断。

每张图的输出：

- `caption`（15–30 字概述）、`summary`（30–70 字描述）
- `tags` 七类短标签
- `ocr_text` 可见关键文字（≤120 字，模型读取，可能有小错字；精确文本以原图为准）
- `quality.score` 1–5 与 `issues`
- `model`、`prompt_version`、`elapsed_ms`、`analyzed_at`

提示词版本是 `img-v2`。修改参数/指令对新任务生效；想让旧图按新设置重做，在参数页点「全部重新识别」（会重新消耗时间，但不动原文件）。

## 特征库

```
<data_dir>/
  index.sqlite          # SQLite（WAL）
  thumbs/<asset_id>.jpg # 720px JPEG 预览
  logs/app.log          # 轮转服务日志
```

| 表 | 内容 |
|---|---|
| `sources` | 名称、路径、types/include/exclude/recursive/enabled、last_scan_at |
| `assets` | 文件元数据、状态、缩略图、识别摘要、模型、耗时、错误 |
| `shots` | 时间区间。图片：一条 `idx=0, start_ms=0, end_ms=0`。**视频以后：每个镜头一条真实时间范围** |
| `tags` / `shot_tags` | 规范化标签与镜头关联，支持按分类精确过滤 |
| `embeddings` | 预留向量表：`owner_type, owner_id, model, dim, vector`（v0.1.0 不写入） |
| `events` | 运行事件与错误 |
| `settings` | 参数（JSON） |

状态机：`pending → processing → done | failed`；文件消失是 `missing`；被中断的 `processing` 在下次启动自动回到 `pending`。每张完成立即提交，重启后从队列继续。

## 给 AI 调用

前提：主程序在运行、端口为 `8766`。

### MCP（stdio）

界面「给 AI 调用」页会显示**你本机真实路径**的配置，可直接复制。通用格式：

```json
{
  "mcpServers": {
    "media-index": {
      "command": "C:\\path\\to\\media-index\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\media-index\\mcp_server.py"]
    }
  }
}
```

| 工具 | 参数 | 返回 |
|---|---|---|
| `search_assets` | `query`、`usage`、`tag`、`source_id`（可选，0=全部）、`limit`（≤50） | `total/count/results[]`：绝对路径、中文描述、七类标签、质量、OCR、缩略图 URL |
| `get_asset` | `asset_id` | 完整记录，含 `shots[]` |
| `list_sources` | — | 来源范围与统计 |
| `index_stats` | — | 计数、队列、扫描、模型就绪 |

MCP 服务只是一个很薄的 stdio 客户端，内部走本机 HTTP API；主程序关闭时工具会返回明确错误。

### CLI（UTF-8 JSON）

```powershell
.\.venv\Scripts\python.exe query.py search "深色 界面 对话"
.\.venv\Scripts\python.exe query.py search --usage 参考素材 --tag 冷色调
.\.venv\Scripts\python.exe query.py search "夜景" --source-id 1 --limit 5
.\.venv\Scripts\python.exe query.py get 1
.\.venv\Scripts\python.exe query.py stats
.\.venv\Scripts\python.exe query.py sources
```

### HTTP

```text
GET /api/overview
GET /api/assets?q=深色%20界面&usage=参考素材&tag=冷色调&status=done&limit=8&source_id=1
GET /api/assets/<id>
GET /api/assets/<id>/thumb
GET /api/sources
GET /api/events?limit=30
GET /api/health
```

- `status`: `done | all | queue | failed | missing`（默认 `done`）
- `q`: 空格分词 AND；匹配 caption / summary / ocr_text / 标签文本 / 文件名
- `usage`、`tag`: 精确过滤

写接口（界面使用，自用可 curl）：`POST /api/scan`、`POST /api/sources`、`PUT/DELETE /api/sources/<id>`、`POST /api/settings`、`POST /api/worker/start|pause`、`POST /api/assets/<id>/reanalyze`、`POST /api/retry-failed`、`POST /api/reanalyze-all`。服务只绑定本机，没有账号系统；不要反代到公网。

## 挂机、显存与可靠性

- **单路串行**：一个 worker，每次只发一张图；适合 8 GB 显存 / 16 GB 内存，不会同时载入多个 VLM。
- **断点续跑**：任务状态在 SQLite，每张完成即事务提交；`processing` 意外残留会在启动时重置为 `pending`。
- **识别时防休眠**：分析期间调用 Windows `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`，空闲时释放标记。
- **显存按需释放**：批次进行时模型保持加载（每次请求续期 `keep_alive=10m`）；**队列清空、用户点暂停、或关闭「新素材自动分析」后，worker 立刻调用 Ollama `keep_alive=0` 卸载模型并释放显存**。`10m` 只是服务崩溃时的兜底上限。下一次有新任务会重新加载（冷启动可能需要几十秒）。
- **关闭窗口 ≠ 关闭后台服务**：界面只是观察窗口，后台继续按设置做每 10 分钟一次的轻量文件名扫描和排队。空闲时不调用模型、不占 GPU。
- **避免打扰正常使用**：开着「新素材自动分析」时，新截图入队后会自动识别（可能在你游戏时短暂加载 GPU）；可在右上角「暂停」，或在「参数与模型」关闭「新素材自动分析」，需要时再手动点「开始识别」；也可把自动扫描间隔设为 0。
- **速度参考**：RTX 3050 8 GB、`qwen3-vl:4b-instruct`、长边 768、ctx 4096，热态约 6–14 秒/张；冷加载会多出几十秒；取决于图片、参数、驱动和系统负载。本仓库不做性能承诺。

## 隐私与边界

- 素材和特征库都在本机；没有遥测、没有云调用、前端不加载外部脚本/字体。
- 原文件夹只读；不在其中写任何 sidecar。
- 特征库会保存中文描述与 OCR 文本，可能包含截图中的敏感内容；请像保护原素材一样保护 `<data_dir>`。
- 生成内容由本地 VLM 产生，可能误标或漏标，尤其是人物身份、文字和来源出处；不要把它当事实，重要用途请人工确认。
- **v0.1.0 只处理图片**。文档和 API 中出现的视频/时间码是已预留的 schema 方向，尚未实现视频 worker、语音转写或向量相似度。

### Roadmap

- 视频：ffmpeg/PySceneDetect 切镜头 → 关键帧 → 同模型标注 → 写入 `shots(start_ms, end_ms)`
- 可选：Whisper 转写、CLIP/SigLIP 图像向量、更低打扰的夜间/空闲调度
- 将本地交互测试改造成可配置的合成 fixture 并公开
- 更完善的标签体系编辑与批量重标策略

欢迎 issue / PR；一个 issue 描述一个场景会很有帮助。

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

公开测试是**离线单元测试**（不调用 GPU、Ollama 或网络）：图片缩放/alpha 处理、模型输出清洗与用途白名单、glob 匹配、扫描 → 模拟分析 → 搜索 → 缺失标记 → 删除来源的 SQLite 闭环。

GitHub Actions 在 Ubuntu / Windows × Python 3.11 / 3.12 上运行字节码检查和上述单元测试。

> 带真实截图的 Playwright 交互测试与 MCP 协议测试需要本机服务 + 实际模型，且可能截到私人素材/路径，因此不在公开仓库内；它们保留在开发者的私有目录中。

## 项目结构

```
media-index/
├─ app.py                      入口 / 启动器（Ollama 检查、HTTP 服务、打开窗口）
├─ mcp_server.py               MCP stdio 服务（4 个工具）
├─ query.py                    JSON CLI
├─ static/                     index.html · style.css · app.js
├─ mediaindex/
│  ├─ config.py                常量、参数默认值、可移植路径
│  ├─ db.py                    SQLite schema 与查询
│  ├─ scanner.py               只读扫描、缩略图、入队
│  ├─ analyzer.py              提示词、JSON schema、写回、卸载
│  ├─ worker.py                单线程队列 / 暂停 / 防睡眠
│  └─ server.py                HTTP API、参数校验、定时扫描
├─ scripts/install_start_menu.ps1
├─ tests/test_core.py          公开离线单元测试
├─ assets/                     应用图标
├─ config.example.json         本地覆盖示例（复制为 config.local.json）
├─ start.cmd                   启动器（中文同义：启动素材索引.cmd）
├─ CHANGELOG.md · LICENSE · README.md
└─ requirements.txt · requirements-dev.txt · pyproject.toml
```

## 版本与许可

- 使用 [Semantic Versioning](https://semver.org/)；当前 `0.1.0`，详情见 [CHANGELOG.md](CHANGELOG.md)。
- 发布以 Git 标签 `vX.Y.Z` 标记，GitHub Releases 记录对应版本的变更。
- 代码以 [MIT License](LICENSE) 发布。

如果 MediaIndex 对你有用，欢迎点 Star ⭐，也欢迎带着你的“素材找不到”场景来提 issue。
