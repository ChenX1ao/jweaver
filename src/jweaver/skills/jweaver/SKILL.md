---
name: jweaver
description: 接管用户日常使用的 Chrome（独立登录态，CDP 端口默认 9821）。
  触发场景：浏览器、网页、打开网页、看一下网页、截图网页、网页操作、浏览器自动化、
  用户视角、用我的登录、jweaver、launch、接管浏览器、Playwright 接管。
---

# jweaver — 接管用户的 Chrome

一台独立登录态的 Chrome，随时可以被你接管。三条原则：**用真人视角操作、沿用用户的登录状态、不另开无头浏览器**。

## 三步上手

1. **查状态**：`jw status`。`ready` 为 `false` 就 `jw launch [网址]`（已在运行则直接复用）。
2. **连接并操作**：用 Playwright 接管：

   ```python
   from playwright.sync_api import sync_playwright

   with sync_playwright() as p:
       browser = p.chromium.connect_over_cdp("http://127.0.0.1:9821", no_defaults=True)
       context = browser.contexts[0]
       page = context.pages[0] if context.pages else context.new_page()
       page.goto("https://example.com")
       print(page.title())
   ```

   需要等待、截图留证、确认闸门时，用工具箱 `from jweaver.replay import Replay`（见 `jweaver-record` 技能）。
3. **让用户看到结果**：用 `page.bring_to_front()` 把窗口拉到最前；用 `context.new_page()` 新开标签页。

## 规则

- 连接一律写 `connect_over_cdp(..., no_defaults=True)`：不改用户浏览器的下载行为和字体/媒体设置。
- 脚本结束只断开连接，浏览器保持打开。`browser.close()` 对接管的浏览器同样只是断开。
- **原生弹窗**：页面可能弹出 `alert` / `confirm` 时，先给 page 注册一个「只记录、不代答」的监听器，否则 Playwright 会替用户把弹窗自动关掉：

  ```python
  page.on("dialog", lambda dialog: None)      # 弹窗留给用户处理
  ```

  想自己处理弹窗用 `with page.expect_event("dialog") as info: ...`，再 `info.value.accept()`。
  用工具箱 `Replay` 时不用自己挂：它交给你的页面和本次会话新开的页面都自带不代答的监听器，弹窗出现时会打印提醒。
- 新标签页：`context.new_page()`；找已有标签页：`[p for p in context.pages if "example" in p.url]`。
- 调试端口只在本机 `127.0.0.1` 监听，不要把它转发或暴露到网络。
- `jw status` 返回 `foreign_browser: true` 时，说明 `9821` 被另一台 Chrome 占用；不要接管它，先让用户处理，或换一个端口。
- 端口、登录态目录等配置：`jw config` 查看；`~/.jweaver/config.toml` 可修改。
- jweaver 不提供单独的 `quit` 命令；`jw replay` 会在命令内部正常退出并重启浏览器。需要关闭时让用户自己退出那个窗口。

## 命令速查

| 命令 | 作用 |
|---|---|
| `jw status` | 是否在运行、版本、CDP endpoint、是否被别的浏览器占用 |
| `jw launch [网址]` | 启动或复用 jweaver 浏览器 |
| `jw record start/status/checkpoint/stop` | 录制（详见 `jweaver-record`） |
| `jw generate <session_dir>` | 把录制生成可独立运行的 Playwright 脚本；起始页保留单页应用的 `#` 路由，不紧跟在操作后的跳转（含 `#` 路由变化）生成「导航到」步骤；列表里的点击会带上所在条目，步骤名和定位都限定到那一行；点击后跳转的步骤在目标找不到时会直接打开录制时跳转后的地址；每个定位候选取页面上第一个可见的匹配；输出里的 `unstable_steps` 是定位不稳、只能靠临时浮层（tooltip、弹层等）或页面位置查找的步骤，要先换成稳定定位；名字是「图标按钮」或标「⚠ 定位不稳」的步骤会给出录制截图路径，`unclear_steps` 是步骤编号到截图路径的对应；配置块里的 `CHECKPOINTS` 记录每个关键节点的网址、标题和关键文字 |
| `jw replay <session_dir>` | 重放录制：先正常退出并重启 9821 上的 jweaver 浏览器（没保存的内容会丢；`--no-restart` 可保留浏览器、开新标签页），用脚本自己的步骤函数重放；默认不加随机等待、目标第一次最多等 4 秒，关键节点核对网址、标题和关键文字（至少六成对上）；动作步骤失败会依次试「等页面稳定、超时放宽三倍」「回到上一个关键节点」「跳过」；总时限默认是录制时长的 5 倍（不足 1 分钟按 1 分钟计，`--time-limit` 可覆盖），超过就停下出报告；报告在 `<session_dir>/replay/<时间>/`，退出码 0 表示全部关键节点通过；`--human-wait` 可恢复脚本里的随机等待 |
| `jw skills install --agent all` | 安装内置技能 |
| `jw config` | 查看生效的配置 |

所有命令输出 JSON，出错时退出码为 1、说明写在标准错误里。
