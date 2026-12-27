from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import report
from .echoes import find_echoes
from .locators import Locator, click_specs, element_name, is_positional
from .visible_text import is_key_text

DEFAULT_OUTPUT_NAME = "generated_script.py"
_SKIPPED_KINDS = {"session_start", "session_end", "page_enter", "page_leave", "pointer_trace"}
_ACTION_KINDS = {"click", "contextmenu", "input", "change", "enter", "escape", "submit", "paste", "popup", "scroll"}
_URL_EVENTS = {"page_open", "page_enter", "navigation", "click", "contextmenu", "checkpoint"}
_USER_EVENTS = {"click", "contextmenu", "checkpoint", "input", "change", "submit", "paste", "enter", "escape"}


@dataclass
class Step:
    kind: str
    title: str
    page: str
    lines: list[str] = field(default_factory=list)
    checkpoint: bool = False
    unstable: bool = False
    seq: int = 0
    t: int = 0
    fallback_url: str = ""
    screenshot: str = ""
    unclear: bool = False


def _is_page_url(url: str) -> bool:
    return bool(url) and not url.startswith(("about:blank", "chrome-error://", "chrome://"))


def _base_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", "", ""))


def _route(url: str) -> str:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", "", parts.fragment))


def _event_name(event: dict) -> str:
    el = event.get("el") if isinstance(event.get("el"), dict) else {}
    owner = event.get("owner") if isinstance(event.get("owner"), dict) else None
    name = element_name(el, owner)
    if name:
        return name
    if event.get("type") in ("click", "contextmenu") and el.get("role") in (None, "", "img") and el.get("tag") not in ("input", "select", "textarea"):
        return "图标按钮"
    return (el.get("role") or el.get("tag") or event.get("type", "")).strip()


def _initial_url(events: list[dict]) -> str:
    first_action = next(
        (index for index, event in enumerate(events) if event.get("type") in _ACTION_KINDS),
        len(events),
    )
    for kind in ("navigation", "page_open", "page_enter"):
        for event in events[:first_action]:
            url = str(event.get("url") or "")
            if event.get("type") == kind and _is_page_url(url):
                return url
    for event in events:
        url = str(event.get("url") or "")
        if _is_page_url(url):
            return url
    return ""


def _item_scope(event: dict, name: str) -> str:
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    text = str(item.get("text") or "").strip()
    return text if text and text != name else ""


def _title(event: dict) -> str:
    kind = event.get("type", "")
    name = _event_name(event)
    scope = _item_scope(event, name)
    if kind == "click":
        title = f"点击「{name}」" if name else "点击页面"
        return f"在「{scope}」这一行{title}" if scope else title
    if kind == "contextmenu":
        title = f"右键点击「{name}」" if name else "右键点击页面"
        return f"在「{scope}」这一行{title}" if scope else title
    if kind == "input":
        value = "（已打码）" if event.get("masked") else str(event.get("value", ""))
        return f"在「{name}」输入 {value}" if name else f"输入 {value}"
    if kind == "change":
        if event.get("checked") is not None:
            return f"{'勾选' if event.get('checked') else '取消勾选'}「{name}」"
        if event.get("selectedText"):
            return f"在「{name}」选择 {event['selectedText']}"
        if event.get("files"):
            return f"在「{name}」选择文件 {', '.join(event['files'])}"
        return f"在「{name}」改动"
    if kind == "enter":
        return f"在「{name}」按回车" if name else "按回车"
    if kind == "escape":
        return f"在「{name}」按 Esc" if name else "按 Esc"
    if kind == "scroll":
        return f"滚动到 x={event.get('x', 0)}, y={event.get('y', 0)}"
    if kind == "page_open":
        return f"打开标签页 {event.get('page', '')}：{event.get('url', '')}"
    if kind == "page_close":
        return f"关闭标签页 {event.get('page', '')}"
    if kind == "checkpoint":
        return f"关键节点「{event.get('label', '')}」"
    if kind == "navigation":
        return f"导航到 {event.get('url', '')}"
    return kind


def _specs(event: dict) -> list[Locator]:
    return click_specs(event)


def _spec_tuples(event: dict) -> list[tuple]:
    return [
        (candidate.kind, candidate.value, candidate.name)
        for candidate in _specs(event)
    ]


def _latest_url(page_events: list[dict], before_t: int) -> str:
    url = ""
    url_t: int | None = None
    for event in page_events:
        event_t = event.get("t")
        if not isinstance(event_t, int) or event_t >= before_t or event.get("type") not in _URL_EVENTS:
            continue
        candidate = str(event.get("url") or "")
        if candidate and (url_t is None or event_t >= url_t):
            url = candidate
            url_t = event_t
    return url


def _late_click_navigation(
    page_events: list[dict], navs: list[dict], prev_user: dict | None, click_t: int, click_url: str
) -> bool:
    if not navs:
        return False
    if prev_user is not None and prev_user.get("type") in ("click", "contextmenu") and click_t - prev_user["t"] <= 5_000:
        return False
    last = max(navs, key=lambda nav: nav["t"])
    if str(last.get("url") or "") != click_url:
        return False
    return _latest_url(page_events, min(nav["t"] for nav in navs)) != click_url


def _navigation_fallbacks(events: list[dict]) -> dict[int, str]:
    fallbacks: dict[int, str] = {}
    by_page: dict[str, list[dict]] = {}
    for event in events:
        page = str(event.get("page") or "")
        if page:
            by_page.setdefault(page, []).append(event)
    for event in events:
        if event.get("type") not in ("click", "contextmenu"):
            continue
        page = str(event.get("page") or "")
        click_t = event.get("t")
        if not page or not isinstance(click_t, int):
            continue
        click_url = str(event.get("url") or "")
        page_events = by_page[page]
        prev_user: dict | None = None
        next_user_t: int | None = None
        forward: list[dict] = []
        backward: list[dict] = []
        for other in page_events:
            other_t = other.get("t")
            if not isinstance(other_t, int):
                continue
            kind = other.get("type")
            if other_t < click_t:
                if kind == "navigation" and other_t >= click_t - 5_000:
                    backward.append(other)
                if kind in _USER_EVENTS and (prev_user is None or other_t >= prev_user["t"]):
                    prev_user = other
            else:
                if kind in _USER_EVENTS and other_t > click_t and (next_user_t is None or other_t < next_user_t):
                    next_user_t = other_t
                if kind == "navigation" and other_t <= click_t + 5_000:
                    forward.append(other)
        if next_user_t is not None:
            forward = [nav for nav in forward if nav["t"] < next_user_t]
        if prev_user is not None:
            backward = [nav for nav in backward if nav["t"] > prev_user["t"]]
        start_url = _latest_url(page_events, click_t)
        fallback = ""
        if forward:
            last_url = str(max(forward, key=lambda nav: nav["t"]).get("url") or "")
            if _is_page_url(last_url) and last_url != start_url:
                fallback = last_url
        if not fallback and start_url and _is_page_url(click_url) and click_url != start_url:
            fallback = click_url
        if not fallback and _is_page_url(click_url) and _late_click_navigation(page_events, backward, prev_user, click_t, click_url):
            fallback = click_url
        if fallback:
            fallbacks[int(event.get("seq", 0))] = fallback
    return fallbacks


def _page_line(page_id: str, url: str = "") -> str:
    if url:
        return f'    page = ensure_page(pages, context, {page_id!r}, {url!r})'
    return f'    page = ensure_page(pages, context, {page_id!r})'


def _wait_lines(specs: list[tuple], indent: str) -> list[str]:
    lines = [f"{indent}target = wait_for_selector(page, ["]
    for spec in specs:
        lines.append(f"{indent}    {spec!r},")
    lines.append(f"{indent}])")
    return lines


def _click_lines(event: dict, page_id: str, fallback_url: str = "") -> list[str]:
    lines = [_page_line(page_id)]
    if is_positional(_specs(event)):
        lines.append("    # ⚠ 定位不稳：只靠临时浮层或页面位置定位，浮层消失或页面结构一变就找不到，建议换成稳定定位")
    specs = _spec_tuples(event)
    if specs:
        if fallback_url:
            lines.append("    try:")
            lines.extend(_wait_lines(specs, "        "))
            lines.append("    except Exception:")
            message = f"未找到「{_event_name(event)}」，直接打开跳转后的地址：{fallback_url}"
            lines.append(f"        print({message!r})")
            lines.append(f"        page.goto({fallback_url!r}, wait_until=\"domcontentloaded\", timeout=TIMEOUT_MS)")
            lines.append("        human_wait(page)")
            lines.append("        return")
        else:
            lines.extend(_wait_lines(specs, "    "))
        lines.append("    human_wait(page)")
        if event.get("type") == "contextmenu":
            lines.append('    target.click(button="right")')
        elif event.get("clicks", 1) > 1:
            lines.append("    target.dblclick()")
        else:
            lines.append("    target.click()")
    else:
        rect = (event.get("el") or {}).get("rect") or {}
        try:
            x = float(rect.get("x", 0)) + float(rect.get("width", 0)) / 2
            y = float(rect.get("y", 0)) + float(rect.get("height", 0)) / 2
        except (TypeError, ValueError):
            return []
        lines.append(f"    # 录制时没有可用定位符，按坐标点击")
        lines.append(f"    page.mouse.click({x}, {y})")
        lines.append("    human_wait(page)")
    return lines


def _input_lines(event: dict, page_id: str) -> list[str]:
    lines = [_page_line(page_id)]
    specs = _spec_tuples(event)
    if not specs:
        return []
    lines.append("    target = wait_for_selector(page, [")
    for spec in specs:
        lines.append(f"        {spec!r},")
    lines.append("    ])")
    lines.append("    human_wait(page)")
    if event.get("masked"):
        label = _event_name(event)
        lines.append(f"    target.fill(secret({label!r}))")
    else:
        lines.append(f"    target.fill({event.get('value', '')!r})")
    return lines


def _change_lines(event: dict, page_id: str) -> list[str]:
    lines = [_page_line(page_id)]
    specs = _spec_tuples(event)
    if not specs:
        return []
    lines.append("    target = wait_for_selector(page, [")
    for spec in specs:
        lines.append(f"        {spec!r},")
    lines.append("    ])")
    lines.append("    human_wait(page)")
    if event.get("checked") is not None:
        lines.append(f"    target.set_checked({bool(event.get('checked'))!r})")
    elif event.get("selectedText"):
        lines.append(f"    target.select_option(label={event['selectedText']!r})")
    elif event.get("files"):
        lines.append(f"    target.set_input_files({event['files']!r})")
    else:
        lines.append(f"    target.fill({event.get('value', '')!r})")
    return lines


def _key_lines(event: dict, page_id: str, key: str) -> list[str]:
    lines = [_page_line(page_id)]
    specs = _spec_tuples(event)
    if specs:
        lines.append("    target = wait_for_selector(page, [")
        for spec in specs:
            lines.append(f"        {spec!r},")
        lines.append("    ])")
        lines.append("    human_wait(page)")
        lines.append(f"    target.press({key!r})")
    else:
        lines.append(f"    page.keyboard.press({key!r})")
        lines.append("    human_wait(page)")
    return lines


def build_steps(
    events: list[dict], base_url: str, start_url: str = ""
) -> tuple[list[Step], dict[str, int], dict[str, str]]:
    echoes = find_echoes(events)
    fallbacks = _navigation_fallbacks(events)
    start_route = _route(start_url or base_url)
    steps: list[Step] = [
        Step(
            "open",
            "打开起始页",
            "p1",
            ["    page = ensure_page(pages, context, 'p1', START_URL)", "    human_wait(page)"],
            seq=events[0].get("seq", 0) if events else 0,
            t=events[0].get("t", 0) if events else 0,
        )
    ]
    skipped: dict[str, int] = {}
    secret_env: dict[str, str] = {}
    used_env: set[str] = set()
    for event in events:
        if event.get("masked") and event.get("seq") not in echoes:
            label = _event_name(event) or "INPUT"
            base = re.sub(r"[^0-9A-Za-z]+", "_", label).strip("_").upper()
            if not base:
                base = str(len(used_env) + 1)
            env = f"JWEAVER_INPUT_{base}"
            suffix = 2
            while env in used_env:
                env = f"JWEAVER_INPUT_{base}_{suffix}"
                suffix += 1
            used_env.add(env)
            secret_env[label] = env

    current_event: dict = {}

    def add(step: Step) -> None:
        step.seq = current_event.get("seq", 0)
        step.t = current_event.get("t", 0)
        steps.append(step)

    last_action_ms: int | None = None
    initial_page = "p1"
    skipped_initial_page = False
    used_pages = {
        str(event.get("page") or initial_page)
        for event in events
        if event.get("type") in _ACTION_KINDS or event.get("type") == "checkpoint"
    }
    for event in events:
        current_event = event
        kind = event.get("type", "")
        page_id = str(event.get("page") or initial_page)
        if kind in _SKIPPED_KINDS:
            continue
        if event.get("seq") in echoes:
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        if kind == "page_open":
            if page_id == initial_page and not skipped_initial_page:
                skipped_initial_page = True
                continue
            if page_id not in used_pages:
                continue
            add(Step("page_open", _title(event), page_id, [
                _page_line(page_id, event.get("url", "")),
                "    human_wait(page)",
            ]))
            last_action_ms = event.get("t")
            continue
        if kind == "page_close":
            add(Step("page_close", _title(event), page_id, [
                f"    page = pages.pop({page_id!r}, None)",
                "    if page is not None:",
                "        page.close()",
            ]))
            last_action_ms = event.get("t")
            continue
        if kind == "checkpoint":
            url = event.get("url", "")
            title = event.get("title", "")
            add(Step("checkpoint", _title(event), page_id, [
                _page_line(page_id),
                f"    checkpoint(page, {event.get('label', '')!r}, expected_url={url!r}, expected_title={title!r})",
            ], checkpoint=True, screenshot=str(event.get("screenshot") or "")))
            continue
        if kind in ("click", "contextmenu"):
            specs = _specs(event)
            unstable = is_positional(specs)
            fallback = fallbacks.get(int(event.get("seq", 0)), "") if specs else ""
            add(Step(
                kind,
                _title(event),
                page_id,
                _click_lines(event, page_id, fallback),
                unstable=unstable,
                fallback_url=fallback,
                screenshot=str(event.get("screenshot") or ""),
                unclear=unstable or _event_name(event) == "图标按钮",
            ))
            last_action_ms = event.get("t")
            continue
        if kind == "input":
            add(Step("input", _title(event), page_id, _input_lines(event, page_id)))
            last_action_ms = event.get("t")
            continue
        if kind == "change":
            add(Step("change", _title(event), page_id, _change_lines(event, page_id)))
            last_action_ms = event.get("t")
            continue
        if kind == "enter":
            add(Step("enter", _title(event), page_id, _key_lines(event, page_id, "Enter")))
            last_action_ms = event.get("t")
            continue
        if kind == "escape":
            add(Step("escape", _title(event), page_id, _key_lines(event, page_id, "Escape")))
            last_action_ms = event.get("t")
            continue
        if kind == "scroll":
            x, y = _int(event.get("x", 0)), _int(event.get("y", 0))
            add(Step("scroll", _title(event), page_id, [
                _page_line(page_id),
                f"    page.evaluate({'window.scrollTo(%d, %d)' % (x, y)!r})",
                "    human_wait(page)",
            ]))
            last_action_ms = event.get("t")
            continue
        if kind == "navigation":
            url = event.get("url", "")
            if not _is_page_url(url):
                continue
            if _route(url) == start_route:
                continue

            if last_action_ms is not None and isinstance(event.get("t"), int) and event["t"] - last_action_ms <= 2000:
                continue
            add(Step("navigation", _title(event), page_id, [
                _page_line(page_id),
                f"    target_url = {url!r}",
                "    if page_route(page.url) != page_route(target_url):",
                '        page.goto(target_url, wait_until="domcontentloaded", timeout=TIMEOUT_MS)',
                "    human_wait(page)",
            ]))
            continue
        skipped[kind] = skipped.get(kind, 0) + 1

    return steps, skipped, secret_env


def build_dialog_plan(
    events: list[dict], used_env: set[str] | None = None
) -> tuple[list[dict], dict[str, str]]:
    plan: list[dict] = []
    secret_env: dict[str, str] = {}
    open_dialogs: dict[str, dict] = {}
    taken = set(used_env or ())
    for event in events:
        kind = event.get("type")
        page = str(event.get("page") or "")
        if kind == "dialog_open":
            open_dialogs[page] = event
            continue
        if kind != "dialog_close":
            continue
        opener = open_dialogs.pop(page, {})
        entry = {
            "type": str(opener.get("dialogType") or ""),
            "message": str(opener.get("message") or ""),
            "accept": bool(event.get("accepted")),
            "input": str(event.get("userInput") or ""),
            "input_label": "",
        }
        if entry["input"] == "******":
            label = f"弹窗 {len(plan) + 1}"
            env = f"JWEAVER_INPUT_DIALOG_{len(plan) + 1}"
            suffix = 2
            while env in taken:
                env = f"JWEAVER_INPUT_DIALOG_{len(plan) + 1}_{suffix}"
                suffix += 1
            taken.add(env)
            secret_env[label] = env
            entry["input"] = ""
            entry["input_label"] = label
        plan.append(entry)
    return plan, secret_env


def _format_dialogs(dialogs: list[dict]) -> str:
    if not dialogs:
        return "[]"
    lines = ["["]
    for entry in dialogs:
        lines.append("    {")
        for key in ("type", "message", "accept", "input", "input_label"):
            lines.append(f"        {key!r}: {entry.get(key, '')!r},")
        lines.append("    },")
    lines.append("]")
    return "\n".join(lines)


def _format_checkpoints(checkpoints: list[dict]) -> str:
    if not checkpoints:
        return "[]"
    lines = ["["]
    for entry in checkpoints:
        lines.append("    {")
        for key in ("label", "url", "title", "texts"):
            value = entry.get(key, [] if key == "texts" else "")
            lines.append(f"        {key!r}: {value!r},")
        lines.append("    },")
    lines.append("]")
    return "\n".join(lines)


_TEXT_MIN = 2
_TEXT_MAX = 40
_CHECKPOINT_TEXTS = 8
_VOLATILE_TEXT = re.compile(r"\d")
_WORD_TEXT = re.compile(r"[^\W\d_]", re.UNICODE)


class _SnapshotTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = " ".join(data.split())
        if (
            _TEXT_MIN <= len(text) <= _TEXT_MAX
            and not _VOLATILE_TEXT.search(text)
            and _WORD_TEXT.search(text)
            and text not in self.texts
        ):
            self.texts.append(text)


def extract_snapshot_texts(html: str) -> list[str]:
    parser = _SnapshotTextParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass
    return parser.texts


def _snapshot_html(events: list[dict], index: int, session_dir: Path) -> str:
    for event in reversed(events[:index]):
        dom = str(event.get("dom") or "")
        if not dom:
            continue
        try:
            content = (session_dir / dom).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if content:
            return content
    return ""


def checkpoint_key_texts(events: list[dict], session_dir: str | Path) -> list[dict]:
    directory = Path(session_dir)
    items: list[dict] = []
    previous: set[str] = set()
    for index, event in enumerate(events):
        if event.get("type") != "checkpoint":
            continue
        if isinstance(event.get("visibleLines"), list):
            texts = _visible_text_candidates(event["visibleLines"])
        else:
            html = _snapshot_html(events, index, directory)
            texts = extract_snapshot_texts(html) if html else []
        chosen = _choose_key_texts(texts, previous)
        items.append({
            "label": str(event.get("label") or ""),
            "url": str(event.get("url") or ""),
            "title": str(event.get("title") or ""),
            "texts": chosen,
        })
        previous = set(texts)
    return items


def _visible_text_candidates(lines: list) -> list[str]:
    texts: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        text = str(raw or "").strip()
        if text in seen or not is_key_text(text):
            continue
        seen.add(text)
        texts.append(text)
    return texts


def _choose_key_texts(texts: list[str], previous: set[str]) -> list[str]:
    chosen = [text for text in texts if text not in previous][:_CHECKPOINT_TEXTS]
    if len(chosen) < _CHECKPOINT_TEXTS:
        chosen_set = set(chosen)
        for text in texts:
            if text in chosen_set:
                continue
            chosen.append(text)
            chosen_set.add(text)
            if len(chosen) == _CHECKPOINT_TEXTS:
                break
    return chosen


def _int(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


_HEADER = '''#!/usr/bin/env python3
"""jweaver 自动生成的 Playwright 脚本。

会话：{session_id}
生成时间：{generated_at}
运行：python {script_name}
依赖：pip install playwright

说明：
- 默认连接正在运行的 jweaver 浏览器（CDP_ENDPOINT）。
- 把 CDP_ENDPOINT 留空，脚本会自己启动一个浏览器（HEADLESS 生效）。
- 每一步都先按优先级找元素（wait_for_selector），再做随机等待。
- BASE_URL 是站点地址（去掉查询参数和 # 路由），只作参考；START_URL 是第 1 步打开的起始页，保留 # 路由。
- 关键节点会断言 URL/标题并截图；失败时自动截图并给出清晰报错。
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

# ============================ 配置 ============================
CDP_ENDPOINT = {cdp_endpoint!r}
BASE_URL = {base_url!r}
START_URL = {start_url!r}
TIMEOUT_MS = 10_000
HEADLESS = {headless!r}
WAIT_MIN = {wait_min!r}
WAIT_MAX = {wait_max!r}
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts" / time.strftime("%Y%m%d_%H%M%S")
SECRET_ENV = {secret_env!r}
DIALOGS = {dialogs}
CHECKPOINTS = {checkpoints}
DESCRIPTIONS = {{}}
# =============================================================

CHECKPOINT_RUNS = []
DIALOG_SEEN = []
DIALOG_ERRORS = []
DIALOG_PAGE = None


def safe_name(text):
    return re.sub(r'[\\\\/:*?"<>|\\x00-\\x1f\\s]+', "_", str(text)).strip("._")[:40] or "checkpoint"


def human_wait(page):
    seconds = random.uniform(WAIT_MIN, WAIT_MAX)
    page.wait_for_timeout(seconds * 1000)
    return seconds


def unexpected_dialog(dialog, index, expected=None):
    global DIALOG_PAGE
    message = f"录制里没有这个弹窗：{{dialog.type}}: {{dialog.message}}"
    if expected is not None:
        message += f"（录制里第 {{index + 1}} 个是 {{expected.get('type')}}: {{expected.get('message')}}）"
    print(message, file=sys.stderr)
    DIALOG_ERRORS.append(message)
    DIALOG_PAGE = dialog.page
    try:
        dialog.dismiss()
    except Exception:
        pass


def handle_dialog(dialog):
    global DIALOG_PAGE
    if DIALOG_ERRORS:
        try:
            dialog.dismiss()
        except Exception:
            pass
        return
    index = len(DIALOG_SEEN)
    entry = DIALOGS[index] if index < len(DIALOGS) else None
    if entry is None:
        unexpected_dialog(dialog, index)
        return
    if entry.get("type") and dialog.type != entry["type"]:
        unexpected_dialog(dialog, index, entry)
        return
    if entry.get("message") and dialog.message != entry["message"]:
        unexpected_dialog(dialog, index, entry)
        return
    DIALOG_SEEN.append(dialog.type)
    accept = bool(entry.get("accept"))
    print(f"[弹窗] {{dialog.type}}: {{dialog.message}} → {{'确定' if accept else '取消'}}")
    try:
        if dialog.type == "prompt" and accept:
            label = entry.get("input_label") or ""
            dialog.accept(secret(label) if label else str(entry.get("input") or ""))
        elif accept:
            dialog.accept()
        else:
            dialog.dismiss()
    except Exception as exc:
        DIALOG_ERRORS.append(f"处理弹窗失败：{{exc}}")
        DIALOG_PAGE = dialog.page
        try:
            dialog.dismiss()
        except Exception:
            pass


def page_route(url):
    parts = url.split("#", 1)
    return parts[0].split("?", 1)[0] + ("#" + parts[1] if len(parts) > 1 else "")


def ensure_page(pages, context, page_id, url=""):
    page = pages.get(page_id)
    if page is None:
        page = context.new_page()
        page.set_default_timeout(TIMEOUT_MS)
        page.on("dialog", handle_dialog)
        pages[page_id] = page
        if url:
            page.goto(url, wait_until="domcontentloaded", timeout=TIMEOUT_MS)
    return page


def make_locator(page, spec):
    kind, value, name = spec
    if kind == "role":
        return page.get_by_role(value, name=name, exact=True)
    if kind == "label":
        return page.get_by_label(value, exact=True)
    if kind == "placeholder":
        return page.get_by_placeholder(value, exact=True)
    if kind == "title":
        return page.get_by_title(value, exact=True)
    if kind == "testid":
        if name == "data-testid":
            return page.get_by_test_id(value)
        return page.locator(f"[{{name}}={{json.dumps(value)}}]")
    if kind == "data":
        return page.locator(f"[{{name}}={{json.dumps(value)}}]")
    if kind == "text":
        return page.get_by_text(value, exact=True)
    if kind == "css":
        return page.locator(value)
    if kind == "item":
        row = page.locator(value["row"]).filter(has_text=value["text"])
        return make_locator(row, value["target"])
    if kind == "xpath":
        return page.locator("xpath=" + value)
    raise ValueError(f"未知定位方式：{{kind}}")


def wait_for_selector(page, specs):
    """按优先级尝试定位符，返回第一个可见的 locator。"""
    errors = []
    for spec in specs:
        try:
            locator = make_locator(page, spec).filter(visible=True).first
            locator.wait_for(state="visible", timeout=TIMEOUT_MS)
            return locator
        except Exception as exc:
            errors.append(f"{{spec[0]}}: {{exc}}")
    raise RuntimeError("元素未出现（已按优先级尝试 %d 种定位方式）：%s" % (len(specs), "; ".join(errors)))


def secret(label):
    env = SECRET_ENV.get(label)
    if not env:
        raise RuntimeError(f"录制时这个输入被打了码：{{label!r}}")
    value = os.environ.get(env, "")
    if not value:
        raise RuntimeError(f"请先设置环境变量 {{env}}（录制时输入已打码，脚本不保存明文）")
    return value


def screenshot_failure(page, step):
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    path = ARTIFACTS_DIR / f"failed_{{step:02d}}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
    except Exception:
        return None
    return path


def settle(page, expected_url, expected_title):
    deadline = time.time() + TIMEOUT_MS / 1000
    while True:
        url_ok = not expected_url or page.url.split("?", 1)[0].startswith(expected_url.split("?", 1)[0])
        try:
            title_ok = not expected_title or page.title() == expected_title
        except Exception:
            title_ok = False
        if (url_ok and title_ok) or time.time() >= deadline:
            return
        page.wait_for_timeout(100)


def checkpoint(page, label, expected_url="", expected_title=""):
    settle(page, expected_url, expected_title)
    actual_url = page.url
    if expected_url and not actual_url.split("?", 1)[0].startswith(expected_url.split("?", 1)[0]):
        raise AssertionError(f"关键节点「{{label}}」URL 不符：期望 {{expected_url}}，实际 {{actual_url}}")
    if expected_title and page.title() != expected_title:
        raise AssertionError(f"关键节点「{{label}}」标题不符：期望 {{expected_title!r}}，实际 {{page.title()!r}}")
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    path = ARTIFACTS_DIR / f"{{len(CHECKPOINT_RUNS) + 1:02d}}_{{safe_name(label)}}.png"
    page.screenshot(path=str(path), full_page=False)
    CHECKPOINT_RUNS.append({{"label": label, "screenshot": str(path), "url": actual_url}})
    print(f"[关键节点] {{label}} → {{path}}")
    return str(path)


def connect(pw):
    if CDP_ENDPOINT:
        browser = pw.chromium.connect_over_cdp(CDP_ENDPOINT, no_defaults=True)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        return browser, context, False
    browser = pw.chromium.launch(headless=HEADLESS)
    return browser, browser.new_context(), True


def run_step(number, title, func, pages, context, screenshot=""):
    print(f"[步骤 {{number}}] {{title}}")
    if screenshot:
        print(f"录制截图：{{screenshot}}")
    try:
        func(pages, context)
    except Exception as exc:
        page = DIALOG_PAGE or next(reversed(pages.values()), None)
        shot = screenshot_failure(page, number) if page else None
        print(f"步骤 {{number}} 失败：{{exc}}", file=sys.stderr)
        if shot:
            print(f"失败截图：{{shot}}", file=sys.stderr)
        raise SystemExit(1)
    if DIALOG_ERRORS:
        page = DIALOG_PAGE or next(reversed(pages.values()), None)
        shot = screenshot_failure(page, number) if page else None
        if shot:
            print(f"弹窗截图：{{shot}}", file=sys.stderr)
        raise SystemExit(1)
'''

_FOOTER = '''

STEPS = [
{step_list}
]


def main() -> int:
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser, context, own = connect(pw)
        pages = {{}}
        try:
            for number, title, func, screenshot in STEPS:
                run_step(number, title, func, pages, context, screenshot)
            print(f"完成：{{len(STEPS)}} 步，{{len(CHECKPOINT_RUNS)}} 个关键节点；证据在 {{ARTIFACTS_DIR}}")
            return 0
        finally:
            if own:
                browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
'''


def render_script(
    *,
    session_id: str,
    script_name: str,
    steps: list[Step],
    base_url: str,
    start_url: str,
    cdp_endpoint: str,
    wait_min: float,
    wait_max: float,
    headless: bool,
    secret_env: dict[str, str],
    skipped: dict[str, int],
    dialogs: list[dict],
    checkpoints: list[dict] | None = None,
) -> str:
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    header = _HEADER.format(
        session_id=session_id,
        generated_at=generated_at,
        script_name=script_name,
        cdp_endpoint=cdp_endpoint,
        base_url=base_url,
        start_url=start_url,
        wait_min=wait_min,
        wait_max=wait_max,
        headless=headless,
        secret_env=secret_env,
        dialogs=_format_dialogs(dialogs),
        checkpoints=_format_checkpoints(checkpoints or []),
    )
    functions: list[str] = []
    step_list: list[str] = []
    for index, step in enumerate(steps, 1):
        function_name = f"step_{index:02d}"
        comment = f"    # 步骤 {index}：{step.title}  (seq={step.seq}, {report.fmt_clock(step.t)})"
        screenshot = step.screenshot if step.unclear else ""
        functions.append(f"def {function_name}(pages, context):")
        if screenshot:
            functions.append(f"    # 录制截图：{screenshot}")
        functions.append(comment)
        if step.fallback_url:
            functions.append(f"    # 点击后页面会跳转；目标找不到时直接打开 {step.fallback_url}")
        functions.extend(step.lines or ["    pass"])
        functions.append("")
        functions.append("")
        step_list.append(f"    ({index}, {step.title!r}, {function_name}, {screenshot!r}),")
    skipped_note = ""
    if skipped:
        skipped_note = (
            "\n# 未生成动作的事件（录制里出现，但回放时不需要单独执行）：\n"
            + "\n".join(f"# - {kind}: {count} 条" for kind, count in sorted(skipped.items()))
            + "\n"
        )
    return (
        header
        + "\n\n"
        + "\n".join(functions)
        + skipped_note
        + _FOOTER.format(step_list="\n".join(step_list))
    )


def generate_script(
    session_dir: str | Path,
    output: str | Path | None = None,
    base_url: str | None = None,
    cdp_endpoint: str | None = None,
    wait_min: float = 0.6,
    wait_max: float = 1.8,
    headless: bool = False,
) -> dict:
    directory = Path(session_dir).expanduser()
    events = report.read_events(directory)
    if not events:
        raise ValueError(f"{directory} 里没有 {report.EVENTS_FILE}，这不是一个录制会话目录")
    manifest = report.build_manifest(directory)
    if base_url is None:
        start_url = _initial_url(events)
        base_url = _base_url(start_url)
    else:
        start_url = base_url
    if not base_url:
        raise ValueError("无法确定起始页，请用 --base-url 指定")
    if wait_min < 0 or wait_max < wait_min:
        raise ValueError("随机等待范围不合法：需要 0 <= wait_min <= wait_max")
    steps, skipped, secret_env = build_steps(events, base_url, start_url)
    dialogs, dialog_env = build_dialog_plan(events, set(secret_env.values()))
    secret_env.update(dialog_env)
    for step in steps:
        if step.screenshot and not (directory / step.screenshot).is_file():
            step.screenshot = ""
    checkpoints = checkpoint_key_texts(events, directory)
    unclear_steps = {
        index: step.screenshot
        for index, step in enumerate(steps, 1)
        if step.unclear and step.screenshot
    }
    script_path = Path(output).expanduser() if output else directory / DEFAULT_OUTPUT_NAME
    if script_path.is_dir():
        script_path = script_path / DEFAULT_OUTPUT_NAME
    script_path.parent.mkdir(parents=True, exist_ok=True)
    code = render_script(
        session_id=manifest["session_id"],
        script_name=script_path.name,
        steps=steps,
        base_url=base_url,
        start_url=start_url,
        cdp_endpoint=cdp_endpoint or "http://127.0.0.1:9821",
        wait_min=wait_min,
        wait_max=wait_max,
        headless=headless,
        secret_env=secret_env,
        dialogs=dialogs,
        skipped=skipped,
        checkpoints=checkpoints,
    )
    compile(code, str(script_path), "exec")
    script_path.write_text(code, encoding="utf-8")
    return {
        "session_id": manifest["session_id"],
        "session_dir": str(directory),
        "script": str(script_path),
        "base_url": base_url,
        "start_url": start_url,
        "cdp_endpoint": cdp_endpoint or "http://127.0.0.1:9821",
        "steps": len(steps),
        "checkpoints": sum(1 for step in steps if step.checkpoint),
        "unstable_steps": [index for index, step in enumerate(steps, 1) if step.unstable],
        "unclear_steps": unclear_steps,
        "skipped": skipped,
    }


__all__ = [
    "Step",
    "build_steps",
    "checkpoint_key_texts",
    "extract_snapshot_texts",
    "generate_script",
    "render_script",
]
