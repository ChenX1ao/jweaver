# jweaver

> 录下你在 Chrome 里做过的操作，交给 AI 复现、验证，最后变成一份能独立运行的 Playwright RPA 脚本。

**English:** jweaver captures what you do in the Chrome window you already use, saves a timestamped evidence chain (events, per-step screenshots, DOM snapshots, and checkpoints), then helps an AI agent generate a standalone Playwright script, replay it, and verify the flow. macOS only for now. The command is `jw`; the project and Python package are named `jweaver`.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## 目录

[这是什么](#这是什么) · [快速开始](#3-分钟快速开始macos) · [为什么做](#为什么做) · [工作流程](#工作流程) · [适用与不适用](#适用与不适用) · [注意事项](#注意事项) · [设计选择](#设计选择) · [配置](#配置) · [生成的脚本长什么样](#生成的脚本长什么样) · [给-AI-agent-的技能](#给-ai-agent-的技能) · [Roadmap](#roadmap) · [开发指南](#开发指南) · [License](#license)

## 这是什么

jweaver 是一个给 AI agent 用的浏览器录制与回放工具：

命令行命令是 `jw`，项目名和 Python 包名仍是 `jweaver`。

- 它不另开无头浏览器，而是连接你**日常正在用的 Chrome**（独立登录态目录，CDP 端口默认 `9821`）。
- 你在网页上操作时，它可以录下点击（包括页面在鼠标按下时就响应、不再发出 `click` 的点击）、输入、选择、跳转、滚动等全部动作。
- 录制结束后，产出一条完整的证据链：带时间戳的操作日志、每一步的定位信息、每一步的截图（点击类步骤会用红框标出被点元素）和脱敏 DOM 快照，以及关键节点截图。
- `jw generate` 先生成一份可独立运行的 Playwright（Python）脚本初稿，AI 再用 `jw replay` 逐步复现、对照截图并修到稳定。

## 3 分钟快速开始（macOS）

前置条件：macOS、Google Chrome、[uv](https://docs.astral.sh/uv/)。Python >= 3.11 由 uv 自动准备。

```bash
git clone https://github.com/ChenX1ao/jweaver.git
cd jweaver
uv sync --extra dev
```

### 1. 把操作说明装给你的 AI（推荐）

```bash
uv run jw skills install --agent all
```

这一步把 jweaver 的操作说明装给你的 AI（Claude Code / Codex / Agents）。装完直接跟你的 AI 说「帮我把这个流程自动化」，它会带着你录（要紧处点网页右上角的「关键节点」按钮）、生成脚本、自动重放验证、修到稳定——AI 接手才是 jweaver 的完整体验。没有本地 AI 也能用命令行手动走完整流程（`jw record` / `jw generate` / `jw replay`），就像下面几步演示的那样。

### 2. 启动 jweaver 浏览器

```bash
uv run jw status
uv run jw launch https://example.com
```

`launch` 只做一件事：用独立目录 `~/.jweaver/chrome-profile` 打开 Chrome，并带上 `--remote-debugging-port=9821`。已经在运行就直接复用，不会再开一个。

> 本文的演示输出使用 `--port 9899`，因为作者的 `9821` 被日常 Chrome 占用。你本机按默认 `9821` 使用即可；端口被占用时加 `--port <其他端口>`。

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

脚本默认连接正在运行的 jweaver 浏览器（`CDP_ENDPOINT`）；把 `CDP_ENDPOINT` 改成空字符串，它会自己启动一个浏览器，此时 `HEADLESS` 才生效。每次运行的截图和失败截图在脚本旁边的 `artifacts/<时间>/`。

### 6. 自动重放并核对

```bash
uv run jw replay <session_dir>
```

没有 `generated_script.py` 时会先生成，然后加载这份脚本，用它自己的步骤函数和辅助函数重放。默认先让 9821 上的 jweaver 浏览器正常退出再重新打开，用第一个标签页打开起始地址；每一步打印编号、业务描述（没有则用步骤名）和页面变化，关键节点核对网址、标题和关键文字（至少六成对上）。动作步骤失败时只自动重试一次：等页面稳定（最多 3 秒网络空闲），把超时放宽到三倍再试；仍失败就立刻停下并出报告。跑完浏览器保持打开，停在最后的页面上；退出码 0 表示所有关键节点通过，否则为 1。

重放时每两步之间随机等 0.5 到 1 秒（第一步之前不等），脚本自带的随机等待在重放时关闭，避免两份等待叠加；目标第一次最多等 4 秒，重试时放宽到三倍，关键节点的网址、标题、关键文字一满足就往下走。报告里带总耗时和每一步的耗时。

总时限默认是录制时长的 5 倍，录制不足 1 分钟按 1 分钟计，从开始重启浏览器算起；超过就停下并照常出报告，写明「超过总时限，停在第几步」和已经花了多久，退出码为 1。`--time-limit <分钟>` 可以覆盖默认值。

> ⚠️ `jw replay` 默认会**关掉 9821 上的 jweaver 浏览器再重开**，那里面没保存的内容会丢。不方便关浏览器时加 `--no-restart`，它会沿用当前浏览器并开一个新标签页重放。

报告写在 `<session_dir>/replay/<时间>/`：`report.md` 给人看，`report.json` 给 AI 读；每个关键节点都并排放着录制截图和这次重放的截图，失败步骤单独列出步骤名、业务描述、报错、重试次数、带红框的录制截图、失败截图和页面快照路径。

## 为什么做

常见的 RPA 录制器要么自己启动一个新浏览器（丢失登录态），要么依赖浏览器扩展（安装和维护成本高）。AI agent 虽然可以通过 CDP 直接操作浏览器，但缺一份「人刚才到底做了什么」的可靠记录。

jweaver 把这两件事接起来：

1. **一个日常 Chrome**：独立 profile + 固定调试端口，AI 随时能接管，不用重新登录。
2. **一次完整录制**：人在前面操作，jweaver 在后面记证据，关键节点由人点一下「关键节点」按钮。
3. **一份可复现的脚本**：AI 先生成脚本初稿，再照着证据链重放确认，最后定稿脚本；脚本里保留随机等待、稳定定位和关键节点断言。

## 工作流程

```mermaid
flowchart TD
    A["① 录制：你在 9821 的 Chrome 里操作一遍<br/>关键处点「关键节点」"] --> B["jweaver 记下证据<br/>每步事件、每步截图（被点元素带红框）<br/>关键节点的网址、标题、关键文字"]
    B --> C["② jw generate<br/>生成 Playwright 脚本初稿<br/>标出定位不稳和看不懂的步骤"]
    C --> D["③ jw replay<br/>关掉浏览器重开<br/>用脚本自己的步骤逐步重放"]
    D --> E{"到关键节点：<br/>网址、标题、关键文字对得上吗？"}
    E -- "对上了，是最后一个" --> Z["完成：脚本可用<br/>以后一条命令就能重放"]
    E -- "对上了：接着下一段" --> D
    E -- "对不上（网址 / 标题 / 关键文字）" --> H
    E -- "某一步动作失败" --> G["等页面稳定后重试一次<br/>（超时放宽到三倍）"]
    G -- "重试成功：继续" --> D
    G -- "重试仍失败" --> H["停下，出报告<br/>哪一步、两边的截图、报错和重试次数<br/>超过总时限（录制时长 5 倍）也同样停下"]
    H --> I["④ AI 读报告、看两边的截图"]
    I -- "自己能改" --> J["先用 jw probe 在当前页面<br/>验证新定位找得到、没被挡住<br/>再改脚本"]
    I -- "看不懂这一步在干什么" --> K["AI 出来问你<br/>带着截图、报错和建议的改法"]
    K --> J
    J --> L["给每一步写业务描述，存进脚本<br/>先给你确认"]
    L -- "改完脚本，重新完整重放" --> D

    classDef you fill:#fdf1dc,stroke:#d97706,color:#3b2a0a
    classDef code fill:#e8effd,stroke:#2563eb,color:#0b2a5b
    classDef ai fill:#f1ecfb,stroke:#7c3aed,color:#2a1356
    classDef ok fill:#e6f5ec,stroke:#15803d,color:#0c3b1c
    classDef bad fill:#fdeaea,stroke:#dc2626,color:#4d0f0f
    class A,K you
    class B,C,D,E,G code
    class I,J,L ai
    class Z ok
    class H bad
```

四步：① 在 9821 的 Chrome 里录一遍；② `jw generate` 生成脚本初稿；③ `jw replay` 重启浏览器、按关键节点核对，失败时重试一次；④ AI 读报告、改脚本，必要时带着截图问你。第 ③ 步会关掉 9821 上的 jweaver 浏览器再重开，里面没保存的内容会丢。

## 适用与不适用

**适合**：网页上稳定的重复流程——填报、巡检、取数、发布这类页面结构不常变的操作。录一遍，以后一条命令重放。

**要靠 AI 接手**：复杂单页应用里定位不稳的步骤（图标按钮、浮层、画布节点），生成脚本会标出来，由 AI 按内置技能说明改成稳定定位后再验证。

**不适合**：需要输验证码或过风控的登录步骤（敏感输入不落盘，运行时才提供）；v0.1 只支持 macOS。

## 注意事项

- **不可逆动作先确认**：`jw replay` 会把录下来的步骤用你真实的登录态再做一遍。流程里有提交、删除、付款、发送、运行任务这类动作时，跑之前先确认；不能执行的，把那一步从脚本末尾的 `STEPS` 清单里去掉。
- **重放会重启浏览器**：`jw replay` 先关掉 9821 上的浏览器再重开（见上文），里面没保存的内容会丢。

## 设计选择

- **连接而不是新开**：录制和回放都通过 `connect_over_cdp` 接管正在运行的 Chrome，沿用登录态。
- **daemon 常驻**：`record start` 后录制进程在后台跑，AI 换回合、换会话都不会打断录制。
- **每步都留证**：截图和 DOM 快照按事件 `seq` 落盘，`timeline` 直接可点开对照。
- **生成脚本用 sync API**：独立脚本不需要事件循环，读起来接近普通 Python，AI 和人都容易改；jweaver 内部的录制 daemon 仍用 async API 处理 CDP。

## 配置

| 配置 | 默认值 | 说明 |
|---|---|---|
| `JWEAVER_HOME` / `--home` | `~/.jweaver` | 数据根目录 |
| `JWEAVER_PORT` / `--port` | `9821` | Chrome 调试端口 |
| `JWEAVER_USER_DATA_DIR` | `~/.jweaver/chrome-profile` | 独立登录态目录 |
| `JWEAVER_CHROME_APP` | `/Applications/Google Chrome.app` | Chrome.app 路径 |
| `~/.jweaver/config.toml` | 无 | 可写 `port`、`user_data_dir`、`chrome_app` |
| 录制输出 | `~/.jweaver/recordings/<session>/` | 证据链 |
| 生成脚本 | `<session>/generated_script.py` | `generate` 的默认输出 |

查看最终生效的配置：

```bash
uv run jw config
```

注意：

- Chrome 136+ 禁止对默认 user-data-dir 开远程调试，所以 jweaver 只用独立目录；指向日常 Chrome 目录会被拒绝。
- 如果 `jw status` 返回 `foreign_browser: true`，说明 `9821` 被另一台 Chrome 占用。jweaver 不会接管它，请换端口或先退出那台浏览器。
- 调试端口只监听 `127.0.0.1`，不要把它转发到公网。

## 生成的脚本长什么样

下面是**真实生成**的片段（录制 `https://example.com/`，点击 “Learn more”，关键节点「打开示例链接」；演示端口为 `9899`，默认是 `9821`）：

```python
CDP_ENDPOINT = 'http://127.0.0.1:9899'
BASE_URL = 'https://example.com/'
START_URL = 'https://example.com/'
TIMEOUT_MS = 10_000
HEADLESS = False
WAIT_MIN = 0.1
WAIT_MAX = 0.3
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts" / time.strftime("%Y%m%d_%H%M%S")
SECRET_ENV = {}
DIALOGS = []
CHECKPOINTS = []
DESCRIPTIONS = {}


def step_02(pages, context):
    # 步骤 2：点击「Learn more」  (seq=14, 17:02:06)
    page = ensure_page(pages, context, 'p1')
    target = wait_for_selector(page, [
        ('role', 'link', 'Learn more'),
        ('text', 'Learn more', ''),
        ('css', 'a[href="https://iana.org/help/example-domains"]', ''),
        ('xpath', '//html/body[1]/a[1]', ''),
    ])
    human_wait(page)
    target.click()


def step_03(pages, context):
    # 步骤 3：关键节点「打开示例链接」  (seq=17, 17:02:07)
    page = ensure_page(pages, context, 'p1')
    checkpoint(page, '打开示例链接',
               expected_url='https://www.iana.org/help/example-domains',
               expected_title='Example Domains')
```

脚本特点：

- 顶部配置块：`CDP_ENDPOINT`、`BASE_URL`（站点地址，不含查询参数和 `#` 路由，只作参考）、`START_URL`（第 1 步打开的起始页，保留录制时的 `#` 路由）、`TIMEOUT_MS`、`HEADLESS`、随机等待上下限、产物目录、弹窗清单 `DIALOGS`、关键节点清单 `CHECKPOINTS`、步骤业务描述 `DESCRIPTIONS`、需要从环境变量读取的脱敏输入。
- 单页应用靠网址里 `#` 后面那段区分页面：起始页保留它；录制里不紧跟在操作后两秒内的 `#` 路由变化会生成「导航到」步骤，回放时当前地址（含 `#`，去掉查询参数）不一样就打开它；紧跟在点击之后的路由变化交给下面的退路。
- 每一步先 `wait_for_selector`，按优先级尝试定位符：role+name / label / placeholder / test-id / `data-*` / 可见文本 / 稳定 id / CSS / XPath；每个候选取页面上第一个可见的匹配再等它可见，同名但隐藏的元素（菜单模板之类）不会被误等。
- 点击后页面会跳转的步骤先照原样点击；目标在超时时间内找不到时，直接打开录制时跳转后的地址并打印一行说明，步骤上方的注释会写明这个退路。
- 图标按钮会记下它所属的可点击元素，优先用 role+名称、aria-label、title、`data-testid`、稳定 id 定位；只能靠页面位置或临时浮层（tooltip、popover、dropdown、modal 等 class）定位的步骤在脚本里标「⚠ 定位不稳」，并列在 `jw generate` 输出的 `unstable_steps` 里。
- 名字是「图标按钮」或标了「⚠ 定位不稳」的步骤，脚本里步骤上方会写对应的录制截图路径（例如 `screenshots/step_0016_click.png`），回放跑到这一步时也会打印；`jw generate` 输出里的 `unclear_steps` 是步骤编号到截图路径的对应。
- 配置块里的 `CHECKPOINTS` 按顺序记录每个关键节点的网址、标题和最多 8 段关键文字；文字优先取自录制时关键节点事件里记下的页面可见文字（`visibleLines`），排除日期时间、纯数字和含 3 位以上数字的行，优先取这一段操作新出现的；旧录制没有 `visibleLines` 时退回该节点之前最近的一份 DOM 快照。
- 列表里的点击会记下所在的条目（`tr`、`li`、`[role=row]` 等），步骤名写成「在「某一行」这一行点击「…」」，定位先限定在这一行里再找文字，不会点到别处的同名文字。
- 每步之间有可配置的随机等待，降低被前端动画或限流影响的概率。
- 关键节点先等 URL 和标题对上（最多 `TIMEOUT_MS`）后截图核对；任何一步失败都会截图、打印清晰报错并以非零退出。
- 原生弹窗照录制时的选择回放：`DIALOGS` 按顺序记录每个弹窗的类型、内容、确定/取消和 prompt 输入；遇到录制里没有的弹窗会打印类型和内容、截图、取消该弹窗并以非零退出。要改选择就直接改清单。
- 密码等敏感输入不会写进脚本，运行时从 `JWEAVER_INPUT_*` 环境变量读取。

## 给 AI agent 的技能

快速开始第 1 步已经装过这份技能，这一节讲技能里到底有什么。

仓库内置一份面向 AI agent 的操作说明，可以直接安装到 Claude Code / Codex / Agents 的技能目录：

```bash
uv run jw skills install --agent all
```

- `jweaver`：录制 → 解读证据链 → 生成脚本初稿 → 自动重放验证 → 按报告修脚本或带截图问用户 → 写业务描述的完整流程；重放通过后把业务描述写进 `DESCRIPTIONS`，并先请用户确认。

接手的 AI 需要能看图（录制截图是判断步骤的依据），也需要执行 `jw` 命令的权限。改定位前先用 `jw probe <定位>` 在当前页面上验证新定位找得到、没被挡住，再改脚本、再跑 `jw replay`。

## Roadmap

- [ ] Windows 支持（目前 `platform.py` 只实现 macOS，launch 已留出薄平台层）。
- [ ] 更多浏览器/更多语言版本的定位策略。
- [ ] 打包发布到 PyPI，提供 `uv tool install` / `pipx` 安装方式。

## 开发指南

```bash
uv sync --extra dev
uv run pytest
```

需要真实 Chrome 的端到端测试默认跳过；设置环境变量才会跑：

```bash
JWEAVER_E2E=1 JWEAVER_E2E_HEADLESS=1 uv run pytest tests/test_e2e.py tests/test_autoreplay_e2e.py
```

`JWEAVER_E2E_HEADLESS=1` 用无头 Chrome、临时 profile 和自动空闲端口，不弹窗口，结束后自动关闭并清理。不加时用有界面的 Chrome，可用 `JWEAVER_E2E_PORT` 指定端口。两种方式都不碰 9821。

## License

[MIT](LICENSE) © 2026 ChenX1ao。安全注意事项见 [SECURITY.md](SECURITY.md)。
