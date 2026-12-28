# jweaver

> 录下在 Chrome 里做过的操作，交给 AI 复现、验证，最后变成一份能独立运行的 Playwright RPA 脚本。

**English:** jweaver captures what you do in the Chrome window you already use, saves a timestamped evidence chain (events, per-step screenshots, DOM snapshots, and checkpoints), then helps an AI agent generate a standalone Playwright script, replay it, and verify the flow. macOS only for now. The command is `jw`; the project and Python package are named `jweaver`.

**名字**：jweaver = **j**ob + **weaver**，任务编织者。每一次点击、输入、跳转，都是一根散落的线；jweaver 把这些零碎的浏览器操作智能编织成一份完整、稳定、可重放的 RPA 脚本：人做一遍，AI 复现验证，之后一条命令随时重放。

**English:** *jweaver* = job + weaver: it weaves scattered browser actions into one stable, replayable RPA script.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## 目录

[这是什么](#这是什么) · [快速开始](#3-分钟快速开始macos) · [为什么做](#为什么做) · [工作流程](#工作流程) · [适用与不适用](#适用与不适用) · [注意事项](#注意事项) · [Roadmap](#roadmap) · [License](#license) · [更多文档](#更多文档)

## 这是什么

jweaver 是一个给 AI agent 用的浏览器录制与回放工具：

命令行命令是 `jw`，项目名和 Python 包名仍是 `jweaver`。

- 它不另开一个新浏览器，直接用**日常在用的 Chrome**，登录态都在，不用重新登录。
- 在网页上操作时，它会录下点击、输入、选择、跳转、滚动等全部动作。
- 录制结束后，产出一份完整的证据链：带时间戳的操作日志、每一步的截图（点击会红框标出点了哪里）、脱敏 DOM 快照，以及关键节点截图。
- `jw generate` 先生成一份可独立运行的 Playwright（Python）脚本初稿，AI 再用 `jw replay` 逐步复现、对照截图并修到稳定。

## 3 分钟快速开始（macOS）

前置条件：macOS、Google Chrome、[uv](https://docs.astral.sh/uv/)。Python >= 3.11 由 uv 自动准备。

### 1. 把这一整段话粘给 AI

快速开始是给 AI 看的：把下面整段话一次粘给 AI（Claude Code / Codex / Agents 等），它会自己 clone、装好环境、装上 jweaver 的操作说明，再带着你走完「录制 → 生成 → 重放验证」整条流水线。你只需要在浏览器里操作、点关键节点、在关键处拍板。

```text
请用 jweaver 帮我把一个网页流程自动化，按下面步骤做：

1. 安装：
   git clone https://github.com/ChenX1ao/jweaver.git
   cd jweaver
   uv sync --extra dev
   uv run jw skills install --agent all
   装好后按 jweaver 技能说明操作，命令一律用 uv run jw ... 的形式执行。

2. 启动浏览器：先 uv run jw status，没运行就 uv run jw launch <网址>；已在运行就直接复用。

3. 录制：我确认开始后运行 uv run jw record start --name <流程名>。我在 jweaver 打开的 Chrome 里正常操作，要紧处会点网页右上角的「关键节点」按钮；我说结束后运行 uv run jw record stop，把 session_dir、事件数和关键节点数告诉我。

4. 解读：先读 session_dir 里的 timeline.md，再向我复述你理解的步骤清单，我确认后再往下。

5. 生成与验证：运行 uv run jw generate <session_dir>；提醒我「重放会先关掉 jweaver 浏览器再重开」，我同意后运行 uv run jw replay <session_dir>，逐个核对关键节点。对不上就读 replay/<时间>/report.md 和两边的截图，能修的自己修好再重放；修不了，或涉及提交、删除、付款、发送这类不可逆动作的，带截图来问我。

6. 定稿：全部通过后，用一句业务语言给每一步写说明，先向我复述，确认后写进脚本的 DESCRIPTIONS。
```

下面几步就是这条流水线的每一环：命令由 AI 替你执行，演示输出照实贴出；没有本地 AI 时，也可以照着自己跑。

### 2. 启动 jweaver 浏览器

```bash
uv run jw status
uv run jw launch https://example.com
```

`launch` 只做一件事：打开一个专给 jweaver 用的 Chrome（有自己的登录态，跟日常 Chrome 互不干扰）。已经在运行就直接复用，不会再开一个。

> 本文的演示输出使用 `--port 9899`，因为作者的 `9821` 被日常 Chrome 占用。本机按默认 `9821` 使用即可；端口被占用时加 `--port <其他端口>`。

### 3. 开始录制

```bash
uv run jw record start --name demo
```

在 jweaver 打开的 Chrome 窗口里正常操作。右上角有一个「录制中」角标，旁边是「关键节点」按钮：

- 想标记关键节点，直接点网页右上角的「**关键节点**」按钮；它会立刻隐藏角标、截图，并记一个自动编号的节点（「关键节点 1」「关键节点 2」…）。
- 需要给节点起名字时，用命令行：

  ```bash
  uv run jw record checkpoint "提交前检查" --note "订单金额已确认"
  ```

### 4. 停止并查看证据链

```bash
uv run jw record stop
```

输出里的 `session_dir` 就是这次录制的证据目录：

```text
~/.jweaver/recordings/20261225_165740_example/
├── events.jsonl          # 带时间戳的操作日志（每行一个 JSON 事件）
├── evidence.jsonl        # 每步截图 / DOM 快照的索引
├── manifest.json         # 会话统计（schema v2）
├── timeline.md           # 人可读的时间线
├── timeline.html         # 带截图缩略图的时间线
├── screenshots/          # 每步截图 + 关键节点截图
└── dom/                  # 每步脱敏 DOM 快照
```

`timeline.md` 长这样（节选自真实录制）：

```markdown
## 关键节点

| # | 时间 | 节点 | 标签页 | 截图 |
|---|---|---|---|---|
| 1 | 00:01 | 打开示例链接 | p1 | [checkpoint_01_打开示例链接_170207.png](screenshots/checkpoint_01_打开示例链接_170207.png) |

## 操作明细

| # | 时间 | 标签页 | 操作 | 详情 | 证据 |
|---|---|---|---|---|---|
| 14 | 00:00 | p1 | 点击 | link「Learn more」 | [截图](screenshots/step_0014_click.png) [DOM](dom/step_0014_click.html) |
| 17 | 00:01 | p1 | 关键节点 | 打开示例链接 — README demo | [截图](screenshots/checkpoint_01_打开示例链接_170207.png) |
```

### 5. 生成并运行 Playwright 脚本

```bash
uv run jw generate <session_dir>
uv run python <session_dir>/generated_script.py
```

真实输出（录制 `https://example.com/`，点击 “Learn more”，再标记关键节点）：

```text
[步骤 1] 打开起始页
[步骤 2] 点击「Learn more」
[步骤 3] 关键节点「打开示例链接」
[关键节点] 打开示例链接 → .../artifacts/20261225_165915/01_打开示例链接.png
完成：3 步，1 个关键节点；证据在 .../artifacts/20261225_165915
```

脚本默认接着用 jweaver 打开的浏览器跑；把脚本顶部的 `CDP_ENDPOINT` 改成空字符串，它会自己另起一个浏览器（此时 `HEADLESS` 生效）。每次运行的截图和失败截图在脚本旁边的 `artifacts/<时间>/`。

### 6. 自动重放并核对

```bash
uv run jw replay <session_dir>
```

没有 `generated_script.py` 时会先生成，然后照这份脚本把流程重放一遍：逐个执行动作，在关键节点停下核对「还是录制时那个页面吗」。关键节点对不上时**不**自动重试，立刻停下出报告，交给 AI 处理。跑完浏览器保持打开，停在最后的页面上；退出码 0 表示所有关键节点通过，否则为 1。

报告写在 `<session_dir>/replay/<时间>/`：`report.md` 给人看，`report.json` 给 AI 读；每个关键节点并排放着录制截图和这次重放的截图，失败步骤单独列出是哪一步、报了什么错、两边的截图。

重放的节奏参数（步骤间等待、超时放宽、总时限、`--time-limit` 覆盖）见[设计选择](docs/design-choices.md)。

> ⚠️ `jw replay` 默认会**先关掉 jweaver 浏览器再重开**（保证每次重放都从同样的起点开始），那里面没保存的内容会丢。不方便关浏览器时加 `--no-restart`，它会沿用当前浏览器并开一个新标签页重放。

## 为什么做

常见的 RPA 录制器要么自己启动一个新浏览器（丢失登录态），要么依赖浏览器扩展（安装和维护成本高）。AI agent 虽然能直接操作浏览器，但缺一份「人刚才到底做了什么」的可靠记录。

jweaver 把这两件事接起来：

1. **一个专用 Chrome**：不另开新浏览器，直接用日常在用的 Chrome（独立登录目录），保住登录态，AI 随时能接管。
2. **一次完整录制**：人在前面操作，jweaver 在后面记证据，关键节点由人点一下「关键节点」按钮。
3. **一份可复现的脚本**：AI 先生成脚本初稿，再照着证据链重放确认，最后定稿脚本；脚本里保留随机等待、稳定定位和关键节点断言。

## 工作流程

```mermaid
flowchart TD
    A["① 用户录一遍流程<br/>要紧处点「关键节点」"] --> B["② AI 生成脚本初稿"]
    B --> C["③ AI 重放验证<br/>逐个核对关键节点"]
    C --> D{"全部对上了吗？"}
    D -- "全过" --> Z["✅ 写好业务说明，交付脚本<br/>以后一条命令随时重放"]
    D -- "对不上" --> E["AI 读报告和两边截图"]
    E --> F{"能自己修好吗？"}
    F -- "能：验证新定位后再改" --> C
    F -- "修不了 / 需用户拍板的<br/>（不可逆动作先问再执行）" --> G["带截图询问用户<br/>回答写进脚本"]
    G --> C

    classDef you fill:#fdf1dc,stroke:#d97706,color:#3b2a0a
    classDef code fill:#e8effd,stroke:#2563eb,color:#0b2a5b
    classDef ai fill:#f1ecfb,stroke:#7c3aed,color:#2a1356
    classDef ok fill:#e6f5ec,stroke:#15803d,color:#0c3b1c
    class A,G you
    class B,C,D,F code
    class E ai
    class Z ok
```

四步：① 用户录一遍流程（要紧处点「关键节点」标记）；② AI 生成脚本初稿；③ AI 重放验证，逐个核对关键节点；④ 对不上时，AI 读报告和截图，能修的自己修好再验，修不了或需用户拍板的（不可逆动作）带截图询问用户，回答写进脚本。全过后写好业务说明、交付脚本，以后一条命令随时重放。重放会先关掉 jweaver 浏览器再重开，里面没保存的内容会丢。

## 适用与不适用

**适合**：网页上稳定的重复流程——填报、巡检、取数、发布这类页面结构不常变的操作。录一遍，以后一条命令重放。

**要靠 AI 接手**：复杂单页应用里定位不稳的步骤（图标按钮、浮层、画布节点），生成脚本会标出来，由 AI 按内置技能说明改成稳定定位后再验证。

**不适合**：需要输验证码或过风控的登录步骤（敏感输入不落盘，运行时才提供）；v0.1 只支持 macOS。

## 注意事项

- **不可逆动作先确认**：`jw replay` 会把录下来的步骤用真实的登录态再做一遍。流程里有提交、删除、付款、发送、运行任务这类动作时，跑之前先确认；不能执行的，把那一步从脚本末尾的 `STEPS` 清单里去掉。
- **重放会重启浏览器**：`jw replay` 先关掉 9821 上的浏览器再重开（见上文），里面没保存的内容会丢。

## Roadmap

- [ ] Windows 支持（目前 `platform.py` 只实现 macOS，launch 已留出薄平台层）。
- [ ] 更多浏览器/更多语言版本的定位策略。
- [ ] 打包发布到 PyPI，提供 `uv tool install` / `pipx` 安装方式。

## 更多文档

- [docs/recording-format.md](docs/recording-format.md) — 录制会话的目录结构与文件格式
- [docs/generated-script.md](docs/generated-script.md) — 生成的脚本长什么样：真实片段与全部脚本特点
- [docs/configuration.md](docs/configuration.md) — 配置项、默认值与注意事项
- [docs/design-choices.md](docs/design-choices.md) — 设计选择与技术理由
- [docs/development.md](docs/development.md) — 开发指南与端到端测试

## License

[MIT](LICENSE) © 2026 ChenX1ao。安全注意事项见 [SECURITY.md](SECURITY.md)。
