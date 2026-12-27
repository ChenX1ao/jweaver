# 录制格式

一次录制对应一个 `session_dir`（默认在 `~/.jweaver/recordings/<时间>_<名字>/`）。

## events.jsonl

每行一个 JSON 对象，按 `seq` 递增。常见字段（不同事件类型可能缺省其中几项）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | int | 事件序号，从 1 开始 |
| `t` | int | Unix 毫秒时间戳 |
| `type` | string | 事件类型，见下表 |
| `page` | string | 标签页编号，如 `p1`、`p2`；`session_start` / `session_end` 等事件可能没有 |
| `url` | string | 事件发生时的页面地址；部分事件可能没有 |
| `title` | string | 页面标题（可能为空） |
| `el` | object | 目标元素信息，可能为空 |
| `locators` | list[string] | 按稳定程度排序的定位建议；只有带 `el` 的事件才有 |

`el` 常见字段：`tag`、`id`、`name`、`type`、`role`、`text`、`label`、`ariaLabel`、`placeholder`、`title`、`href`、`attrs`、`path`、`css`、`rect`。

事件类型：

| type | 额外字段 | 说明 |
|---|---|---|
| `session_start` | `port`、`pid` | 录制开始 |
| `page_open` | `url`、`title` | 接管到一个标签页 |
| `page_enter` | `title`、`referrer`、`top` | 页面进入（`top=false` 表示内嵌框架） |
| `navigation` | `url` | 主框架跳转 |
| `click` | `button`、`clicks`、`mods`、`trusted`、`owner`、`item`、`pointer` | 点击 / 双击 / 右键；`pointer: true` 表示浏览器没有发出 `click`，这条是 `pointerdown` + `pointerup` 之后补记的，其余字段与普通点击一致；`owner` 是图标所属的可点击元素（tag、role、ariaLabel、title、text、id、cls、data-*），只在被点元素自己没有可读名称时记录；`item` 是所在的条目（tr、li、`[role=row]` 等：tag、role、text 第一行、id、cls、data-*、path），只在被点元素是条目的后代且自己的文字不等于条目名字时记录 |
| `input` | `value`、`masked`、`trusted` | 输入（密码等敏感字段会打码） |
| `change` | `checked` / `selectedText` / `files` / `value` | 复选框、下拉框、文件选择等变化 |
| `enter` / `escape` | `value`、`trusted` | 按回车 / Esc |
| `submit` | `action`、`method`、`trusted` | 表单提交 |
| `paste` | `chars`、`trusted` | 粘贴（只记字符数） |
| `scroll` | `x`、`y` | 滚动 |
| `pointer_trace` | `phase`、`x`、`y`、`el`、`connected`、`under`、`selection`、`click` | 原始指针痕迹：每次按下、松开、取消各一条，用来查清楚按下为什么没录成点击。`phase` 是 `down` / `up` / `cancel`；`x`、`y` 是坐标；`el` 是被按元素的标签；`connected` 是松开时被按元素还在不在文档里；`under` 是松开时指针下元素的标签；`selection` 是松开时页面有没有选区；`click` 是随后有没有 `click`。生成脚本和时间线都忽略它 |
| `popup` | `url` | `window.open` 打开新窗口 |
| `dialog_open` | `dialogType`、`message` | 原生弹窗出现 |
| `dialog_close` | `accepted`、`userInput` | 原生弹窗关闭；敏感输入会打码 |
| `checkpoint` | `label`、`note`、`screenshot`、`visibleLines` | 关键节点；`visibleLines` 是当时 `document.body.innerText` 按行拆开的可见文字（2–40 字、最多 80 行），供回放核对 |
| `page_close` | — | 标签页关闭 |
| `page_leave` | — | 页面离开 |
| `session_end` | `events`、`checkpoints` | 录制结束 |

`checkpoint_request` 是网页里「关键节点」按钮发出的内部事件。daemon 收到后会复用现有的 checkpoint 落盘逻辑，生成一条 `checkpoint` 事件；它本身不会写进 `events.jsonl`。

## evidence.jsonl

每步截图和 DOM 快照的索引，按 `seq` 对应 `events.jsonl`：

```json
{"seq": 14, "screenshot": "screenshots/step_0014_click.png", "dom": "dom/step_0014_click.html"}
```

不是每个事件都有证据（例如 `session_start`、`page_enter`）。`jweaver.report.read_events()` 会把 `screenshot` / `dom` 合并回事件，方便时间线和脚本生成使用。

## manifest.json

schema v2：

```json
{
  "schema_version": 2,
  "session_id": "20261225_170206_example2",
  "port": 9899,
  "started_at": "...",
  "ended_at": "...",
  "duration_ms": 2023,
  "event_count": 18,
  "counts": {"click": 1, "checkpoint": 1},
  "pages": [{"id": "p1", "url": "...", "title": "..."}],
  "checkpoints": [{"index": 1, "seq": 17, "label": "打开示例链接", "screenshot": "screenshots/..."}]
}
```

v2 不包含文件指纹或哈希；它只做会话统计，不用于防篡改校验。

## 脱敏

- `input` / `change` 事件里，密码、验证码、卡号等敏感字段会写成 `******`，并带 `masked: true`。
- DOM 快照会清空 `script` / `style` 的内容、移除 jweaver 自己的悬浮角标，并清空输入框的 `value`。
- 生成脚本时，被标记为 `masked` 的输入不会写入明文，而是从 `JWEAVER_INPUT_*` 环境变量读取。

## timeline.md / timeline.html

由 `events.jsonl` + `evidence.jsonl` + `manifest.json` 生成：

- `timeline.md`：适合直接读或贴给 AI。
- `timeline.html`：带关键节点截图缩略图和每步截图/DOM 链接，适合人眼对照。

浏览器随同一次用户操作自动触发的重复事件（例如输入后的 `change`、点击复选框后的 `change`）会保留在时间线里，并在「备注」列标为「同一次输入/点击/选择」；原始事件、截图和 DOM 都保留，生成脚本时跳过这些事件。
