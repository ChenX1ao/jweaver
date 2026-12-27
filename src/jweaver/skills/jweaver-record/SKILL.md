---
name: jweaver-record
description: 录制用户在 Chrome 里的网页操作并生成证据链，再由 AI 逐步复现、自我验证，
  生成灵活稳定的 Playwright RPA 脚本。触发场景：录制、record、RPA 录制、录制操作、
  操作序列、关键节点、证据链、时间线、复现、replay、自动复现、验证流程、
  生成 RPA 脚本、把这个流程自动化、jw record、jw generate。
---

# jweaver-record — 录制 → 解读 → 复现验证 → 生成 RPA 脚本

一条流水线：**人做一遍（你打关键节点）→ 你读懂证据链 → 你逐步复现并对截图 → 交付稳定的 Playwright 脚本**。
浏览器准备与接管规则见 `jweaver` 技能，这里只讲录制流水线。

## 阶段 1 · 录制（人在操作，你记关键节点）

1. 前置：`jw status`，没运行就 `jw launch`。
2. 用户说开始：`jw record start --name <流程名>`。
3. 用户操作过程中，每到关键节点（用户说「记一下」，或你判断到了里程碑），有两种方式：

   - 直接点网页右上角「关键节点」按钮。它会隐藏角标、截图，并记一个自动编号的节点（「关键节点 1」「关键节点 2」…）。
   - 需要有名字的节点时，用命令行：

     ```bash
     jw record checkpoint "<节点名>" --note "<备注>"
     ```

     默认截「用户最近操作的标签页」；`jw record status` 的 `active_page` 可确认，`--page p2` 可指定。
     返回「页面有弹窗在等待回应」→ 请用户先处理浏览器里的弹窗，再重试。
4. 用户说结束：`jw record stop` → 返回 `session_dir`、事件数、关键节点数、时间线路径。

点击类事件（click、contextmenu，含按下后补记的点击）的每步截图会用红框标出被点的元素；输入、改动和关键节点截图不画框。

录制跑在独立进程里，**跨回合常驻**：你这一回合退出它也在录。新回合先 `jw record status` 确认状态。
中途浏览器被关掉，录制会自动收尾，已有内容都在。

## 阶段 2 · 解读产出

产物都在 `session_dir` 里：

| 文件 | 用途 |
|---|---|
| `timeline.md` / `timeline.html` | 时间线：先读它建立全局（几个标签页、哪些关键节点、每步证据链接） |
| `events.jsonl` | 每行一个事件，需要细节时再读（字段说明见仓库 `docs/recording-format.md`） |
| `evidence.jsonl` | 每步截图 / DOM 快照的索引，按 `seq` 对应事件 |
| `screenshots/` | 每步截图 + 关键节点截图 |
| `dom/` | 每步脱敏 DOM 快照 |
| `manifest.json` | 统计信息（schema v2，不含文件指纹） |
| `generated_script.py` | `jw generate` 生成的独立脚本（生成后才有） |

读 `events.jsonl` 的要点：

- `locators`：已按稳定程度排好的 Playwright 定位建议，优先用第 1 条。
- `value` + `masked: true`：密码已打码。脚本里用环境变量或运行时向用户索取。
- `trusted: false`：网页脚本自己改的值（如日期控件回填），复现时要靠「选日期」这个动作得到它。
- `pointer: true`：浏览器没有发出 `click`，这条点击是 `pointerdown` + `pointerup` 之后补记的；复现时按普通点击处理。
- `frame`：操作发生在内嵌框架里，复现时先 `page.frame(url=...)` / `page.frame_locator(...)`。
- `page`：标签页编号；换了编号说明用户切到了另一个标签页。

读完先向用户复述「我理解的步骤清单」，确认后再动手复现。

## 阶段 3 · 生成脚本并验证

```bash
jw generate <session_dir>
```

- 默认输出 `<session_dir>/generated_script.py`，默认连接 `http://127.0.0.1:9821` 上正在运行的 jweaver 浏览器。
- 可覆盖：`--base-url`、`--cdp-endpoint`、`--wait-min`、`--wait-max`、`--headless`、`-o`。
- 先打开脚本看顶部配置块：`START_URL`（第 1 步打开的起始页，单页应用的 `#` 路由要保留）、`BASE_URL`（站点地址，只作参考）、`TIMEOUT_MS` 是否够、随机等待范围、`DIALOGS` 弹窗清单、`SECRET_ENV` 需要哪些环境变量。
- 生成的脚本对每个定位候选都取页面上第一个可见的匹配再等它可见，同名但隐藏的元素（菜单模板之类）不会被误等。
- `jw generate` 输出里的 `unstable_steps` 列出了只能靠页面位置（XPath 或不稳定的 class）或临时浮层（tooltip、popover、dropdown、modal 等 class）查找的步骤编号，有文字、占位提示、role、label、title、testid、data-* 或稳定 id/class 可用的步骤不在其中，脚本里这些步骤上方有一行「⚠ 定位不稳」；回放前优先把它们换成稳定定位（role+名称、aria-label、title、`data-testid`、稳定的 id），再跑。
- 名字是「图标按钮」或标了「⚠ 定位不稳」的步骤，脚本里步骤上方会写对应的录制截图路径（例如 `screenshots/step_0016_click.png`），回放跑到这一步时也会打印；`jw generate` 输出里的 `unclear_steps` 是步骤编号到截图路径的对应，旧录制没有对应截图时为空。
- 配置块里的 `CHECKPOINTS` 按顺序记录每个关键节点的 `label`、`url`、`title` 和 `texts`：`texts` 优先取自录制时关键节点事件里记下的页面可见文字 `visibleLines`（每行 2–40 字、最多 80 行），排除日期时间、纯数字和含 3 位以上数字的行，优先取这一段操作新出现的；旧录制没有 `visibleLines` 时退回该节点之前最近的一份 DOM 快照。
- 列表里的点击会记下所在的条目（`tr`、`li`、`[role=row]` 等）：步骤名是「在「某一行」这一行点击「…」」，定位先限定在这一行里再找文字，所以同名文字不会点错行。
- 点击后页面跳转的步骤先照原样点击；目标在超时时间内找不到时，直接打开录制时跳转后的地址（含 `#` 路由）并打印一行说明，步骤上方的注释会写明这个退路。
- 录制里不紧跟在操作后两秒内的跳转（含单页应用的 `#` 路由变化）生成「导航到」步骤，回放时当前地址（含 `#`，去掉查询参数）不一样就打开它。
- 运行：`python <session_dir>/generated_script.py`。每一步会打印「步骤 N」；关键节点先等 URL/标题对上（最多 `TIMEOUT_MS`），再尽量等网络空闲（最多 5 秒）后截图核对；失败会截图并以非零退出。
- 弹窗照录制时的选择回放：`DIALOGS` 按顺序记录每个弹窗的类型、内容、确定/取消和 prompt 输入；遇到录制里没有的弹窗会打印类型和内容、截图、取消该弹窗并以非零退出。要改选择就直接改 `DIALOGS`。
- 把 `CDP_ENDPOINT` 改成空字符串，脚本会自己启动浏览器（此时 `HEADLESS` 才生效）。

### 自动重放并核对

```bash
jw replay <session_dir>
```

- 没有 `generated_script.py` 时先生成；加载这份脚本，用它自己的步骤函数和辅助函数重放。
- 默认不插入随机等待，目标第一次最多等 4 秒（修法里放宽到三倍），关键节点的网址、标题、关键文字一满足就往下走；需要拟人节奏时加 `--human-wait`，脚本给人或 AI 以后重放时的默认值不变。
- 默认先让 9821 上的 jweaver 浏览器正常退出（保存会话状态的那种退出），等它完全退出后重新启动并等就绪；用浏览器的第一个标签页打开起始地址。`--no-restart` 不重启，直接开一个新标签页。
- 关键节点核对网址、标题和关键文字：配置块里这个节点的文字至少六成出现在页面可见文字里才算通过；一段关键文字都没有时记为「没有可核对的关键文字」，不算通过。关键节点对不上就停，不往下走。
- 动作步骤失败时依次试：等页面稳定（最多 5 秒网络空闲）并把超时放宽到三倍重试一次；回到上一个对得上的关键节点、等它的关键文字对上再重试一次；跳过这一步，下一个关键节点通过才算成立，每两个关键节点之间最多跳过一步。
- 每步打印编号、业务描述和页面变化（网址变化、新标签页、弹窗）；跑完浏览器保持打开。报告在 `<session_dir>/replay/<时间>/`（`report.md` + `report.json`），带总耗时和每步耗时；退出码 0 表示全部关键节点通过，否则为 1。
- 总时限默认是录制时长的 5 倍，录制不足 1 分钟按 1 分钟计，从开始重启浏览器算起；超过就停下并照常出报告，写明「超过总时限，停在第几步」和已经花了多久，退出码为 1。`--time-limit <分钟>` 可以覆盖默认值。

> `jw replay` 会关掉 9821 上的 jweaver 浏览器再重开，里面没保存的内容会丢；不方便关浏览器时用 `--no-restart`。

需要手动逐步复现、或者要在不可逆动作前加确认闸门时，用工具箱 `jweaver.replay.Replay`：

```python
"""复现：<流程名>。运行：python replay_<流程名>.py"""
from jweaver.replay import Replay

USERNAME = "..."   # 账号、日期、文件路径等参数写在最上面

with Replay() as r:                       # 接管 9821 上的 jweaver 浏览器
    page = r.new_page()
    page.goto("https://example.com/login")
    page.get_by_label("用户名").fill(USERNAME)
    page.get_by_label("密码").fill(input("密码："))
    r.human_wait(page)                    # 随机等待，给页面喘息时间
    page.get_by_role("button", name="登录").click()
    page.get_by_role("heading", name="工作台").wait_for()
    r.checkpoint(page, "已登录")          # 截图留证，和录制时的关键节点对照
    ...
    r.confirm("即将提交订单，继续吗？")    # 确认点：不可逆动作前必须停下来
    page.get_by_role("button", name="提交").click()
    r.checkpoint(page, "提交成功")
```

`Replay` 交给你的页面和本次会话新开的页面都自带「不代答」的弹窗监听器，弹窗出现时会打印一行提醒；想自己处理用 `page.expect_event("dialog")`。`r.checkpoint` 截图前会尽量等网络空闲（最多 5 秒）。

规则：

1. **一步一步来**：先跑到第一个关键节点，`checkpoint` 截图，和录制时的截图对比（用你的看图能力判断是否一致）。一致才往下写；不一致先修。
2. **稳定靠 Playwright 的自动等待**：用 `locator.click()` / `fill()` / `wait_for()`，别写死 `sleep`。每个动作之间加 `r.human_wait(page)`。
3. **定位优先级**：`get_by_label` / `get_by_role` / `get_by_test_id` > 看起来稳定的 id > `get_by_text` > 录制里的 `css=` 兜底。
4. **确认点是硬闸门**：提交、删除、付款、发送等不可逆动作前必须 `r.confirm("...")`。无人值守时脚本会在这里停下，需要用户显式设置 `JWEAVER_AUTO_CONFIRM=1` 才放行——不要替用户做这个决定。
5. 失败就读报错、看当前页面截图，修定位或等待，再跑。每次重跑都从流程起点完整走一遍。
6. 每次运行的截图在 `~/.jweaver/replays/<时间>/`，可作为「自测通过」的证据。

## 阶段 4 · 交付

- 脚本放在用户指定的目录；可变参数（账号、日期、文件路径）提到脚本顶部或命令行参数。
- 给用户三样东西：脚本路径、一次完整通过的运行截图目录、需要人工确认的确认点清单。
- 提醒：目标网站改版会让定位失效，重新录制一遍即可；使用自动化请遵守目标网站的使用条款。
