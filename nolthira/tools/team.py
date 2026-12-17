"""Tool that lets the main agent hand a large task to the permanent AI-Team."""
from __future__ import annotations

from typing import Any, List

from .base import Tool

_MAX_REPORT = 6000


def get_team_tools() -> List[Tool]:
    async def team_assign(task: str = "", preset: str = "", roles: Any = None, **_: Any) -> str:
        """Give a task to the AI-Team employees and wait for their integrated report."""
        task = (task or "").strip()
        if not task:
            return "Error: 'task' is required."
        from ..team.manager import PRESET_TEAMS, pick_preset
        from ..team.agent import BUILTIN_ROLES_BY_ID
        from ..team.server import state

        if state.llm_client is None:
            return "Error: AI-Team is not connected to an LLM client yet."

        role_list: List[str] = []
        if isinstance(roles, str):
            role_list = [r.strip().lower() for r in roles.split(",") if r.strip()]
        elif isinstance(roles, list):
            role_list = [str(r).strip().lower() for r in roles if str(r).strip()]
        bad = [r for r in role_list if r not in BUILTIN_ROLES_BY_ID]
        if bad:
            return f"Error: unknown roles {', '.join(bad)}. Valid: {', '.join(BUILTIN_ROLES_BY_ID)}"
        chosen = (preset or "").strip().lower() or pick_preset(task)
        if not role_list and chosen not in PRESET_TEAMS:
            return f"Error: unknown preset '{chosen}'. Valid: {', '.join(PRESET_TEAMS)}"

        run = await state.submit_task(task=task, preset=chosen, roles=role_list or None)
        if run is None:
            return "Error: the team could not start the mission."
        report = run.summary()
        if len(report) > _MAX_REPORT:
            report = report[:_MAX_REPORT] + "\n…(report truncated; full details are on the AI-Team dashboard)"
        return report

    return [
        Tool(
            name="team_assign",
            description=(
                "Hand a large, multi-part task (build a feature/app, audit, review, write docs, analysis) to the "
                "permanent AI-Team: employees with different roles (researcher, planner, coder, reviewer, tester, ...) "
                "work together and return one integrated report. Use for big jobs; do small edits yourself. "
                "Blocks until the team is done. Progress is visible on the AI-Team dashboard."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Full description of the mission for the team."},
                    "preset": {"type": "string", "description": "Optional squad: dev, fulldev, webapp, product, audit, review, docs, analysis (auto-picked when empty)."},
                    "roles": {"type": "string", "description": "Optional comma-separated custom roles, e.g. 'coder,reviewer'."},
                },
                "required": ["task"],
            },
            handler=team_assign,
        )
    ]
