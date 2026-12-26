from __future__ import annotations

import os
import random
import sys
import weakref
from datetime import datetime
from pathlib import Path

from .config import Config, load_config
from .session import safe_name

DEFAULT_WAIT = (0.6, 1.8)


class ConfirmAborted(Exception):
    pass


class Replay:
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
        self._watched: weakref.WeakSet = weakref.WeakSet()
        self._pw = None
        self.browser = None
        self.context = None

    def __enter__(self) -> "Replay":
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.connect_over_cdp(self.cfg.cdp_url, no_defaults=True)
            if not self.browser.contexts:
                raise RuntimeError(
                    f"浏览器里没有打开的窗口（{self.cfg.cdp_url}）：请先 `jw launch`"
                )
            self.context = self.browser.contexts[0]
            self.context.on("page", self._watch_dialog)
            for page in self.context.pages:
                self._watch_dialog(page)
        except Exception:
            self._pw.stop()
            raise
        self.run_dir.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._pw is not None:
            self._pw.stop()
            self._pw = None

    @property
    def pages(self) -> list:
        return list(self.context.pages)

    @property
    def page(self):
        return self.context.pages[0] if self.context.pages else self.new_page()

    def pick(self, url_part: str):
        for candidate in self.context.pages:
            if url_part in candidate.url:
                return candidate
        raise LookupError(f"没有网址包含 {url_part!r} 的标签页")

    def new_page(self):
        page = self.context.new_page()
        self._watch_dialog(page)
        return page

    def _watch_dialog(self, page) -> None:
        if page in self._watched:
            return
        self._watched.add(page)
        page.on("dialog", self._on_dialog)

    def _on_dialog(self, dialog) -> None:
        print(f"[弹窗] 页面有弹窗等待回应（{dialog.type}）：{dialog.message}")

    def human_wait(self, page=None, min_s: float | None = None, max_s: float | None = None) -> float:
        low, high = self.wait_range
        seconds = random.uniform(low if min_s is None else min_s, high if max_s is None else max_s)
        target = page or self.page
        target.wait_for_timeout(seconds * 1000)
        return round(seconds, 2)

    def checkpoint(self, page, label: str, full_page: bool = False) -> str:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        index = len(self.checkpoints) + 1
        path = self.run_dir / f"{index:02d}_{safe_name(label) or 'checkpoint'}.png"
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        page.screenshot(path=str(path), full_page=full_page)
        self.checkpoints.append({"index": index, "label": label, "screenshot": str(path), "url": page.url})
        print(f"[checkpoint {index}] {label} → {path}")
        return str(path)

    def confirm(self, message: str) -> None:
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
