"""复现脚本的工具箱：接管、等待、留证、确认。

生成的 Playwright 脚本从这里拿四件套（全程同步写法，AI 和人都能直接读）：

    from jweaver.replay import Replay

    with Replay() as r:
        page = r.new_page()
        page.goto("https://example.com")
        r.human_wait(page)
        page.get_by_label("用户名").fill("...")
        r.checkpoint(page, "填写完毕")
        r.confirm("即将提交订单，继续吗？")     # 首次复现的「安全闸门」
        page.get_by_role("button", name="提交").click()

稳定性的来源排序：Playwright 自带的「等元素就绪再操作」> 稳定的定位方式 >
human_wait（给页面喘息时间、避免请求过密）。
"""
from __future__ import annotations

import os
import random
import sys
from datetime import datetime
from pathlib import Path

from .config import Config, load_config
from .session import safe_name

DEFAULT_WAIT = (0.6, 1.8)   # 随机等待区间（秒）


class ConfirmAborted(Exception):
    """脚本在「确认点」前停下了，等待人来确认。"""


class Replay:
    """一次复现。退出 with 块时只断开与浏览器的连接，浏览器本身保持打开。"""

    def __init__(
        self,
        cfg: Config | None = None,
        run_dir: str | Path | None = None,
        auto_confirm: bool | None = None,
        wait: tuple[float, float] = DEFAULT_WAIT,
    ):
        self.cfg = cfg or load_config()
        self.run_dir = Path(run_dir) if run_dir else self.cfg.replays_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
        self.auto_confirm = (
            os.environ.get("JWEAVER_AUTO_CONFIRM", "") == "1" if auto_confirm is None else auto_confirm
        )
        self.wait_range = wait
        self.checkpoints: list[dict] = []
        self._pw = None
        self.browser = None
        self.context = None

    # -- 生命周期 -----------------------------------------------------
    def __enter__(self) -> "Replay":
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.connect_over_cdp(self.cfg.cdp_url, no_defaults=True)
            if not self.browser.contexts:
                raise RuntimeError(
                    f"浏览器里没有打开的窗口（{self.cfg.cdp_url}）：请先 `jweaver launch`"
                )
            self.context = self.browser.contexts[0]
        except Exception:
            self._pw.stop()
            raise
        self.run_dir.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._pw is not None:
            self._pw.stop()  # 只是断开连接；浏览器归用户，继续开着
            self._pw = None

    # -- 页面 ---------------------------------------------------------
    @property
    def pages(self) -> list:
        """当前打开的标签页。"""
        return list(self.context.pages)

    @property
    def page(self):
        """一个现成的页面：有标签页就用第一个，没有就新开。"""
        return self.context.pages[0] if self.context.pages else self.new_page()

    def pick(self, url_part: str):
        """按网址片段找标签页；找不到就报错。"""
        for candidate in self.context.pages:
            if url_part in candidate.url:
                return candidate
        raise LookupError(f"没有网址包含 {url_part!r} 的标签页")

    def new_page(self):
        return self.context.new_page()

    # -- 等待 ---------------------------------------------------------
    def human_wait(self, page=None, min_s: float | None = None, max_s: float | None = None) -> float:
        """随机等待一小段时间，返回实际等待的秒数。"""
        low, high = self.wait_range
        seconds = random.uniform(low if min_s is None else min_s, high if max_s is None else max_s)
        target = page or self.page
        target.wait_for_timeout(seconds * 1000)
        return round(seconds, 2)

    # -- 留证 ---------------------------------------------------------
    def checkpoint(self, page, label: str, full_page: bool = False) -> str:
        """截图留证，返回图片路径（按顺序编号，方便和录制时的关键节点对照）。"""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        index = len(self.checkpoints) + 1
        path = self.run_dir / f"{index:02d}_{safe_name(label) or 'checkpoint'}.png"
        page.screenshot(path=str(path), full_page=full_page)
        self.checkpoints.append({"index": index, "label": label, "screenshot": str(path), "url": page.url})
        print(f"[checkpoint {index}] {label} → {path}")
        return str(path)

    # -- 确认点 -------------------------------------------------------
    def confirm(self, message: str) -> None:
        """安全闸门：遇到「提交 / 删除 / 付款」这类动真格的步骤前，先得到人的许可。

        - 交互式终端里：停下来等人回答 y
        - 无人值守（AI 直接跑脚本）：需要显式声明 JWEAVER_AUTO_CONFIRM=1 或 auto_confirm=True，
          否则脚本在这里停下
        """
        if self.auto_confirm:
            return
        if not sys.stdin.isatty():
            raise ConfirmAborted(
                f"脚本停在确认点：{message}。确认无误后，设置环境变量 JWEAVER_AUTO_CONFIRM=1 再跑一次。"
            )
        answer = input(f"\n⚠️  {message}  [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            raise ConfirmAborted(f"已在确认点停下：{message}")


__all__ = ["ConfirmAborted", "DEFAULT_WAIT", "Replay"]
