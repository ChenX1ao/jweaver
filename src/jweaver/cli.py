"""命令行入口：`jweaver <命令>`。所有命令输出 JSON，人和 AI 都好读。"""
from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
from pathlib import Path

from . import __version__, browser, recorder, report
from .config import Config, load_config, write_config_template
from .control import ControlError
from .replay import ConfirmAborted
from .skills import install_skills


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jweaver",
        description="录下你在 Chrome 里的操作，让 AI 复现并生成稳定的 Playwright RPA 脚本",
    )
    parser.add_argument("--version", action="version", version=f"jweaver {__version__}")
    parser.add_argument("--home", help="数据根（默认 ~/.jweaver，可用环境变量 JWEAVER_HOME 覆盖）")
    parser.add_argument("--config", help="配置文件路径（默认 <数据根>/config.toml）")
    parser.add_argument("--port", type=int, help="Chrome 调试端口（默认 9821）")
    parser.add_argument("--user-data-dir", help="AI 浏览器的登录态目录")
    parser.add_argument("--chrome-app", help="Chrome 应用路径")
    parser.add_argument(
        "--lang", choices=("zh", "en"), default="zh", help="生成报告用的语言（默认 zh）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    launch = sub.add_parser("launch", help="启动 jweaver 浏览器（已在运行则复用）")
    launch.add_argument("url", nargs="?", help="启动后打开的网址")
    launch.add_argument("--no-focus", action="store_true", help="不把窗口拉到最前")

    open_parser = sub.add_parser("open", help="在 jweaver 浏览器里新开标签页")
    open_parser.add_argument("url")

    sub.add_parser("status", help="查看 jweaver 浏览器状态和标签页")
    sub.add_parser("focus", help="把 jweaver 浏览器窗口拉到最前")
    sub.add_parser("quit", help="关闭 jweaver 浏览器（日常 Chrome 不受影响）")

    record = sub.add_parser("record", help="录制网页操作")
    record_sub = record.add_subparsers(dest="record_command", required=True)
    start = record_sub.add_parser("start", help="开始录制（后台常驻，可跨 AI 回合）")
    start.add_argument("--name", help="给这次录制起个名字，会出现在目录名里")
    record_sub.add_parser("status", help="查看录制状态；没在录制时列出最近的会话")
    checkpoint = record_sub.add_parser("checkpoint", help="截一张图，记为关键节点")
    checkpoint.add_argument("label", help="节点名称，例如「确认订单」")
    checkpoint.add_argument("--note", help="备注")
    checkpoint.add_argument("--page", help="指定标签页（编号如 p2，或网址片段）；缺省用最近操作的标签页")
    record_sub.add_parser("stop", help="结束录制并生成证据链")

    sessions = sub.add_parser("sessions", help="列出最近的录制会话")
    sessions.add_argument("--limit", type=int, default=5)

    regenerate = sub.add_parser("report", help="重新生成某个会话的清单和时间线")
    regenerate.add_argument("session_dir")
    regenerate.add_argument("--check", action="store_true", help="改为核对证据链指纹（文件是否被改动）")

    run = sub.add_parser("run", help="在 jweaver 的环境里跑一段 Python（复现脚本用）")
    run.add_argument("target", nargs="?", help="脚本路径；`-` 或留空表示从标准输入读")
    run.add_argument("-c", "--code", help="直接给一段 Python 代码")
    run.add_argument("args", nargs=argparse.REMAINDER, help="传给脚本的参数")

    skills = sub.add_parser("skills", help="管理内置的 AI 技能")
    skills_sub = skills.add_subparsers(dest="skills_command", required=True)
    install = skills_sub.add_parser("install", help="把内置技能装到 AI agent 的技能目录")
    where = install.add_mutually_exclusive_group()
    where.add_argument("--agent", default="all", help="目标 agent：all（默认）、claude、codex、agents，可逗号分隔")
    where.add_argument("--target", help="自定义 skills 目录，用来适配其他 agent")

    config = sub.add_parser("config", help="查看生效的配置")
    config.add_argument("--init", action="store_true", help="写入带注释的配置模板（已存在则保持不变）")
    return parser


def _export_config(cfg: Config) -> None:
    """让脚本里的 load_config() 拿到与命令行一致的配置（--port、--home 等对 run 生效）。"""
    os.environ["JWEAVER_HOME"] = str(cfg.home)
    os.environ["JWEAVER_PORT"] = str(cfg.port)
    os.environ["JWEAVER_USER_DATA_DIR"] = str(cfg.user_data_dir)
    os.environ["JWEAVER_CHROME_APP"] = cfg.chrome_app


def _run(args: argparse.Namespace, cfg: Config) -> None:
    """`jweaver run`：复现脚本运行在 jweaver 所在的环境里，import jweaver / playwright 都可用。"""
    _export_config(cfg)
    script_args = list(args.args)
    if args.code is not None:
        sys.argv = ["-c", *script_args]
        exec(compile(args.code, "<jweaver -c>", "exec"), {"__name__": "__main__"})
        return
    if args.target in (None, "-"):
        source = sys.stdin.read()
        sys.argv = ["-", *script_args]
        exec(compile(source, "<jweaver run>", "exec"), {"__name__": "__main__"})
        return
    script = Path(args.target).expanduser().resolve()
    if not script.is_file():
        raise ValueError(f"找不到脚本：{script}")
    sys.argv = [str(script), *script_args]
    sys.path.insert(0, str(script.parent))  # 脚本旁边的模块也能 import
    runpy.run_path(str(script), run_name="__main__")


def _dispatch(args: argparse.Namespace, cfg: Config):
    cmd = args.command
    if cmd == "launch":
        return browser.launch(cfg, url=args.url, bring_to_front=not args.no_focus)
    if cmd == "open":
        browser.open_url(cfg, args.url)
        return {**browser.status(cfg), "opened": args.url}
    if cmd == "status":
        return browser.status(cfg)
    if cmd == "focus":
        return browser.focus(cfg)
    if cmd == "quit":
        return browser.quit(cfg)
    if cmd == "record":
        if args.record_command == "start":
            return recorder.start(cfg, name=args.name, lang=args.lang)
        if args.record_command == "status":
            return recorder.status(cfg)
        if args.record_command == "checkpoint":
            return recorder.checkpoint(cfg, args.label, args.note or "", args.page)
        return recorder.stop(cfg)
    if cmd == "sessions":
        return {"sessions": recorder.sessions(cfg, limit=args.limit)}
    if cmd == "report":
        if args.check:
            return report.verify_manifest(args.session_dir)
        manifest = recorder.regenerate(args.session_dir, lang=args.lang)
        directory = Path(args.session_dir).expanduser()
        return {
            "session_dir": str(directory),
            "events": manifest["event_count"],
            "checkpoints": len(manifest["checkpoints"]),
            "manifest": str(directory / report.MANIFEST_FILE),
            "timeline": str(directory / "timeline.md"),
            "report": str(directory / "timeline.html"),
        }
    if cmd == "run":
        return _run(args, cfg)
    if cmd == "skills":
        return install_skills(agents=args.agent, target=args.target)
    if cmd == "config":
        if args.init:
            path = write_config_template(cfg.home)
            return {**cfg.to_dict(), "written": str(path)}
        return cfg.to_dict()
    raise ValueError(f"未知命令：{cmd}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg = load_config(
            home=args.home,
            port=args.port,
            user_data_dir=args.user_data_dir,
            chrome_app=args.chrome_app,
            config_file=args.config,
        )
        result = _dispatch(args, cfg)
    except ConfirmAborted as e:
        print(str(e), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except (recorder.RecordError, ControlError, RuntimeError, ValueError, OSError, LookupError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
