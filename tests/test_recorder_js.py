import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from jweaver.recorder_js import RECORDER_JS


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 做语法检查")
def test_recorder_js_is_valid_javascript(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_recorder_never_writes_to_site_storage() -> None:
    lowered = RECORDER_JS.lower()
    assert "localstorage" not in lowered
    assert "sessionstorage" not in lowered
    assert "document.cookie" not in lowered
    assert "__jweaverReport" in RECORDER_JS


def test_recorder_masks_passwords_and_offers_teardown() -> None:
    assert "type || '').toLowerCase() === 'password'" in RECORDER_JS
    assert "data-jweaver-sensitive" in RECORDER_JS
    assert "J.stop = function" in RECORDER_JS
    assert "J.setUiVisible" in RECORDER_JS
    assert "a.name === 'value') continue" in RECORDER_JS
    assert RECORDER_JS.lstrip().startswith("(() => {")
    assert sys.version_info >= (3, 11)


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_checkpoint_button_click_sends_checkpoint_and_hides_ui(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHECKPOINT_OK" in result.stdout
    assert "NO_CLICK_EVENT" in result.stdout
    assert "UI_HIDDEN" in result.stdout
    assert "POINTER_CLICK_OK" in result.stdout
    assert "POINTER_SELECTION_OK" in result.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_recorder_records_pointer_press_without_click(tmp_path: Path) -> None:
    import json

    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    line = next(item for item in result.stdout.splitlines() if item.startswith("POINTER_EVENTS "))
    events = json.loads(line[len("POINTER_EVENTS "):])
    synthetic = [event for event in events if event.get("pointer") is True]
    assert sorted(event["el"]["attrs"]["data-testid"] for event in synthetic) == ["press-node", "select-node", "start-node"]
    for event in synthetic:
        assert event["button"] == 0 and event["clicks"] == 1
    normal = [event for event in events if event.get("pointer") is not True]
    assert [event["el"]["attrs"]["data-testid"] for event in normal] == ["click-node"]
    ids = {event["el"]["attrs"].get("data-testid") for event in events}
    assert "drag-node" not in ids and "end-node" not in ids


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_recorder_records_pointer_traces(tmp_path: Path) -> None:
    import json

    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "POINTER_CANCEL_OK" in result.stdout
    line = next(item for item in result.stdout.splitlines() if item.startswith("POINTER_TRACES "))
    traces = json.loads(line[len("POINTER_TRACES "):])
    downs = [trace for trace in traces if trace["phase"] == "down"]
    ups = [trace for trace in traces if trace["phase"] == "up"]
    cancels = [trace for trace in traces if trace["phase"] == "cancel"]
    assert len(downs) == 6 and len(ups) == 5 and len(cancels) == 1
    assert all(set(trace) == {"phase", "x", "y", "el"} for trace in downs)
    assert [trace["x"] for trace in downs] == [5, 5, 5, 5, 5, 7] and downs[0]["el"] == "div"
    assert all(set(trace) == {"phase", "x", "y", "el", "connected", "under", "selection", "click"} for trace in ups)
    assert [trace["x"] for trace in ups] == [5, 5, 60, 5, 5]
    assert [trace["click"] for trace in ups] == [False, True, False, False, False]
    assert ups[3]["el"] == "div" and ups[3]["under"] == "span"
    assert ups[4]["selection"] is True
    assert all(trace["connected"] is True for trace in ups)
    assert cancels[0]["el"] == "span" and cancels[0]["click"] is False and cancels[0]["x"] == 7


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_recorder_records_clickable_owner_for_icon_clicks(tmp_path: Path) -> None:
    import json

    from jweaver.echoes import find_echoes

    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    line = next(item for item in result.stdout.splitlines() if item.startswith("EVENTS "))
    events = json.loads(line[len("EVENTS "):])
    clicks = {event["seq"]: event for event in events}

    assert clicks[3]["el"]["tag"] == "use"
    assert clicks[3]["owner"] == {"tag": "button", "role": "button", "title": "保存", "attrs": {"data-testid": "save-btn"}}
    assert clicks[4]["owner"] == {"tag": "button", "role": "button", "ariaLabel": "删除", "attrs": {"data-action": "delete-row"}}
    assert clicks[5]["owner"] == {"tag": "div", "role": "tab", "text": "SQL 节点", "attrs": {}}
    assert "owner" not in clicks[6] and clicks[6]["el"]["label"] == "Development Mode"
    assert "owner" not in clicks[7] and clicks[7]["el"]["label"] == "Development Mode"
    assert "owner" not in clicks[8] and clicks[8]["clicks"] == 2
    assert clicks[9]["item"] == {
        "tag": "li",
        "attrs": {"data-id": "数据集 B"},
        "text": "数据集 B",
        "path": "body > ul:nth-of-type(1) > li:nth-of-type(2)",
    }
    assert "item" not in clicks[10] and "item" not in clicks[11]

    for seq in clicks:
        clicks[seq]["page"] = "p1"
    clicks[6]["t"], clicks[7]["t"] = 1_000, 1_004
    assert find_echoes([clicks[6], clicks[7]]) == {6: "同一次点击"}
    clicks[8]["t"] = 1_008
    assert find_echoes([clicks[7], clicks[8]]) == {}
