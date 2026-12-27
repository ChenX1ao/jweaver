from __future__ import annotations

import argparse
import json
import sys

from . import __version__, autoreplay, browser, probe, recorder
from .config import load_config
from .control import ControlError
from .platform import PlatformError
from .scriptgen import generate_script
from .skills import install_skills


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jw",
        description="录下你在 Chrome 里的操作，让 AI 复现并生成稳定的 Playwright RPA 脚本",
    )
    parser.add_argument("--version", action="version", version=f"jw {__version__}")
    parser.add_argument("--home", help="数据根（默认 ~/.jweaver，可用环境变量 JWEAVER_HOME 覆盖）")
    parser.add_argument("--port", type=int, help="Chrome 调试端口（默认 9821）")
    sub = parser.add_subparsers(dest="command", required=True)

    launch = sub.add_parser("launch", help="启动 jweaver 浏览器（已在运行则复用）")
    launch.add_argument("url", nargs="?", help="启动后打开的网址")

    sub.add_parser("status", help="查看 jweaver 浏览器状态和 CDP endpoint")

    record = sub.add_parser("record", help="录制网页操作")
    record_sub = record.add_subparsers(dest="record_command", required=True)
    start = record_sub.add_parser("start", help="开始录制（后台常驻，可跨 AI 回合）")
    start.add_argument("--name", help="给这次录制起个名字，会出现在目录名里")
    record_sub.add_parser("status", help="查看录制状态")
    checkpoint = record_sub.add_parser("checkpoint", help="截一张图，记为关键节点")
    checkpoint.add_argument("label", help="节点名称，例如「确认订单」")
    checkpoint.add_argument("--note", help="备注")
    checkpoint.add_argument("--page", help="指定标签页（编号如 p2，或网址片段）；缺省用最近操作的标签页")
    record_sub.add_parser("stop", help="结束录制并生成证据链")

    generate = sub.add_parser("generate", help="把录制会话生成可独立运行的 Playwright 脚本")
    generate.add_argument("session_dir", help="`jw record stop` 返回的 session_dir")
    generate.add_argument("-o", "--output", help="脚本输出路径（默认 <session_dir>/generated_script.py）")
    generate.add_argument("--base-url", help="覆盖起始页；默认取录制时的第一个页面")
    generate.add_argument("--cdp-endpoint", help="覆盖 CDP 地址；默认 http://127.0.0.1:<port>")
    generate.add_argument("--wait-min", type=float, default=0.6, help="每步随机等待下限（秒）")
    generate.add_argument("--wait-max", type=float, default=1.8, help="每步随机等待上限（秒）")
    generate.add_argument("--headless", action="store_true", help="脚本自己启动浏览器时使用无头模式")

    replay = sub.add_parser("replay", help="重放录制：重启浏览器、按关键节点核对、失败时重试一次")
    replay.add_argument("session_dir", help="`jw record stop` 返回的 session_dir")
    replay.add_argument("--no-restart", action="store_true", help="不重启浏览器，直接开一个新标签页重放")
    replay.add_argument(
        "--time-limit",
        type=float,
        help="覆盖重放总时限（分钟）；默认为录制时长的 5 倍，录制不足 1 分钟按 1 分钟计",
    )

    probe_parser = sub.add_parser("probe", help="检查当前浏览器里的一个定位（只看不点）")
    probe_parser.add_argument(
        "spec", nargs="+",
        help="定位方式：text ods、css '.x'、xpath '//div'、role radio 'Development Mode'、title/label/placeholder 值",
    )
    probe_parser.add_argument("--page", help="标签页：网址片段，或 p2 表示第 2 个标签页")

    skills = sub.add_parser("skills", help="管理内置的 AI 技能")
    skills_sub = skills.add_subparsers(dest="skills_command", required=True)
    install = skills_sub.add_parser("install", help="把内置技能装到 AI agent 的技能目录")
    install.add_argument("--agent", default="all", help="目标 agent：all（默认）、claude、codex、agents，可逗号分隔")

    sub.add_parser("config", help="查看生效的配置")
    return parser


def _dispatch(args: argparse.Namespace, cfg):
    cmd = args.command
    if cmd == "launch":
        return browser.launch(cfg, url=args.url)
    if cmd == "status":
        return browser.status(cfg)
    if cmd == "record":
        if args.record_command == "start":
            return recorder.start(cfg, name=args.name)
        if args.record_command == "status":
            return recorder.status(cfg)
        if args.record_command == "checkpoint":
            return recorder.checkpoint(cfg, args.label, args.note or "", args.page)
        return recorder.stop(cfg)
    if cmd == "generate":
        return generate_script(
            args.session_dir,
            output=args.output,
            base_url=args.base_url,
            cdp_endpoint=args.cdp_endpoint or cfg.cdp_url,
            wait_min=args.wait_min,
            wait_max=args.wait_max,
            headless=args.headless,
        )
    if cmd == "replay":
        return autoreplay.replay_session(
            args.session_dir, cfg, no_restart=args.no_restart, time_limit=args.time_limit,
        )
    if cmd == "probe":
        return probe.run_probe(cfg, args.spec, args.page or "")
    if cmd == "skills":
        return install_skills(agents=args.agent)
    if cmd == "config":
        return cfg.to_dict()
    raise ValueError(f"未知命令：{cmd}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg = load_config(home=args.home, port=args.port)
        result = _dispatch(args, cfg)
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except (recorder.RecordError, ControlError, PlatformError, RuntimeError, ValueError, OSError, LookupError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if args.command == "replay" and isinstance(result, dict) and result.get("all_passed") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
