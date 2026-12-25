"""把一条录制事件翻译成几条 Playwright 定位建议，按「稳定程度」从高到低排序。

思路：优先找「业务含义稳定」的线索（测试标识、字段标签、角色+名称），
其次才是容易变的 id、文案，最后用结构路径兜底。
"""
from __future__ import annotations

import json
import re

# 看起来像框架自动生成的 id：每次渲染都可能变，不适合当定位依据
_UNSTABLE_ID = re.compile(
    r"(^:r\d+:?$|^react-|^radix-|^mui-|^headlessui-|^ember|^ng-|^mat-|^cdk-"
    r"|^\$|^uuid|[0-9a-f]{8}-[0-9a-f]{4}-|\d{6,})"
)
_MAX_TEXT = 60
_NAMED_ROLES = {"button", "link", "heading", "option", "menuitem", "tab", "checkbox", "radio"}
_TEST_ID_ATTRS = ("data-testid", "data-test-id", "data-test")


def _quote(value: str) -> str:
    """Playwright 精确匹配写法：name="提交"，与 JSON 字符串转义规则一致。"""
    return json.dumps(value, ensure_ascii=False)


def _css_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # CSS 字符串字面量同样兼容


def suggest_locators(event: dict) -> list[str]:
    """返回 0~5 条建议；第一条是最推荐用的。"""
    el = event.get("el")
    if not isinstance(el, dict) or not el.get("tag"):
        return []
    attrs = el.get("attrs") if isinstance(el.get("attrs"), dict) else {}
    role = el.get("role") or ""
    text = (el.get("text") or "").strip()
    named = (el.get("ariaLabel") or el.get("label") or "").strip()

    out: list[str] = []

    def add(candidate: str | None) -> None:
        if candidate and candidate not in out:
            out.append(candidate)

    # 1. 测试标识：最稳定
    for key in _TEST_ID_ATTRS:
        value = attrs.get(key)
        if value:
            add(f"[{key}={_css_string(value)}]")
            break

    # 2. 表单控件的「可访问名称」
    for attr, prefix in (("label", "label"), ("ariaLabel", "aria-label"), ("placeholder", "placeholder")):
        value = (el.get(attr) or "").strip()
        if value:
            add(f"{prefix}={_quote(value)}")

    # 3. 角色 + 名称
    if role:
        name = named or (text if role in _NAMED_ROLES else "")
        if name:
            add(f"role={role}[name={_quote(name)}]")

    # 4. 看起来稳定的 id
    element_id = el.get("id") or ""
    if element_id and not _UNSTABLE_ID.search(element_id):
        add(f"#{element_id}")

    # 5. 可点击/带名称元素的短文案（精确匹配）
    if text and len(text) <= _MAX_TEXT and not text.endswith("..."):
        add(f"text={_quote(text)}")

    # 6. 兜底：录制时能唯一定位的 CSS，再不行用结构路径
    fallback = el.get("css") or el.get("path")
    if fallback:
        add(f"css={fallback}")

    return out[:5]


__all__ = ["suggest_locators"]
