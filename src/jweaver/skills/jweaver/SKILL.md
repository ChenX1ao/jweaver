---
name: jweaver
description: 录制用户在 Chrome 里的网页操作并生成证据链，再由 AI 逐步复现、自我验证，
  生成灵活稳定的 Playwright RPA 脚本。触发场景：录制、record、RPA 录制、录制操作、
  操作序列、关键节点、证据链、时间线、复现、replay、自动复现、验证流程、
  生成 RPA 脚本、把这个流程自动化、jweaver、launch、jw record、jw generate、jw replay。
---

# jweaver — 录制 → 解读 → 复现验证 → 生成 RPA 脚本

一条流水线：**人做一遍（你打关键节点）→ 你读懂证据链 → 你逐步复现并对截图 → 交付稳定的 Playwright 脚本**。

## 阶段 1 · 录制（人在操作，你记关键节点）

1. 前置：`jw status`，没运行就 `jw launch`（已在运行则直接复用）；用户说开始后 `jw record start --name <流程名>`。浏览器的调试端口只在本机 `127.0.0.1` 监听，不要转发或暴露到网络。
2. 关键节点有两种打法：
   - 直接点网页右上角「关键节点」按钮：隐藏角标、截图，自动编号（「关键节点 1」…）。
   - 需要命名时用命令行：`jw record checkpoint "<节点名>" --note "<备注>"`。默认截最近操作的标签页，`--page p2` 可指定，`jw record status` 的 `active_page` 可确认；遇到「页面有弹窗在等待回应」就让用户先处理弹窗。
3. 用户说结束：`jw record stop`，返回 `session_dir`、事件数、关键节点数、时间线路径。

录制在独立进程里，**跨回合常驻**：你退出它也在录，新回合先 `jw record status` 确认状态。浏览器被关掉会自动收尾，已有内容都在。

## 阶段 2 · 解读产出

产物都在 `session_dir`：`timeline.md` / `timeline.html`（先读，建立全局）、`events.jsonl`（需要细节时再读，字段见仓库 `docs/recording-format.md`）、`evidence.jsonl`（按 `seq` 对应事件）、`screenshots/`、`dom/`、`manifest.json`、`generated_script.py`（生成后才有）。

读 `events.jsonl` 的要点：

- `locators`：按稳定程度排好的 Playwright 定位建议，优先用第 1 条。
- `value` + `masked: true`：密码已打码，脚本里用环境变量或运行时向用户索取。
- `trusted: false`：网页脚本自己改的值（如日期控件回填），复现时靠「选日期」这个动作得到它。
- `pointer: true`：浏览器没有发出 `click`，这条点击是 `pointerdown` + `pointerup` 之后补记的，按普通点击处理。
- `frame`：操作在内嵌框架里，先 `page.frame(...)` / `page.frame_locator(...)`；`page`：标签页编号，变了说明用户切了标签页。

读完先向用户复述「我理解的步骤清单」，确认后再动手复现。

## 阶段 3 · 生成脚本并验证

```bash
jw generate <session_dir>
```

1. 看输出里的 `unstable_steps` 和 `unclear_steps`，对照录制截图，把这些步骤换成稳定定位（role+名称、aria-label、title、`data-testid`、稳定 id/class）。
2. 提醒用户 `jw replay` 会关掉浏览器再重开（没保存的内容会丢；`--no-restart` 可保留浏览器开新标签页），然后 `jw replay <session_dir>`。
3. 读报告 `<session_dir>/replay/<时间>/report.md`（或 `report.json`）：「失败步骤」一节有步骤名、业务描述、录制时带红框的截图、这次失败的截图、报错原文和重试次数。
4. `jw replay` 停下后，先向用户说明：停在第几步、录制时点了哪里（带红框的截图）、重放时页面是什么样（截图）、你认为的原因和建议的改法。
5. 判断得了的自己处理：看清录制时点的是什么（带红框的截图），先在页面上验证新的定位，改脚本，再跑一次 `jw replay`。判断不了，或者要用户拿主意的（不可逆动作、看不懂这一步在干什么），才带着两张截图和你的判断去问。不要做没有进展的盲目重跑；`jw replay` 会重启用户的浏览器，跑之前说一声，不要反复重启。不要绕过关键节点。

### 常见情况的改法

- 改定位之前先用 `jw probe` 验证，确认找得到、没被挡住，再改脚本、再跑 `jw replay`。
- 报错里有「intercepts pointer events」：目标上面盖着别的元素。多数时候该点的是盖在上面那一层。按文字找到它所在的行，再点这一行里的那一层。
- 画布或 SVG 里的节点：点节点下面的文字，不要点图标。
- 步骤名来自鼠标悬停提示时可能是错的。以录制截图里红框的位置为准，步骤名和业务描述按红框改。
- 某一步前后的录制截图没有变化，这一步可能没有效果。对照下一个关键节点确认后可以去掉，并告诉用户。
- 按控件类型定位：切换按钮 `jw probe role button '开发模式'`，单选 `jw probe role radio 'Development Mode'`，标签页 `jw probe role tab '订单'`。

重放通过后，对照每一步的录制截图，用一句业务语言写它要做什么，写进 `DESCRIPTIONS`，先向用户复述，确认后定稿。

## 规则

1. **稳定靠 Playwright 的自动等待**：用 `locator.click()` / `fill()` / `wait_for()`，别写死 `sleep`。
2. **定位优先级**：`get_by_label` / `get_by_role` / `get_by_test_id` > 看起来稳定的 id > `get_by_text` > 录制里的 `css=` 兜底。
3. **不可逆动作前先问用户**：`jw replay` 会把录下来的步骤真的再做一遍，用的是用户真实的登录状态。流程里有提交、删除、付款、发送、运行任务这类不可逆动作时，跑之前必须先问用户；用户不让执行的，把那一步从脚本末尾的 `STEPS` 清单里去掉，并在给用户的说明里写明：验证只到这一步之前。
4. 失败后先看清原因再改，每次重跑都从流程起点完整走一遍。

## 阶段 4 · 交付

- 脚本放在用户指定目录；可变参数（账号、日期、文件路径）提到脚本顶部或命令行参数。
- 给用户三样东西：脚本路径、一次完整通过的运行截图目录、需要用户确认的不可逆步骤清单。

## 命令速查

| 命令 | 作用 |
|---|---|
| `jw status` / `jw launch [网址]` | 查状态与 CDP endpoint；没运行就启动，已在运行则复用 |
| `jw record start/status/checkpoint/stop` | 录制 |
| `jw generate <session_dir>` | 把录制生成可独立运行的 Playwright 脚本；`unstable_steps` 是定位不稳、要先换成稳定定位的步骤 |
| `jw replay <session_dir>` | 重放录制：重启 9821 上的浏览器，按关键节点核对；报告在 `<session_dir>/replay/<时间>/`，退出码 0 表示全部通过 |
| `jw probe <定位>` | 在当前浏览器里检查一个定位：匹配数、可见数、位置、是否被挡住；只看不点 |
| `jw skills install --agent all` | 安装内置技能 |
| `jw config` | 查看生效的配置，`~/.jweaver/config.toml` 可修改 |

所有命令输出 JSON，出错时退出码为 1、说明写在标准错误里。
