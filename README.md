# jweaver

> 录下你在 Chrome 里做过的操作，交给 AI 复现、验证，最后变成一份能独立运行的 Playwright RPA 脚本。

**English:** jweaver captures what you do in the Chrome window you already use, saves a timestamped evidence chain (events, per-step screenshots, DOM snapshots, and checkpoints), then helps an AI agent replay and verify the flow before generating a standalone Playwright script. macOS only for now. The command is `jw`; the project and Python package are named `jweaver`.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## 这是什么

jweaver 是一个给 AI agent 用的浏览器录制与回放工具：

命令行命令是 `jw`，项目名和 Python 包名仍是 `jweaver`。

- 它不另开无头浏览器，而是连接你**日常正在用的 Chrome**（独立登录态目录，CDP 端口默认 `9821`）。
- 你在网页上操作时，它可以录下点击（包括页面在鼠标按下时就响应、不再发出 `click` 的点击）、输入、选择、跳转、滚动等全部动作。
- 录制结束后，产出一条完整的证据链：带时间戳的操作日志、每一步的定位信息、每一步的截图（点击类步骤会用红框标出被点元素）和脱敏 DOM 快照，以及关键节点截图。
- AI 读取证据链，逐步复现并自我验证；验证通过后，`jw generate` 生成一份可独立运行的 Playwright（Python）脚本。

## 为什么做

常见的 RPA 录制器要么自己启动一个新浏览器（丢失登录态），要么依赖浏览器扩展（安装和维护成本高）。AI agent 虽然可以通过 CDP 直接操作浏览器，但缺一份「人刚才到底做了什么」的可靠记录。

jweaver 把这两件事接起来：

1. **一个日常 Chrome**：独立 profile + 固定调试端口，AI 随时能接管，不用重新登录。
2. **一次完整录制**：人在前面操作，jweaver 在后面记证据，关键节点由人点一下「关键节点」按钮。
3. **一份可复现的脚本**：AI 先照着证据链跑一遍确认，再生成脚本；脚本里保留随机等待、稳定定位和关键节点断言。

## 3 分钟快速开始（macOS）

前置条件：macOS、Google Chrome、[uv](https://docs.astral.sh/uv/)。Python >= 3.11 由 uv 自动准备。

```bash
git clone https://github.com/ChenX1ao/jweaver.git
cd jweaver
uv sync --extra dev
```

### 1. 启动 jweaver 浏览器

```bash
uv run jw status
uv run jw launch https://example.com
```

`launch` 只做一件事：用独立目录 `~/.jweaver/chrome-profile` 打开 Chrome，并带上 `--remote-debugging-port=9821`。已经在运行就直接复用，不会再开一个。

> 本文的演示输出使用 `--port 9899`，因为作者的 `9821` 被日常 Chrome 占用。你本机按默认 `9821` 使用即可；端口被占用时加 `--port <其他端口>`。

### 2. 开始录制

```bash
uv run jw record start --name demo
```

在 jweaver 打开的 Chrome 窗口里正常操作。右上角有一个「录制中」角标，旁边是「关键节点」按钮：

- 想标记关键节点，直接点网页右上角的「**关键节点**」按钮；它会立刻隐藏角标、截图，并记一个自动编号的节点（「关键节点 1」「关键节点 2」…）。
- 需要给节点起名字时，用命令行：

  ```bash
  uv run jw record checkpoint "提交前检查" --note "订单金额已确认"
  ```

### 3. 停止并查看证据链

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

### 4. 生成并运行 Playwright 脚本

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

## 架构

```text
                 ┌──────────────────────────────────────┐
                 │ 日常 Chrome（独立登录态目录）         │
                 │  --remote-debugging-port=9821        │
                 └───────────────────┬──────────────────┘
                                     │ CDP（仅 127.0.0.1）
          ┌──────────────────────────┼──────────────────────────┐
          │                          │                          │
   jw launch                  jw record                     AI agent
   （纯启动器）               （daemon + 注入 JS）          （Playwright）
                                     │
                        ┌────────────┴────────────┐
                        │ 证据链                  │
                        │ events.jsonl            │
                        │ evidence.jsonl          │
                        │ screenshots/ + dom/     │
                        │ timeline.md / .html     │
                        └────────────┬────────────┘
                                     │
                                jw generate
                                     │
                            generated_script.py
                            （Playwright sync API）
```

几个设计选择：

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
# ============================ 配置 ============================
CDP_ENDPOINT = 'http://127.0.0.1:9899'
BASE_URL = 'https://example.com/'
START_URL = 'https://example.com/'
TIMEOUT_MS = 10_000
HEADLESS = False
WAIT_MIN = 0.1
WAIT_MAX = 0.3
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts" / time.strftime("%Y%m%d_%H%M%S")
SECRET_ENV = {}
# =============================================================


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

- 顶部配置块：`CDP_ENDPOINT`、`BASE_URL`（站点地址，不含查询参数和 `#` 路由，只作参考）、`START_URL`（第 1 步打开的起始页，保留录制时的 `#` 路由）、`TIMEOUT_MS`、`HEADLESS`、随机等待上下限、产物目录、弹窗清单 `DIALOGS`、关键节点清单 `CHECKPOINTS`、需要从环境变量读取的脱敏输入。
- 单页应用靠网址里 `#` 后面那段区分页面：起始页保留它；录制里不紧跟在操作后两秒内的 `#` 路由变化会生成「导航到」步骤，回放时当前地址（含 `#`，去掉查询参数）不一样就打开它；紧跟在点击之后的路由变化交给下面的退路。
- 每一步先 `wait_for_selector`，按优先级尝试定位符：role+name / label / placeholder / test-id / `data-*` / 可见文本 / 稳定 id / CSS / XPath；每个候选取页面上第一个可见的匹配再等它可见，同名但隐藏的元素（菜单模板之类）不会被误等。
- 点击后页面会跳转的步骤先照原样点击；目标在超时时间内找不到时，直接打开录制时跳转后的地址并打印一行说明，步骤上方的注释会写明这个退路。
- 图标按钮会记下它所属的可点击元素，优先用 role+名称、aria-label、title、`data-testid`、稳定 id 定位；只能靠页面位置或临时浮层（tooltip、popover、dropdown、modal 等 class）定位的步骤在脚本里标「⚠ 定位不稳」，并列在 `jw generate` 输出的 `unstable_steps` 里。
- 名字是「图标按钮」或标了「⚠ 定位不稳」的步骤，脚本里步骤上方会写对应的录制截图路径（例如 `screenshots/step_0016_click.png`），回放跑到这一步时也会打印；`jw generate` 输出里的 `unclear_steps` 是步骤编号到截图路径的对应。
- 配置块里的 `CHECKPOINTS` 按顺序记录每个关键节点的网址、标题和最多 8 段关键文字；文字取自该节点之前最近的一份 DOM 快照，优先取这一段操作新出现的，排除日期、时间和数字。
- 列表里的点击会记下所在的条目（`tr`、`li`、`[role=row]` 等），步骤名写成「在「某一行」这一行点击「…」」，定位先限定在这一行里再找文字，不会点到别处的同名文字。
- 每步之间有可配置的随机等待，降低被前端动画或限流影响的概率。
- 关键节点先等 URL 和标题对上（最多 `TIMEOUT_MS`），再尽量等网络空闲（最多 5 秒）后截图核对；任何一步失败都会截图、打印清晰报错并以非零退出。
- 原生弹窗照录制时的选择回放：`DIALOGS` 按顺序记录每个弹窗的类型、内容、确定/取消和 prompt 输入；遇到录制里没有的弹窗会打印类型和内容、截图、取消该弹窗并以非零退出。要改选择就直接改清单。
- 密码等敏感输入不会写进脚本，运行时从 `JWEAVER_INPUT_*` 环境变量读取。

## 给 AI agent 的技能

仓库内置两份面向 AI agent 的操作说明，可以直接安装到 Claude Code / Codex / Agents 的技能目录：

```bash
uv run jw skills install --agent all
```

- `jweaver`：怎么接管日常 Chrome、怎么处理弹窗和新标签页、哪些操作不能替用户做。
- `jweaver-record`：录制 → 解读证据链 → 逐步复现验证 → 生成脚本的完整流程。

## Roadmap

- [ ] Windows 支持（目前 `platform.py` 只实现 macOS，启动器已留出薄平台层）。
- [ ] 更多浏览器/更多语言版本的定位策略。
- [ ] 打包发布到 PyPI，提供 `uv tool install` / `pipx` 安装方式。

## 开发指南

```bash
uv sync --extra dev
uv run pytest
```

需要真实 Chrome 的端到端测试默认跳过；设置环境变量才会跑：

```bash
JWEAVER_E2E=1 JWEAVER_E2E_PORT=9899 uv run pytest tests/test_e2e.py -q -s
```

测试会用临时 profile 和临时目录，结束后自动关闭 Chrome 并清理。`9821` 被占用时用 `JWEAVER_E2E_PORT` 换端口。

## License

[MIT](LICENSE) © 2026 ChenX1ao
