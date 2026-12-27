# 开发指南

```bash
uv sync --extra dev
uv run pytest
```

需要真实 Chrome 的端到端测试默认跳过；设置环境变量才会跑：

```bash
JWEAVER_E2E=1 JWEAVER_E2E_HEADLESS=1 uv run pytest tests/test_e2e.py tests/test_autoreplay_e2e.py
```

`JWEAVER_E2E_HEADLESS=1` 用无头 Chrome、临时 profile 和自动空闲端口，不弹窗口，结束后自动关闭并清理。不加时用有界面的 Chrome，可用 `JWEAVER_E2E_PORT` 指定端口。两种方式都不碰 9821。