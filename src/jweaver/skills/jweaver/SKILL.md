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

打开后每个页面右上角都有一个低调的「● 录制」按钮：点它开始录制，录制中点「停止」结束，页面角落会出现结果提示（可点「生成脚本」「打开时间线」「关闭」）。常驻进程由 `jw launch`（或 `jw record start`）拉起，浏览器在它就在；页面按钮和 `jw record ...` 共用同一份录制状态。

## 规则

- 连接一律写 `connect_over_cdp(..., no_defaults=True)`：不改用户浏览器的下载行为和字体/媒体设置。
- 脚本结束只断开连接，浏览器保持打开。`browser.close()` 对接管的浏览器同样只是断开。
- **原生弹窗**：页面可能弹出 `alert` / `confirm` 时，先给 page 注册一个「只记录、不代答」的监听器，否则 Playwright 会替用户把弹窗自动关掉：

  ```python
  page.on("dialog", lambda dialog: None)      # 弹窗留给用户处理
  ```

  想自己处理弹窗用 `with page.expect_event("dialog") as info: ...`，再 `info.value.accept()`。
- 新标签页：`context.new_page()`；找已有标签页：`[p for p in context.pages if "example" in p.url]`。
- 调试端口只在本机 `127.0.0.1` 监听，不要把它转发或暴露到网络。
- `jw status` 返回 `foreign_browser: true` 时，说明 `9821` 被另一台 Chrome 占用；不要接管它，先让用户处理，或换一个端口。
- 常驻进程只在录制时注入事件监听；未录制时只有「● 录制」按钮，不上报、不落盘任何事件。
- 端口、登录态目录等配置：`jw config` 查看；`~/.jweaver/config.toml` 可修改。
- jweaver 不提供 `quit`：它不管理 Chrome 的生命周期。需要关闭时让用户自己退出那个窗口。

## 命令速查

| 命令 | 作用 |
|---|---|
| `jw status` | 是否在运行、常驻进程在不在、版本、CDP endpoint、是否被别的浏览器占用 |
| `jw launch [网址]` | 启动或复用 jweaver 浏览器，并确保常驻录制进程在运行 |
| `jw record start/status/checkpoint/stop` | 录制（和页面按钮共用常驻进程；详见 `jweaver-record`） |
| `jw generate <session_dir>` | 把录制生成可独立运行的 Playwright 脚本 |
| `jw skills install --agent all` | 安装内置技能 |
| `jw config` | 查看生效的配置 |

所有命令输出 JSON，出错时退出码为 1、说明写在标准错误里。
