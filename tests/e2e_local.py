"""端到端自测（需要本机装有 Chrome）：python tests/e2e_local.py

用隔离的数据根（临时目录）和 9899 端口跑完整流程：
launch → record start → 模拟真人操作 → checkpoint → stop → 校验证据链 → 复现工具箱 → 弹窗场景。

不碰 ~/.jweaver，也不碰 9821 端口上的日常浏览器，跑完自动清理。
屏幕处于锁定状态时，原生弹窗没人能点「确定」，相关检查会标记 SKIP。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

PORT = int(os.environ.get("JWEAVER_E2E_PORT", "9899"))

INDEX = """<!doctype html><html><head><meta charset="utf-8"><title>实验页</title>
<style>body{font:16px sans-serif;padding:24px} label{display:block;margin:10px 0}
iframe{width:360px;height:120px;border:1px solid #ccc;margin-top:12px}</style></head><body>
<h1>jweaver 实验页</h1>
<form action="/next">
  <label>用户名 <input id="name" name="username" placeholder="请输入用户名"></label>
  <label>密码 <input id="pwd" name="password" type="password"></label>
  <label>城市 <select id="city" name="city"><option value="bj">北京</option><option value="sh">上海</option></select></label>
  <label><input type="checkbox" id="agree" name="agree"> 同意条款</label>
  <button type="button" id="btn">点我</button>
</form>
<p id="out"></p>
<a id="lnk" href="/next">跳到下一页（整页跳转）</a>
<div style="height:1600px"></div>
<iframe id="fr" src="/frame" title="实验框架"></iframe>
</body></html>"""
NEXT = """<!doctype html><html><head><meta charset="utf-8"><title>第二页</title></head>
<body style="font:16px sans-serif;padding:24px"><h1>第二页</h1>
<button id="btn2" onclick="document.getElementById('o').textContent='clicked'">第二页按钮</button><p id="o"></p>
<a href="/">返回</a></body></html>"""
FRAME = """<!doctype html><html><head><meta charset="utf-8"></head>
<body style="font:14px sans-serif"><button id="fbtn">框架内按钮</button></body></html>"""
PAGES = {"/": INDEX, "/next": NEXT, "/frame": FRAME}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = PAGES.get(self.path.split("?")[0], "not found").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


class E2E:
    def __init__(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="jweaver-e2e-"))
        self.jw = [sys.executable, "-m", "jweaver", "--home", str(self.home), "--port", str(PORT)]
        self.results: list[tuple[str, bool]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def check(self, name: str, ok: bool | None, detail: str = "") -> None:
        if ok is None:
            print(f"SKIP  {name}" + (f"  → {detail}" if detail else ""), flush=True)
            return
        self.results.append((name, ok))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  → {detail}" if detail else ""), flush=True)

    def cli(self, *args: str, env: dict | None = None, timeout: float = 150) -> subprocess.CompletedProcess:
        merged = {**os.environ, **(env or {})}
        merged.pop("JWEAVER_AUTO_CONFIRM", None)
        return subprocess.run([*self.jw, *args], capture_output=True, text=True, timeout=timeout, env=merged)

    def data(self, *args: str, **kwargs) -> dict:
        r = self.cli(*args, **kwargs)
        if r.returncode != 0:
            raise SystemExit(f"命令失败 {args}：{r.stderr.strip()}")
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def python(self, code: str, env: dict | None = None, timeout: float = 90) -> subprocess.CompletedProcess:
        merged = {**os.environ, **(env or {})}
        return subprocess.run([*self.jw, "run", "-c", code], capture_output=True, text=True, timeout=timeout, env=merged)

    def events(self, session_dir: str) -> list[dict]:
        path = Path(session_dir, "events.jsonl")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ------------------------------------------------------------------
    def session_a(self) -> None:
        """主流程：启动、录制、真人操作、关键节点、停止、证据链、清理。"""
        from jweaver.browser import screen_locked

        st = self.data("launch", self.base + "/")
        self.check("A1 启动器：Chrome 带调试端口跑起来", st["running"] and st["ready"] and st["launched"], f"pid={st['pid']} {st['browser']}")
        again = self.data("launch")
        self.check("A2 重复启动 = 复用同一实例", again["launched"] is False and again["pid"] == st["pid"])
        focus_info = again.get("focus") or {}
        self.check(
            "   聚焦结果（仅供参考）",
            None,
            f"focused={focus_info.get('focused')} method={focus_info.get('method')} {focus_info.get('reason') or ''}",
        )

        rec = self.data("record", "start", "--name", "下单流程")
        self.check("A3 record start 返回时页面已接管", rec["started"] and [p["id"] for p in rec["pages"]] == ["p1"], f"session={rec['session_id']}")

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}").contexts[0]
            page = ctx.pages[0]
            page.wait_for_selector("#btn")
            self.check("A4 页面上出现「录制中」指示器", page.evaluate("() => !!document.getElementById('__jweaver_indicator')"))
            page.click("#btn")
            page.click("#name")
            page.keyboard.type("小明", delay=40)
            page.click("#pwd")
            page.keyboard.type("s3cret-密码", delay=30)
            page.click("#agree")
            page.select_option("#city", label="上海")
            page.evaluate("() => window.scrollTo(0, 600)")
            page.wait_for_timeout(700)
            page2 = ctx.new_page()
            page2.goto(self.base + "/next")
            page2.click("#btn2")
            page2.click("a")  # 整页跳转回首页
            page2.wait_for_selector("#fr")
            page2.frames[1].click("#fbtn")
            page2.click("#lnk")  # 整页跳转到第二页
            page2.wait_for_selector("#btn2")
            page2.click("#btn2")
        time.sleep(1.5)

        live = self.data("record", "status")
        counts = live["counts"]
        print("      事件统计:", json.dumps(counts, ensure_ascii=False))
        self.check(
            "A5 点击/输入/改动/滚动都被实时录到",
            all(k in counts for k in ("click", "input", "change", "scroll")) and live["events"] >= 20,
            f"events={live['events']}",
        )
        self.check("A6 复选框/下拉框不再产生多余的 input 事件", counts.get("input") == 2, f"input={counts.get('input')}")
        cp = self.data("record", "checkpoint", "信息填写完成", "--note", "准备提交")
        self.check("A7 关键节点截图落在「最近操作的标签页」", cp["page"] == "p2" and Path(cp["screenshot"]).is_file(), Path(cp["screenshot"]).name)

        out = self.data("record", "stop")
        directory = out["session_dir"]
        self.check("A8 record stop 返回汇总", out["recording"] is False and out["checkpoints"] == 1, f"events={out['events']} 用时={out['duration_ms']}ms")
        self.check("A9 证据链四件套齐全", all(Path(directory, n).is_file() for n in ("events.jsonl", "manifest.json", "timeline.md", "timeline.html")))
        events = self.events(directory)
        seqs = [e["seq"] for e in events]
        self.check("A10 事件序号连续", seqs == list(range(1, len(events) + 1)), f"共 {len(seqs)} 条")
        pwd = [e for e in events if e["type"] in ("input", "change") and (e.get("el") or {}).get("type") == "password"]
        self.check("A11 密码已打码", bool(pwd) and all(e.get("masked") and e["value"] == "******" for e in pwd), f"密码相关事件={len(pwd)}")
        blob = "".join(p.read_text(errors="ignore") for p in Path(directory).glob("*") if p.is_file())
        self.check("A12 原文密码串在所有产物里都找不到", "s3cret" not in blob)
        located = [e for e in events if e["type"] == "click" and e.get("locators")]
        self.check("A13 事件自带 Playwright 定位建议", bool(located), " | ".join(located[0]["locators"]) if located else "")
        chosen = [e for e in events if e["type"] == "change" and e.get("selectedText")]
        self.check("A14 下拉框记录了可见文案", bool(chosen) and chosen[0]["selectedText"] == "上海")
        self.check("A15 iframe 内操作带来源框架", any(e.get("frame") for e in events))
        verified = self.data("report", directory, "--check")
        self.check("A16 证据链指纹校验通过", verified["ok"], f"checked={verified.get('checked')}")
        tampered = shutil.copytree(directory, Path(self.home, "tampered"))
        Path(tampered, "events.jsonl").write_text("{}\n", encoding="utf-8")
        broken = self.cli("report", str(tampered), "--check")
        self.check("A17 文件被改动时指纹校验能发现", broken.returncode == 0 and not json.loads(broken.stdout)["ok"])
        timeline = Path(directory, "timeline.md").read_text(encoding="utf-8")
        self.check("A18 时间线报告可读", "## 关键节点" in timeline and "## 操作明细" in timeline and "输入框「用户名」" in timeline)

        probe = self.python(
            f"""
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    ctx = p.chromium.connect_over_cdp('http://127.0.0.1:{PORT}').contexts[0]
    print('RESIDUE', [pg.evaluate("() => !!window.__jweaver") for pg in ctx.pages],
          [pg.evaluate("() => !!document.getElementById('__jweaver_indicator')") for pg in ctx.pages])
    page = ctx.pages[0]; page.goto({self.base + "/next"!r}); print('AFTER_NAV', page.evaluate("() => !!window.__jweaver"))
"""
        )
        residue = [l for l in probe.stdout.splitlines() if l.startswith("RESIDUE")]
        after = [l for l in probe.stdout.splitlines() if l.startswith("AFTER_NAV")]
        self.check(
            "A19 停止后：已打开的页面卸载干净",
            probe.returncode == 0 and residue and "False" in residue[0] and "True" not in residue[0],
            residue[0] if residue else probe.stderr[-160:],
        )
        self.check("A20 停止后：新导航的页面不再被注入", bool(after) and after[0].endswith("False"), after[0] if after else "")
        idle = self.data("record", "status")
        self.check("A21 录制状态归零并列出最近会话", idle["recording"] is False and idle["recent"][0]["session_id"] == out["session_id"])

    # ------------------------------------------------------------------
    def replay_toolbox(self) -> None:
        """复现工具箱：Replay 四件套 + 确认闸门。"""
        script = Path(self.home, "replay_demo.py")
        script.write_text(
            f"""
from jweaver.replay import Replay
with Replay(run_dir={str(self.home / 'replay')!r}) as r:
    page = r.new_page()
    page.goto({self.base + "/next"!r})
    r.human_wait(page, 0.05, 0.1)
    print("SHOT", r.checkpoint(page, "到达第二页"))
    page.get_by_role("button", name="第二页按钮").click()
    r.confirm("即将提交，继续吗？")
    print("PASSED_CONFIRM")
""",
            encoding="utf-8",
        )
        gated = subprocess.run([*self.jw, "run", str(script)], capture_output=True, text=True, timeout=90)
        self.check(
            "R1 确认闸门：无人值守时脚本在确认点停下（退出码 3）",
            gated.returncode == 3 and "PASSED_CONFIRM" not in gated.stdout and "SHOT" in gated.stdout,
            gated.stderr.strip()[:60],
        )
        allowed = subprocess.run([*self.jw, "run", str(script)], capture_output=True, text=True, timeout=90, env={**os.environ, "JWEAVER_AUTO_CONFIRM": "1"})
        shots = list((self.home / "replay").glob("*.png"))
        self.check(
            "R2 声明 JWEAVER_AUTO_CONFIRM=1 后放行，留证截图落盘",
            allowed.returncode == 0 and "PASSED_CONFIRM" in allowed.stdout and bool(shots),
            shots[0].name if shots else allowed.stderr[-120:],
        )

    # ------------------------------------------------------------------
    def session_b_dialog(self) -> None:
        """原生弹窗：录制期间保留给用户；弹窗挡住页面时关键节点给出清晰提示。"""
        from jweaver.browser import screen_locked

        locked = screen_locked()
        self.data("launch", self.base + "/next")
        self.data("record", "start", "--name", "弹窗场景")
        signal_file = Path(self.home, "accept.signal")
        actor = Path(self.home, "actor.py")
        actor.write_text(
            f"""
import sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    ctx = p.chromium.connect_over_cdp('http://127.0.0.1:{PORT}', no_defaults=True).contexts[0]
    page = [pg for pg in ctx.pages if pg.url.endswith('/next')][0]
    page.on('dialog', lambda d: None)   # 测试客户端也不代答
    page.click('#btn2')                 # 让它成为「最近操作的标签页」
    page.evaluate("() => {{ window.__after = 0; setTimeout(() => {{ window.__after = confirm('确定提交吗？') ? 1 : -1; }}, 50); }}")
    deadline = time.time() + 60
    while not Path({str(signal_file)!r}).exists() and time.time() < deadline:
        time.sleep(0.2)
    if Path({str(signal_file)!r}).exists():
        ctx.new_cdp_session(page).send('Page.handleJavaScriptDialog', {{'accept': True}})   # 相当于用户点了「确定」
print('ACTOR_DONE')
""",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(actor)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(3.0)
        counts = self.data("record", "status")["counts"]
        self.check("B1 弹窗出现被记录", counts.get("dialog_open", 0) >= 1, json.dumps(counts, ensure_ascii=False))
        blocked = self.cli("record", "checkpoint", "弹窗期间")
        self.check("B2 弹窗未处理时关键节点给出清晰提示", blocked.returncode == 1 and "弹窗" in blocked.stderr, blocked.stderr.strip()[:48])

        closed: bool | None = False
        if not locked:
            signal_file.touch()
            try:
                proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
            time.sleep(1.0)
            closed = self.data("record", "status")["counts"].get("dialog_close", 0) >= 1
        self.check("B3 用户点「确定」被记录为 dialog_close", closed if not locked else None, "屏幕锁定：原生弹窗无法点击" if locked else "")

        out = self.data("record", "stop")  # 弹窗还开着也要能正常收尾
        self.check("B4 即使弹窗未处理，stop 也能收尾出报告", out["events"] >= 3 and Path(out["timeline"]).is_file(), f"events={out['events']}")
        if proc.poll() is None:
            proc.kill()

    # ------------------------------------------------------------------
    def run(self) -> int:
        try:
            self.session_a()
            self.replay_toolbox()
            self.session_b_dialog()
            quit_result = self.data("quit")
            self.check("Z1 quit 关闭 jweaver 浏览器", quit_result["closed"] is True, f"forced={quit_result['forced']}")
            time.sleep(0.8)
            final = self.data("status")
            self.check("Z2 关闭后端口释放、无残留", final["running"] is False and final["port_in_use"] is False)
        except SystemExit as e:
            print(f"FAIL  流程中断：{e}", flush=True)
            self.results.append(("流程中断", False))
        except Exception:
            traceback.print_exc()
            self.results.append(("流程异常", False))
        finally:
            self.cleanup()
        passed = sum(1 for _, ok in self.results if ok)
        total = len(self.results)
        print(f"\n结果：{passed}/{total} 通过")
        return 0 if passed == total else 1

    def cleanup(self) -> None:
        try:
            self.cli("quit", timeout=30)
        except Exception:
            pass
        try:
            out = subprocess.run(["pgrep", "-f", f"jweaver.daemon --port {PORT}"], capture_output=True, text=True).stdout.split()
            for pid in out:
                os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass
        self.server.shutdown()
        time.sleep(0.5)
        shutil.rmtree(self.home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(E2E().run())
