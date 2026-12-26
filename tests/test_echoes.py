from jweaver.echoes import find_echoes


def _el(**fields) -> dict:
    base = {"tag": "input", "id": "name", "type": "text", "role": "textbox", "label": "用户名", "attrs": {}}
    base.update(fields)
    return base


def _event(seq: int, kind: str, el: dict | None = None, t: int | None = None, **data) -> dict:
    event = {"seq": seq, "t": t if t is not None else seq * 1_000, "type": kind, "page": "p1"}
    if el is not None:
        event["el"] = el
    event.update(data)
    return event


def test_change_after_input_is_an_echo() -> None:
    el = _el()
    events = [
        _event(1, "input", el, value="小明"),
        _event(2, "change", el, value="小明"),
    ]
    assert find_echoes(events) == {2: "同一次输入"}


def test_change_after_input_with_an_intervening_click_is_still_an_echo() -> None:
    events = [
        _event(1, "input", _el(), value="小明"),
        _event(2, "click", {"tag": "button", "id": "btn", "role": "button", "text": "点我", "attrs": {}}),
        _event(3, "change", _el(), value="小明"),
    ]
    assert find_echoes(events) == {3: "同一次输入"}


def test_change_matches_the_last_input_value() -> None:
    events = [
        _event(1, "input", _el(), value="小"),
        _event(2, "input", _el(), value="小明"),
        _event(3, "change", _el(), value="小明"),
    ]
    assert find_echoes(events) == {3: "同一次输入"}


def test_change_with_a_different_value_is_kept() -> None:
    events = [
        _event(1, "input", _el(), value="小明"),
        _event(2, "change", _el(), value="小红"),
    ]
    assert find_echoes(events) == {}


def test_change_on_another_element_is_kept() -> None:
    events = [
        _event(1, "input", _el(), value="小明"),
        _event(2, "change", _el(id="other"), value="小明"),
    ]
    assert find_echoes(events) == {}


def test_masked_values_match() -> None:
    el = _el(id="pwd", type="password", label="密码")
    events = [
        _event(1, "input", el, value="******", masked=True),
        _event(2, "change", el, value="******", masked=True),
    ]
    assert find_echoes(events) == {2: "同一次输入"}


def test_checkbox_click_and_change_are_one_action() -> None:
    el = _el(id="agree", type="checkbox", role="checkbox", label="同意条款")
    events = [
        _event(1, "click", el),
        _event(2, "change", el, checked=True, value="on"),
    ]
    assert find_echoes(events) == {2: "同一次点击"}


def test_label_click_and_synthesized_input_click_are_one_action() -> None:
    label = {"tag": "label", "text": "同意条款", "attrs": {"for": "agree"}}
    control = _el(id="agree", type="checkbox", role="checkbox", label="同意条款")
    events = [
        _event(1, "click", label),
        _event(2, "click", control),
        _event(3, "change", control, checked=True, value="on"),
    ]
    assert find_echoes(events) == {1: "同一次点击", 3: "同一次点击"}


def test_text_inside_label_and_synthesized_radio_click_are_one_action() -> None:
    text = {"tag": "span", "text": "Development Mode", "label": "Development Mode", "attrs": {}}
    radio = _el(id="mode", type="radio", role="radio", label="Development Mode")
    events = [
        _event(1, "click", text, t=1_000),
        _event(2, "click", radio, t=1_004),
        _event(3, "change", radio, t=1_010, checked=True, value="on"),
    ]
    assert find_echoes(events) == {1: "同一次点击", 3: "同一次点击"}


def test_single_clicks_within_50ms_are_one_action_keeping_the_better_locator() -> None:
    icon = {"tag": "div", "attrs": {}, "path": "body > div > div", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}}
    titled = {"tag": "button", "role": "button", "title": "保存", "attrs": {}, "path": "body > button"}
    events = [
        _event(1, "click", icon, t=1_000, clicks=1),
        _event(2, "click", titled, t=1_045, clicks=1),
    ]
    assert find_echoes(events) == {1: "同一次点击"}


def test_clicks_60ms_apart_are_kept() -> None:
    icon = {"tag": "div", "attrs": {}, "path": "body > div"}
    events = [
        _event(1, "click", icon, t=1_000, clicks=1),
        _event(2, "click", icon, t=1_060, clicks=1),
    ]
    assert find_echoes(events) == {}


def test_double_click_second_click_is_kept() -> None:
    icon = {"tag": "div", "attrs": {}, "path": "body > div"}
    events = [
        _event(1, "click", icon, t=1_000, clicks=1),
        _event(2, "click", icon, t=1_004, clicks=2),
    ]
    assert find_echoes(events) == {}


def test_clicks_within_50ms_on_different_pages_are_kept() -> None:
    icon = {"tag": "div", "attrs": {}, "path": "body > div"}
    events = [
        _event(1, "click", icon, t=1_000, clicks=1),
        _event(2, "click", icon, t=1_004, clicks=1, page="p2"),
    ]
    assert find_echoes(events) == {}


def test_checkbox_keyboard_change_is_kept() -> None:
    el = _el(id="agree", type="checkbox", role="checkbox", label="同意条款")
    events = [_event(1, "change", el, checked=True, value="on")]
    assert find_echoes(events) == {}


def test_click_without_change_is_kept() -> None:
    el = _el(id="agree", type="checkbox", role="checkbox", label="同意条款")
    events = [_event(1, "click", el)]
    assert find_echoes(events) == {}


def test_select_click_is_merged_into_change() -> None:
    el = _el(tag="select", id="city", type="select-one", role="combobox", label="城市", text="北京 上海")
    events = [
        _event(1, "click", el),
        _event(2, "change", el, value="sh", selectedText="上海"),
    ]
    assert find_echoes(events) == {1: "同一次选择"}


def test_select_change_without_click_is_kept() -> None:
    el = _el(tag="select", id="city", type="select-one", role="combobox", label="城市", text="北京 上海")
    events = [_event(1, "change", el, value="sh", selectedText="上海")]
    assert find_echoes(events) == {}


def test_separate_checkbox_actions_keep_both_clicks() -> None:
    el = _el(id="agree", type="checkbox", role="checkbox", label="同意条款")
    events = [
        _event(1, "click", el),
        _event(2, "change", el, checked=True, value="on"),
        _event(3, "click", el),
        _event(4, "change", el, checked=False, value="on"),
    ]
    assert find_echoes(events) == {2: "同一次点击", 4: "同一次点击"}


def test_same_label_on_different_controls_does_not_merge() -> None:
    first = _el(id="a", type="checkbox", role="checkbox", label="同意")
    second = _el(id="b", type="checkbox", role="checkbox", label="同意")
    events = [
        _event(1, "click", first),
        _event(2, "change", second, checked=True, value="on"),
    ]
    assert find_echoes(events) == {}


def test_frames_do_not_share_echo_keys() -> None:
    events = [
        _event(1, "input", _el(), value="x", frame={"name": "f1", "url": "https://x.test/f1"}),
        _event(2, "change", _el(), value="x", frame={"name": "f2", "url": "https://x.test/f2"}),
    ]
    assert find_echoes(events) == {}
