---
name: jweaver
description: 接管用户日常使用的 Chrome（AI 工作浏览器，CDP 端口默认 9821，独立登录态）。
  触发场景：浏览器、网页、打开网页、看一下网页、截图网页、网页操作、浏览器自动化、
  用户视角、用我的登录、jweaver、launch、接管浏览器、Playwright 接管。
---

# jweaver — 接管用户的 Chrome

一台独立登录态的 Chrome，随时可以被你接管。三条原则：**用真人视角操作、沿用用户的登录状态、不另开无头浏览器**。

## 三步上手

1. **查状态**：`jweaver status`。`ready` 为 `false` 就 `jweaver launch [网址]`（已在运行则直接复用）。
2. **操作网页**：`jweaver run <脚本.py>`，或 `jweaver run -c "<一段 Python>"`。用 Playwright 接管：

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
3. **让用户看到结果**：`jweaver focus` 把窗口拉到最前；`jweaver open <网址>` 新开标签页。

`jweaver run` 会带上命令行的配置（`--port`、`--home` 等），脚本里 `load_config()` 拿到的就是同一份。

## 规则

- 连接一律写 `connect_over_cdp(..., no_defaults=True)`：不改用户浏览器的下载行为和字体/媒体设置。
- 脚本结束只断开连接，浏览器保持打开。`browser.close()` 对接管的浏览器同样只是断开。
- 关闭浏览器只用 `jweaver quit`——它只关 jweaver 自己启动的那台，日常 Chrome 不受影响。
- **原生弹窗**：页面可能弹出 `alert` / `confirm` 时，先给 page 注册一个「只记录、不代答」的监听器，否则 Playwright 会替用户把弹窗自动关掉：

  ```python
  page.on("dialog", lambda dialog: None)      # 弹窗留给用户处理
  ```

  想自己处理弹窗用 `with page.expect_event("dialog") as info: ...`，再 `info.value.accept()`。
- 新标签页：`context.new_page()`；找已有标签页：`[p for p in context.pages if "example" in p.url]`。
- 调试端口只在本机 `127.0.0.1` 监听，不要把它转发或暴露到网络。
- `jweaver focus` 返回 `screen_locked: true` 表示屏幕锁着，窗口切不到前台，属于正常情况。
- 端口、登录态目录等配置：`jweaver config` 查看，`jweaver config --init` 生成 `~/.jweaver/config.toml` 后可修改。

## 命令速查

| 命令 | 作用 |
|---|---|
| `jweaver status` | 是否在运行、版本、标签页列表 |
| `jweaver launch [网址]` | 启动或复用 jweaver 浏览器 |
| `jweaver open <网址>` | 新开标签页 |
| `jweaver focus` | 窗口拉到最前 |
| `jweaver quit` | 关闭 jweaver 浏览器 |
| `jweaver run <脚本.py>` / `-c "<代码>"` | 在 jweaver 的环境里运行 Python |
| `jweaver record start/status/checkpoint/stop` | 录制（详见 `jweaver-record`） |

所有命令输出 JSON，出错时退出码为 1、说明写在标准错误里。
