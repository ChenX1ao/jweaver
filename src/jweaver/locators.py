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
_STABLE_KINDS = {"role", "label", "placeholder", "title", "testid", "data", "item"}
_OVERLAY_CLASS = re.compile(r"tooltip|popover|popconfirm|dropdown|modal|drawer|message|notification|overlay", re.IGNORECASE)
_ICON_PREFIX = re.compile(r"^(?:icon|ic|i|sprite)[-_]", re.IGNORECASE)
_SVG_TAGS = {
    "svg", "g", "use", "rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan",
    "title", "symbol", "defs", "clippath", "mask", "pattern", "marker", "lineargradient", "radialgradient",
    "stop", "filter", "image", "foreignobject",
}


def is_stable_class(name: str) -> bool:
    for segment in re.split(r"[-_]", name):
        if re.match(r"^(?:css|jsx|emotion|sc|jss)(?:$|[-_])", segment):
            return False
        if re.search(r"(?=.*\d)[0-9a-f]{6,}$", segment) or re.search(r"(?=.*[a-z])(?=.*[A-Z])(?=.*\d)", segment):
            return False
        if re.match(r"^\d[a-z0-9]{4,}$", segment):
            return False
        if re.search(r"\d{4,}", segment):
            return False
    return bool(name)


def stable_css(selector: str) -> bool:
    if selector.startswith("#"):
        return not _UNSTABLE_ID.search(selector[1:])
    if "[" in selector:
        return True
    classes = re.findall(r"\.([\w-]+)", selector)
    return bool(classes) and all(is_stable_class(name) and not _OVERLAY_CLASS.search(name) for name in classes)


def is_stable(candidate: Locator) -> bool:
    if candidate.kind in _STABLE_KINDS:
        return True
    return candidate.kind == "css" and stable_css(candidate.value)


def is_positional(candidates: list[Locator]) -> bool:
    return all(
        candidate.kind == "xpath" or (candidate.kind == "css" and not stable_css(candidate.value))
        for candidate in candidates
    )


def icon_name(el: dict) -> str:
    href = el.get("href")
    if not isinstance(href, str):
        attrs = el.get("attrs") if isinstance(el.get("attrs"), dict) else {}
        href = (attrs.get("href") or attrs.get("xlink:href") or "") if isinstance(attrs, dict) else ""
    name = str(href or "").split("#", 1)[-1].split("/")[-1]
    name = _ICON_PREFIX.sub("", name)
    return re.sub(r"[-_]+", " ", name).strip()


def owner_name(owner: dict) -> str:
    for key in ("ariaLabel", "text", "title"):
        value = str(owner.get(key) or "").strip()
        if value:
            return value
    return ""


def element_name(el: dict, owner: dict | None = None) -> str:
    for key in ("label", "ariaLabel", "text", "title", "placeholder"):
        value = (el.get(key) or "").strip()
        if value:
            if key == "label" and el.get("tag") == "select":
                value = clean_select_label(value, el.get("text"))
            if value:
                return value
    if isinstance(owner, dict):
        name = owner_name(owner)
        if name:
            return name
    return icon_name(el)


def owner_candidates(owner: dict) -> list[Locator]:
    out: list[Locator] = []
    role = owner.get("role") or ""
    name = owner_name(owner)
    if role and name:
        out.append(Locator("role", role, name))
    for key in ("ariaLabel", "title"):
        value = str(owner.get(key) or "").strip()
        if value:
            out.append(Locator("label" if key == "ariaLabel" else "title", value))
    attrs = owner.get("attrs") if isinstance(owner.get("attrs"), dict) else {}
    for attr in _TEST_ID_ATTRS:
        if attrs.get(attr):
            out.append(Locator("testid", str(attrs[attr]), attr))
    for attr, value in sorted(attrs.items()):
        if attr.startswith("data-") and attr not in _SKIP_DATA_ATTRS and value:
            out.append(Locator("data", str(value), attr))
    element_id = owner.get("id") or ""
    if element_id and not _UNSTABLE_ID.search(element_id) and not re.search(r"\s", element_id):
        out.append(Locator("css", f"#{element_id}"))
    classes = [name for name in str(owner.get("cls") or "").split() if is_stable_class(name)]
    if classes:
        out.append(Locator("css", "." + ".".join(classes)))
    return list(dict.fromkeys(out))


def item_candidate(item: dict, specs: list[Locator]) -> Locator | None:
    target = next((candidate for candidate in specs if candidate.kind != "xpath"), None)
    text = str(item.get("text") or "").strip()
    if text.endswith("..."):
        text = text[:-3].strip()
    row = _row_selector(item)
    if target is None or not text or not row:
        return None
    return Locator("item", {"row": row, "text": text, "target": (target.kind, target.value, target.name)})


def _row_selector(item: dict) -> str:
    path = str(item.get("path") or "")
    if path:
        parts = path.split(" > ")
        parts[-1] = re.sub(r":nth-of-type\(\d+\)$", "", parts[-1])
        return " > ".join(parts)
    tag = str(item.get("tag") or "")
    role = str(item.get("role") or "")
    return tag if tag in ("tr", "li") else (f'[role="{role}"]' if role else tag)


def click_specs(event: dict) -> list[Locator]:
    own = locator_candidates(event)
    owner = event.get("owner")
    merged = own if not isinstance(owner, dict) else list(dict.fromkeys(owner_candidates(owner) + own))
    item = event.get("item")
    if isinstance(item, dict):
        scoped = item_candidate(item, merged)
        if scoped is not None:
            merged = [scoped] + merged
    return sorted(merged, key=lambda candidate: candidate.kind == "xpath")


def unstable_clicks(events: list[dict]) -> set[int]:
    return {
        event["seq"]
        for event in events
        if event.get("type") in ("click", "contextmenu")
        and isinstance(event.get("seq"), int)
        and is_positional(click_specs(event))
    }


@dataclass(frozen=True)
class Locator:
    kind: str
    value: str | dict
    name: str = ""


def _quote(value: str) -> str:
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
    return f"[{attr}={_quote(value)}]"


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
        if tag.lower() in _SVG_TAGS:
            tag = f'*[name()="{tag}"]'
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
    for key, kind in (("label", "label"), ("ariaLabel", "label"), ("placeholder", "placeholder"), ("title", "title")):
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
        return page.locator(f"[{name}={json.dumps(value)}]")
    if kind == "data":
        return page.locator(f"[{name}={json.dumps(value)}]")
    if kind == "text":
        return page.get_by_text(value, exact=True)
    if kind == "css":
        return page.locator(value)
    if kind == "item":
        row = page.locator(value["row"]).filter(has_text=value["text"])
        return make_locator(row, value["target"])
    if kind == "xpath":
        return page.locator("xpath=" + value)
    raise ValueError(f"未知定位方式：{kind}")
