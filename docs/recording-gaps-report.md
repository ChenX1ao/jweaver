# 录制缺口修复报告（2026-12-27）

## 结论

两个缺口都已修复，验收 5 项全部通过：

1. 录下不产生 `click` 的按下：录制器同时监听 `pointerdown` / `pointerup`，一次按下加松开后如果浏览器没有发出 `click`，补记一条 `click` 事件并带 `pointer: true` 标记。
2. 点击后页面跳走的退路：同一页面内点击后 5 秒内出现跳转、且跳转后的网址和点击时不同，生成脚本时给这一步加退路；目标在超时时间内找不到就直接打开跳转后的地址，并打印一行说明。

## 按下事件的选择与理由

选 `pointerdown` / `pointerup`，不选 `mousedown` / `mouseup`：

- Pointer Events 是 Chrome 里统一的指针事件模型，鼠标、触控笔、触摸共用一对监听器。
- `pointerdown` 先于兼容的 `mousedown` 触发，能在页面自己的 mousedown 处理器重绘之前先记下被按元素。
- `pointerId` 可以精确配对按下和松开，多指或其它指针不会串台。
- `pointerup` 先于 `mouseup` 和 `click`，因此可以在 `click` 本该触发之后再判断它到底有没有来。

## 设计说明

- “按下和松开不在同一个元素上”按下面的方式判断：如果被按元素还在文档里、而松开落在别的元素上，按拖动处理，不记；如果页面在按下时已经把被按元素换掉（元素已不在文档里），仍然算同一次点击，否则树节点这种“按下即把自己换掉”的控件永远录不到。
- 拖动选择文字的另外两种情况也排除：按下和松开之间移动超过 10 CSS 像素，或者松开后页面上存在选区。
- 补记事件的 `el`、`owner`、`item`、`rect` 在 `pointerdown` 时采集，字段和普通点击一致；`t` 也取按下时的时间，保证和随后由它触发的跳转事件顺序正确。

## 改动文件

- 源码：`src/jweaver/recorder_js.py`、`src/jweaver/scriptgen.py`
- 技能说明：`src/jweaver/skills/jweaver-record/SKILL.md`、`src/jweaver/skills/jweaver/SKILL.md`
- 文档：`README.md`、`docs/recording-format.md`、本报告
- 测试：`tests/conftest.py`、`tests/recorder_ui_test.js`、`tests/test_recorder_js.py`、`tests/test_scriptgen.py`、`tests/test_e2e.py`、`tests/test_tools.py`、`tests/fixtures/site/index.html`

## 行数增减

- 源码（`src/`）：+135 / -7（其中技能说明 +3 / -1）
- 测试（`tests/`）：+322 / -7
- 文档（`README.md`、`docs/recording-format.md`）：+3 / -2
- 本报告为新增文件，不计入上面的源码/测试行数。

## 验收输出

### 1. `uv run pytest -q`

```text
.........................sssssss........................................ [ 61%]
..............................................                           [100%]
```

退出码 0。不带 `-q` 时的汇总：

```text
111 passed, 7 skipped in 8.94s
```

7 个 skipped 都是端到端测试，默认需要 `JWEAVER_E2E=1` 才运行；其中 5 个是原有用例，2 个是本次新增的无头/有界面用例。

### 2. JS 测试（假 DOM）

```text
uv run pytest tests/test_recorder_js.py -q
......                                                                   [100%]
```

覆盖：

- 按下加松开而没有 `click`：记一条带 `pointer: true` 的点击。
- 有 `click`：不多记。
- 拖动选择文字（移动超过阈值）：不记。
- 按下和松开不在同一个元素上：不记。
- 松开后页面有选区：不记。

### 3. 单测（脚本生成）

```text
uv run pytest tests/test_scriptgen.py -q
........................                                                 [100%]
```

覆盖：

- 点击后紧跟跳转的步骤带退路，其它步骤不带。
- 跳转超过 5 秒、网址没变、跳到新标签页的不带。
- 旧录制（没有跳转事件）照常生成，不带退路。

### 4. 测试页结构

`tests/fixtures/site/index.html` 新增：

- 一个在 `pointerdown` 时响应并把自己换掉的树节点（不会发出 `click`）。
- 一个文字会变的入口：第一次点击后记住状态，下次加载时入口文字和结构都变，点击后跳到另一个地址。

### 5. 端到端

无头预检：

```text
JWEAVER_E2E=1 uv run pytest tests/test_e2e.py -k "pointer and headless" -s
.                                                                        [100%]
1 passed, 6 deselected in 42.57s
```

有界面（AI 同意后只跑了一轮）：

```text
JWEAVER_E2E=1 uv run pytest tests/test_e2e.py -k "pointer and headed" -q -s
.
```

退出码 0，`test_pointer_press_and_navigation_fallback_headed` 通过。断言内容：

- 按下即响应的树节点被录到，事件带 `pointer: true`；重放时能点开它。
- 入口文字变了以后，重放时目标找不到，打印“直接打开跳转后的地址”，最终页面停在录制时跳转后的页面，标题和内容与录制时一致。

跑完后检查过：测试用的 Chrome 和录制守护进程都已退出，没有残留测试窗口；用户原有的浏览器未连接、未改动。

## 遗留

- 既有的 `find_echoes` 双击合并规则只看时间窗口和页面，不看元素：50 毫秒内连续点两个不同元素会被当成同一次点击。本次没有改它；端到端里两次点击之间留了 200 毫秒避开。
- 补记点击在 `pointerup` 之后用一个 0 毫秒定时器等 `click`。如果页面在按下后立刻整页跳转并在同一个任务里销毁上下文，补记可能来不及发出；目标场景是单页树控件，不受影响。
