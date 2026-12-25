"""把内置的 AI 技能（SKILL.md）装到各 agent 的技能目录。

技能源码随包一起发布（jweaver/skills/），所以 pip 装好之后 `jweaver skills install`
在任何目录都能用。安装是幂等的：只新增或更新内容有变化的文件。
"""
from __future__ import annotations

import filecmp
import os
import shutil
from pathlib import Path
from typing import Sequence

SKILLS_SOURCE = Path(__file__).resolve().parent / "skills"
KNOWN_AGENTS = ("claude", "codex", "agents")


def agent_target_root(agent: str, home: str | Path | None = None) -> Path:
    """某个 agent 的 skills 目录。"""
    base = Path(home).expanduser() if home else Path.home()
    if agent == "codex":
        codex_home = os.environ.get("CODEX_HOME")
        return (Path(codex_home).expanduser() if codex_home else base / ".codex") / "skills"
    if agent == "claude":
        return base / ".claude" / "skills"
    return base / ".agents" / "skills"


def _resolve_agents(agents: str | Sequence[str]) -> list[str]:
    names = (
        [part.strip() for part in agents.split(",") if part.strip()]
        if isinstance(agents, str)
        else [str(part).strip() for part in agents if str(part).strip()]
    )
    resolved: list[str] = []
    for name in names or ["all"]:
        for candidate in KNOWN_AGENTS if name == "all" else (name,):
            if candidate not in KNOWN_AGENTS:
                raise ValueError(f"未知 agent：{candidate}；可用值：all、claude、codex、agents")
            if candidate not in resolved:
                resolved.append(candidate)
    return resolved


def _copy_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        destination = target / item.name
        if item.is_dir():
            _copy_tree(item, destination)
        elif item.is_file():
            if destination.is_file() and filecmp.cmp(item, destination, shallow=False):
                continue
            shutil.copy2(item, destination)


def install_skills(
    home: str | Path | None = None,
    agents: str | Sequence[str] = "all",
    target: str | Path | None = None,
) -> dict:
    """把内置技能幂等安装到各 agent 的 skills 目录。

    ``agents`` 可取 all（默认）或 claude / codex / agents 的逗号分隔组合；
    ``target`` 指定时只装到这个目录，用来适配其他 agent。
    """
    if not SKILLS_SOURCE.is_dir():
        raise FileNotFoundError(f"安装包里缺少技能目录：{SKILLS_SOURCE}")
    if target is not None:
        targets = {"custom": Path(target).expanduser()}
    else:
        targets = {agent: agent_target_root(agent, home) for agent in _resolve_agents(agents)}
    skill_dirs = sorted(path for path in SKILLS_SOURCE.iterdir() if path.is_dir())
    installed: dict[str, dict[str, str]] = {}
    for agent, root in targets.items():
        installed[agent] = {}
        for skill_dir in skill_dirs:
            _copy_tree(skill_dir, root / skill_dir.name)
            installed[agent][skill_dir.name] = str(root / skill_dir.name)
    return {
        "skills": [path.name for path in skill_dirs],
        "targets": {agent: str(path) for agent, path in targets.items()},
        "installed": installed,
    }


__all__ = ["KNOWN_AGENTS", "SKILLS_SOURCE", "agent_target_root", "install_skills"]
