from __future__ import annotations

import json
import re
from dataclasses import dataclass

_UNSTABLE_ID = re.compile(
    r"(^:r\d+:?$|^react-|^radix-|^mui-|^headlessui-|^ember|^ng-|^mat-|^cdk-"
    r"|^\$|^uuid|[0-9a-f]{8}-[0-9a-f]{4}-|\d{6,})"
)
_MAX_TEXT = 60
_NAMED_ROLES = {"button", "link", "heading", "option", "menuitem", "tab", "checkbox", "radio"}
_TEST_ID_ATTRS = ("data-testid", "data-test-id", "data-test")
_SKIP_DATA_ATTRS = set(_TEST_ID_ATTRS) | {"data-reactid", "data-reactroot"}


@dataclass(frozen=True)
class Locator:
    kind: str
    value: str
    name: str = ""


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _css_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def clean_select_label(label: str, text: object) -> str:
    options = " ".join(str(text or "").split())
    if not options:
        return label
    cleaned = " ".join(label.split())
    if options in cleaned:
        cleaned = cleaned.replace(options, "")
    return " ".join(cleaned.split())


def _attr_selector(attr: str, value: str) -> str:
    return f"[{attr}={_css_string(value)}]"


def _accessible_name(el: dict) -> str:
    for key in ("label", "ariaLabel"):
        value = (el.get(key) or "").strip()
        if value:
            if el.get("tag") == "select":
                value = clean_select_label(value, el.get("text"))
            if value:
                return value
    role = el.get("role") or ""
    text = (el.get("text") or "").strip()
    if role in _NAMED_ROLES:
        return text
    return ""


def _xpath_from_path(path: str) -> str:
    if not path:
        return ""
    parts = [part.strip() for part in path.split(">") if part.strip()]
    translated: list[str] = []
    for part in parts:
        if part.startswith("#"):
            translated.append(f'*[@id="{part[1:]}"]')
            continue
        match = re.match(r"^([A-Za-z][\w-]*)(?::nth-of-type\((\d+)\))?$", part)
        if not match:
            return ""
        tag, index = match.group(1), match.group(2)
        translated.append(f"{tag}[{index}]" if index else tag)
    return "//" + "/".join(translated)


def locator_candidates(event: dict) -> list[Locator]:
    el = event.get("el")
    if not isinstance(el, dict) or not el.get("tag"):
        return []
    attrs = el.get("attrs") if isinstance(el.get("attrs"), dict) else {}
    role = el.get("role") or ""
    text = (el.get("text") or "").strip()
    out: list[Locator] = []

    def add(kind: str, value: str, name: str = "") -> None:
        value = value.strip()
        if not value:
            return
        candidate = Locator(kind, value, name)
        if candidate not in out:
            out.append(candidate)

    named = _accessible_name(el)
    if role and named:
        add("role", role, named)
    for key, kind in (("label", "label"), ("ariaLabel", "label"), ("placeholder", "placeholder")):
        value = (el.get(key) or "").strip()
        if value:
            add(kind, value)

    for attr in _TEST_ID_ATTRS:
        value = attrs.get(attr)
        if value:
            add("testid", value, attr)

    for attr, value in sorted(attrs.items()):
        if not attr.startswith("data-") or attr in _SKIP_DATA_ATTRS:
            continue
        if value and len(str(value)) <= 120:
            add("data", str(value), attr)

    if text and len(text) <= _MAX_TEXT and not text.endswith("..."):
        add("text", text)

    element_id = el.get("id") or ""
    if element_id and not _UNSTABLE_ID.search(element_id) and not re.search(r"\s", element_id):
        add("css", f"#{element_id}")

    css = el.get("css") or ""
    if css:
        add("css", css)

    xpath = _xpath_from_path(el.get("path") or "")
    if xpath:
        add("xpath", xpath)

    return out[:8]


def suggest_locators(event: dict) -> list[str]:
    out: list[str] = []
    for candidate in locator_candidates(event):
        if candidate.kind == "role":
            text = f"role={candidate.value}[name={_quote(candidate.name)}]"
        elif candidate.kind == "label":
            text = f"label={_quote(candidate.value)}"
        elif candidate.kind == "placeholder":
            text = f"placeholder={_quote(candidate.value)}"
        elif candidate.kind == "testid":
            text = _attr_selector(candidate.name, candidate.value)
        elif candidate.kind == "data":
            text = _attr_selector(candidate.name, candidate.value)
        elif candidate.kind == "text":
            text = f"text={_quote(candidate.value)}"
        elif candidate.kind == "css":
            text = f"css={candidate.value}" if not candidate.value.startswith("#") else candidate.value
        else:
            text = f"xpath={candidate.value}"
        if text not in out:
            out.append(text)
    return out[:5]


__all__ = ["Locator", "clean_select_label", "locator_candidates", "suggest_locators"]
