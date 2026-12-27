from __future__ import annotations

import re

from .config import Config
from .locators import make_locator

_KINDS = {"text", "xpath", "css", "role", "title", "label", "placeholder", "testid", "data"}


def parse_spec(parts: list[str]) -> tuple:
    if not parts:
        raise ValueError("缺少定位方式，例如 jw probe text ods")
    kind, values = parts[0], parts[1:]
    if kind not in _KINDS:
        raise ValueError(f"未知定位方式：{kind}；可用：{', '.join(sorted(_KINDS))}")
    if kind == "role":
        if len(values) not in (1, 2):
            raise ValueError("role 用法：jw probe role <角色> [名称]")
        return ("role", values[0], values[1] if len(values) == 2 else None)
    if kind == "testid":
        if len(values) not in (1, 2):
            raise ValueError("testid 用法：jw probe testid <值> [属性名]")
        return ("testid", values[0], values[1] if len(values) == 2 else "data-testid")
    if kind == "data":
        if len(values) != 2:
            raise ValueError("data 用法：jw probe data <值> <属性名>")
        return ("data", values[0], values[1])
    if len(values) != 1:
        raise ValueError(f"{kind} 只需要一个值")
    return (kind, values[0], "")


def pick_page(context, hint: str = ""):
    pages = [page for page in context.pages if not page.is_closed()]
    if not pages:
        raise RuntimeError("浏览器里没有打开的标签页")
    if hint:
        for page in pages:
            try:
                if hint in page.url:
                    return page
            except Exception:
                continue
        if re.fullmatch(r"p[1-9]\d*", hint):
            index = int(hint[1:]) - 1
            if index < len(pages):
                return pages[index]
        raise ValueError(f"没有匹配的标签页：{hint}")
    for page in pages:
        try:
            if page.evaluate("document.visibilityState") == "visible":
                return page
        except Exception:
            continue
    return pages[0]


def probe_locator(page, spec: tuple) -> dict:
    locator = make_locator(page, spec)
    matches = locator.count()
    visible = locator.filter(visible=True)
    visible_count = visible.count()
    result = {
        "conclusion": "",
        "matches": matches,
        "visible": visible_count,
        "first_visible": None,
        "hit": None,
        "blocked_by": None,
    }
    if matches == 0:
        result["conclusion"] = "没找到"
        return result
    if visible_count == 0:
        result["conclusion"] = "找到了但在可视区域外"
        return result
    first = visible.first
    box = first.bounding_box()
    if box is None:
        result["conclusion"] = "找到了但在可视区域外"
        return result
    viewport = page.evaluate("() => ({width: window.innerWidth, height: window.innerHeight})")
    center_x = box["x"] + box["width"] / 2
    center_y = box["y"] + box["height"] / 2
    in_viewport = 0 <= center_x <= viewport["width"] and 0 <= center_y <= viewport["height"]
    result["first_visible"] = {
        "tag": first.evaluate("el => el.tagName.toLowerCase()"),
        "text": str(first.evaluate("el => ((el.innerText || el.textContent || '') + '').trim()"))[:80],
        "x": box["x"],
        "y": box["y"],
        "width": box["width"],
        "height": box["height"],
        "in_viewport": in_viewport,
    }
    handle = first.element_handle()
    result["hit"] = page.evaluate(
        """([target, x, y]) => {
            const el = document.elementFromPoint(x, y);
            if (!el) return {tag: '', 'class': '', is_target: false};
            return {
                tag: el.tagName.toLowerCase(),
                'class': el.getAttribute('class') || '',
                is_target: el === target || target.contains(el),
            };
        }""",
        [handle, center_x, center_y],
    ) if handle else {"tag": "", "class": "", "is_target": False}
    if not result["hit"]["is_target"]:
        result["blocked_by"] = (
            f"{result['hit']['tag']}.{result['hit']['class']}"
            if result["hit"]["class"] else result["hit"]["tag"]
        )
    if visible_count > 1:
        result["conclusion"] = "匹配到多个可见的"
    elif not in_viewport:
        result["conclusion"] = "找到了但在可视区域外"
    elif not result["hit"]["is_target"]:
        result["conclusion"] = "找到了但被挡住"
    else:
        result["conclusion"] = "找得到，可以点"
    return result


def run_probe(cfg: Config, parts: list[str], page_hint: str = "") -> dict:
    spec = parse_spec(parts)
    from playwright.sync_api import sync_playwright

    try:
        manager = sync_playwright()
    except Exception as exc:
        raise RuntimeError(_connect_error(cfg, exc)) from exc
    with manager as pw:
        try:
            connected = pw.chromium.connect_over_cdp(cfg.cdp_url, no_defaults=True)
        except Exception as exc:
            raise RuntimeError(_connect_error(cfg, exc)) from exc
        context = connected.contexts[0] if connected.contexts else connected.new_context()
        page = pick_page(context, page_hint)
        return probe_locator(page, spec)


def _connect_error(cfg: Config, exc: Exception) -> str:
    return f"无法连接 jweaver 浏览器（{cfg.cdp_url}）：{exc}。请先 `jw launch`。"
