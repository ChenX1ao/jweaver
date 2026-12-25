"""jweaver —— 录下你在 Chrome 里的操作，让 AI 复现并生成稳定的 Playwright RPA 脚本。

三件套：
- launcher  启动器：让本机 Chrome 带着独立登录态 + 调试端口跑起来
- recorder  录制器：记录每一次操作，打关键节点截图，结束生成证据链
- replay    复现工具箱：AI 借它在同一个浏览器里逐步复现、自我验证
"""
from .config import Config, load_config

__version__ = "0.1.0"

__all__ = ["Config", "__version__", "load_config"]
