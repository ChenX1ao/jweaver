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
2. **连接并操作**：`from playwright.sync_api import sync_playwright`，然后接管：

   ```python
   with sync_playwright() as p:
       browser = p.chromium.connect_over_cdp("http://127.0.0.1:9821", no_defaults=True)
       context = browser.contexts[0]
       page = context.pages[0] if context.pages else context.new_page()
       page.goto("https://example.com")
   ```

3. **让用户看到结果**：`page.bring_to_front()` 把窗口拉到最前；`context.new_page()` 新开标签页，找已有标签页用 `[p for p in context.pages if "example" in p.url]`。需要等待、截图留证时用 Playwright 的 `locator.wait_for()` / `page.screenshot()`；不可逆动作前先问用户（见 `jweaver-record` 技能）。

## 规则

- 连接一律写 `connect_over_cdp(..., no_defaults=True)`：不改用户浏览器的下载行为和字体/媒体设置。脚本结束只断开连接，浏览器保持打开（`browser.close()` 同样只是断开）。
- **原生弹窗**：页面可能弹 `alert` / `confirm` 时，先注册「只记录、不代答」的监听器，否则 Playwright 会替用户自动关掉：`page.on("dialog", lambda dialog: None)`。想自己处理用 `with page.expect_event("dialog") as info: ...`，再 `info.value.accept()`。
- 调试端口只在本机 `127.0.0.1` 监听，不要转发或暴露到网络。`jw status` 返回 `foreign_browser: true` 说明 `9821` 被另一台 Chrome 占用，不要接管，先让用户处理或换端口。
- 配置用 `jw config` 查看，`~/.jweaver/config.toml` 可修改。jweaver 不提供 `quit` 命令；`jw replay` 会在命令内部正常退出并重启浏览器，需要关闭时让用户自己退出那个窗口。

## 命令速查

| 命令 | 作用 |
|---|---|
| `jw status` / `jw launch [网址]` | 查状态与 CDP endpoint；没运行就启动，已在运行则复用 |
| `jw record start/status/checkpoint/stop` | 录制（详见 `jweaver-record`） |
| `jw generate <session_dir>` | 把录制生成可独立运行的 Playwright 脚本；`unstable_steps` 是定位不稳、要先换成稳定定位的步骤 |
| `jw replay <session_dir>` | 重放录制：重启 9821 上的浏览器，按关键节点核对；报告在 `<session_dir>/replay/<时间>/`，退出码 0 表示全部通过 |
| `jw probe <定位>` | 在当前浏览器里检查一个定位：匹配数、可见数、位置、是否被挡住；只看不点 |
| `jw skills install --agent all` | 安装内置技能 |
| `jw config` | 查看生效的配置 |

所有命令输出 JSON，出错时退出码为 1、说明写在标准错误里。
