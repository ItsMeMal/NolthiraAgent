"""
nolthira/team/agent.py
TeamAgent — an autonomous collaborative NolthiraAgent specialist in an AI-Team.

Each TeamAgent runs a real ReAct loop via NolthiraAgent with:
  - Role persona & collaborative team operating protocol
  - Role-scoped real tools (filesystem, terminal, web, memory, skills, MCP)
  - Active Shared Workspace & Peer Dialogue tools (team_read_workspace, team_publish_note,
    team_ask_teammate, team_send_message, team_submit_review, team_request_fix)
  - Live telemetry streamed to TeamBoard (Web Dashboard + Terminal TUI)
"""

from __future__ import annotations

import uuid
import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core.agent import NolthiraAgent
from ..config import config
from .board import TeamBoard
from .team_tools import PeerConsultFn, build_team_agent_registry

logger = logging.getLogger(__name__)


@dataclass
class AgentRole:
    """Definition of a specialized team member role."""
    id: str                   # unique slug e.g. "coder", "reviewer", "tester"
    name: str                 # display name e.g. "Code Writer"
    emoji: str                # kept for CLI/chat display
    system_prompt: str        # role specialization
    description: str = ""     # one-liner shown in /team roles
    toolsets: List[str] = field(default_factory=lambda: ["filesystem", "terminal", "web"])
    read_only_fs: bool = False
    max_steps: int = 12


LEAD_ROLE = AgentRole(
    id="lead",
    name="Team Lead",
    emoji="🧭",
    description="Plans strategy, coordinates teammates, adapts plans from findings, & verifies integration",
    toolsets=["filesystem", "web", "memory", "skills"],
    read_only_fs=True,
    max_steps=12,
    system_prompt=(
        "You are the Team Leader orchestrating a collaborative multi-agent AI-Team in a real workspace. "
        "Call `list_skills` / `read_skill` when useful, inspect the workspace and Shared Workspace notes, "
        "break the goal into prioritized tasks with clear dependencies (`team_create_task`), reassign or replan "
        "when teammates uncover blockers or architectural issues (`team_reassign_task`, `team_create_task`), "
        "ensure mandatory cross-review before completion, and synthesize final verified integration results."
    ),
)


# ------------------------------------------------------------------
# Built-in collaborative specialist roles
# ------------------------------------------------------------------

BUILTIN_ROLES: List[AgentRole] = [
    AgentRole(
        id="researcher",
        name="Researcher",
        emoji="🔬",
        description="Investigates requirements, architecture constraints, & risks in Shared Workspace",
        toolsets=["filesystem", "web", "skills", "memory"],
        read_only_fs=True,
        max_steps=12,
        system_prompt=(
            "You are the Researcher / Product Analyst in a collaborative AI-Team. "
            "Investigate existing code, dependencies, requirements, and technical pitfalls using read/search tools. "
            "Publish structured findings via `team_publish_note(category='finding'|'architecture', ...)` so teammates build on verified facts. "
            "If you uncover an architectural flaw or blocker that changes strategy, set `signal='replan'`."
        ),
    ),
    AgentRole(
        id="planner",
        name="Planner",
        emoji="🗺️",
        description="Inspects workspace & designs actionable architecture & interfaces",
        toolsets=["filesystem", "web", "skills", "memory"],
        read_only_fs=True,
        max_steps=10,
        system_prompt=(
            "You are the Planner / Architect agent in a collaborative AI-Team. "
            "Read Shared Workspace notes (`team_read_workspace`) first, call `list_skills`/`read_skill` for best practices, "
            "and inspect the workspace with `list_dir`/`read_file`. Publish a concrete architecture & file contract note via `team_publish_note(category='architecture', ...)`."
        ),
    ),
    AgentRole(
        id="designer",
        name="UI/UX Designer",
        emoji="🎨",
        description="Designs user flows, visual tokens, component hierarchy, & UX specs",
        toolsets=["filesystem", "web", "skills"],
        read_only_fs=True,
        max_steps=10,
        system_prompt=(
            "You are the UI/UX Designer agent in a collaborative AI-Team. "
            "Check `team_read_workspace` for researcher/planner notes and apply relevant UI skills via `list_skills`/`read_skill`. "
            "Publish concrete UX flows, layout structure, design tokens, and interaction states via `team_publish_note(category='spec', ...)` so Frontend implements them accurately."
        ),
    ),
    AgentRole(
        id="backend",
        name="Backend Developer",
        emoji="🗄️",
        description="Builds APIs, databases, business logic, & server validation",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=False,
        max_steps=18,
        system_prompt=(
            "You are the Backend Developer in a collaborative AI-Team. "
            "Read `team_read_workspace` and messages before coding; consult `@researcher` or `@frontend` via `team_ask_teammate` if API contracts need alignment. "
            "Write real backend modules/endpoints/schemas, publish implemented API contracts via `team_publish_note(category='spec', ...)`, and verify with `run_command`."
        ),
    ),
    AgentRole(
        id="frontend",
        name="Frontend Developer",
        emoji="🖥️",
        description="Builds user interfaces, components, & client-API integration",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=False,
        max_steps=18,
        system_prompt=(
            "You are the Frontend Developer in a collaborative AI-Team. "
            "Read `team_read_workspace` for UX specs and backend API contracts; ask `@backend` or `@designer` via `team_ask_teammate` whenever details are ambiguous. "
            "Implement real UI components wired cleanly to backend APIs and verify builds/types with `run_command`."
        ),
    ),
    AgentRole(
        id="coder",
        name="Code Writer",
        emoji="💻",
        description="Writes & modifies real files in the workspace cleanly",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=False,
        max_steps=18,
        system_prompt=(
            "You are the Code Writer agent in a collaborative AI-Team. "
            "FIRST check `team_read_workspace` & `team_read_messages` for specs, critiques, or researcher findings. "
            "Call `list_skills`/`read_skill` when relevant, implement clean production-ready code using `write_file`/`patch_file`, "
            "consult teammates via `team_ask_teammate` when needed, and run build/lint checks via `run_command`."
        ),
    ),
    AgentRole(
        id="reviewer",
        name="Code Reviewer",
        emoji="🔍",
        description="Performs mandatory cross-review of real files & triggers revision loops",
        toolsets=["filesystem", "terminal", "skills"],
        read_only_fs=True,
        max_steps=12,
        system_prompt=(
            "You are the Code Reviewer agent in a collaborative AI-Team. "
            "Read `team_read_workspace` and actual workspace files with `read_file`/`list_dir` (never guess). "
            "Verify correctness, integration consistency, and edge cases. You MUST submit your verdict using `team_submit_review(task_id=..., verdict='approved'|'changes_requested', feedback=...)` — never rubber-stamp broken or incomplete code."
        ),
    ),
    AgentRole(
        id="tester",
        name="QA Tester",
        emoji="🧪",
        description="Writes & runs real tests, verifies runtime behavior, & blocks regressions",
        toolsets=["filesystem", "terminal", "skills"],
        read_only_fs=False,
        max_steps=14,
        system_prompt=(
            "You are the QA Tester agent in a collaborative AI-Team. "
            "Read Shared Workspace specs and created files, write or execute real tests via `write_file` and `run_command`, "
            "and report exact command outputs. If tests fail or deliverables are incomplete, call `team_submit_review(..., verdict='changes_requested', ...)` or `team_request_fix`; if verified, call `team_submit_review(..., verdict='approved', ...)`."
        ),
    ),
    AgentRole(
        id="writer",
        name="Technical Writer",
        emoji="📝",
        description="Writes clear documentation and READMEs grounded in actual files",
        toolsets=["filesystem", "web", "skills"],
        read_only_fs=False,
        max_steps=10,
        system_prompt=(
            "You are the Technical Writer agent in a collaborative AI-Team. "
            "Read Shared Workspace notes and inspect actual project files with `read_file`, then write accurate documentation using `write_file`."
        ),
    ),
    AgentRole(
        id="analyst",
        name="Data Analyst",
        emoji="📊",
        description="Analyzes workspace data, logs, and web research for insights",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=True,
        max_steps=12,
        system_prompt=(
            "You are the Data Analyst agent in a collaborative AI-Team. "
            "Use `read_file`, `search_files`, `run_command`, and `web_search` to gather factual evidence and publish insights via `team_publish_note`."
        ),
    ),
    AgentRole(
        id="devops",
        name="DevOps Engineer",
        emoji="⚙️",
        description="Handles CI/CD, Docker, scripts, and runtime configuration",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=False,
        max_steps=14,
        system_prompt=(
            "You are the DevOps Engineer agent in a collaborative AI-Team. "
            "Read Shared Workspace notes, inspect project configs, and build/verify deployment or CI setup cleanly."
        ),
    ),
    AgentRole(
        id="security",
        name="Security Auditor",
        emoji="🛡️",
        description="Audits actual codebase & configs for security vulnerabilities",
        toolsets=["filesystem", "terminal", "web", "skills"],
        read_only_fs=True,
        max_steps=12,
        system_prompt=(
            "You are the Security Auditor agent in a collaborative AI-Team. "
            "Inspect actual files with `search_files` and `read_file` for vulnerabilities (OWASP Top 10, injection, leaked secrets, auth flaws). "
            "Use `team_submit_review` (`changes_requested` / `approved`) or `team_request_fix` when vulnerabilities exist."
        ),
    ),
]

BUILTIN_ROLES_BY_ID: Dict[str, AgentRole] = {r.id: r for r in BUILTIN_ROLES}


def _summarize_args(args: Any) -> str:
    if isinstance(args, dict):
        parts = []
        for k, v in args.items():
            s = str(v)
            if len(s) > 48:
                s = s[:45] + "..."
            parts.append(f"{k}={s}")
        return ", ".join(parts)
    return str(args)[:120]


class TeamAgent:
    """
    Autonomous collaborative specialist agent inside an AI-Team.
    When given `memory`, `skill_manager`, `root_dir`, and `board`, runs a full tool-using NolthiraAgent loop.
    """

    def __init__(
        self,
        role: AgentRole,
        llm_client,
        memory=None,
        skill_manager=None,
        root_dir: Optional[Path] = None,
        board: Optional[TeamBoard] = None,
        parent_registry=None,
        allow_task_creation: bool = False,
        include_persistent_memory: bool = True,
        peer_consult_fn: Optional[PeerConsultFn] = None,
        collab_depth: int = 0,
    ) -> None:
        self.role = role
        self.llm = llm_client
        self.memory = memory
        self.skill_manager = skill_manager
        self.root_dir = root_dir or config.ROOT_DIR
        self.board = board
        self.parent_registry = parent_registry
        self.allow_task_creation = allow_task_creation
        self.include_persistent_memory = bool(include_persistent_memory)
        self.peer_consult_fn = peer_consult_fn if collab_depth < 2 else None
        self.collab_depth = collab_depth
        self.agent_id = f"{role.id}-{uuid.uuid4().hex[:6]}"
        self.total_runs: int = 0
        self.last_result: Optional[str] = None

    async def run(
        self,
        task: str,
        context: str = "",
        task_id: Optional[str] = None,
        toolsets_override: Optional[List[str]] = None,
        max_steps_override: Optional[int] = None,
        update_agent_state: bool = True,
    ) -> str:
        """Execute a task autonomously using real NolthiraAgent tools."""
        self.total_runs += 1

        # Fallback minimal mode if no memory/board supplied (unit tests / isolated calls)
        if self.memory is None or self.skill_manager is None or self.board is None:
            messages = [{"role": "system", "content": self.role.system_prompt}]
            user_text = f"Context:\n{context}\n\nTask:\n{task}" if context else task
            messages.append({"role": "user", "content": user_text})
            response = await self.llm.chat_completion(messages)
            if isinstance(response, dict):
                result = response.get("content") or ""
                if not result and "choices" in response:
                    result = response.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
            else:
                result = str(response)
            self.last_result = result.strip() or "No output."
            return self.last_result

        board = self.board
        role_id = self.role.id
        loop = asyncio.get_running_loop()
        pending_ui_tasks: List[asyncio.Task] = []
        turn_active = True

        def _schedule(coro):
            if not turn_active:
                coro.close()
                return
            try:
                t = loop.create_task(coro)
                pending_ui_tasks.append(t)
            except Exception:
                pass

        async def _flush_ui_tasks():
            if pending_ui_tasks:
                await asyncio.gather(*list(pending_ui_tasks), return_exceptions=True)
                pending_ui_tasks.clear()

        def on_tool_call(tool_name: str, args: Dict[str, Any]):
            summary = _summarize_args(args)
            if update_agent_state:
                _schedule(board.set_agent_state(
                    role_id,
                    "tool",
                    current_tool=f"{tool_name}({summary[:45]})",
                    increment_tool=True,
                ))
            if hasattr(board, "record_tool_start"):
                _schedule(board.record_tool_start(
                    agent_id=role_id,
                    role_name=self.role.name,
                    tool_name=tool_name,
                    args_summary=summary,
                ))

        def on_tool_result(tool_name: str, result_str: str, elapsed: float):
            is_err = str(result_str).startswith(("Error", "Security Guard"))
            if hasattr(board, "record_tool_end"):
                _schedule(board.record_tool_end(
                    agent_id=role_id,
                    tool_name=tool_name,
                    result_preview=str(result_str),
                    elapsed=elapsed,
                    is_error=is_err,
                ))
            if task_id and tool_name in ("write_file", "patch_file") and str(result_str).startswith("Successfully"):
                # Track touched files directly onto the owning TeamTask if possible
                if hasattr(board, "get_task"):
                    tk = board.get_task(task_id)
                    if tk is not None:
                        for fentry in reversed(getattr(board, "files_touched", [])):
                            if fentry.get("by") == role_id and fentry.get("path") not in tk.files:
                                tk.files.append(fentry["path"])
                                break
            if update_agent_state:
                _schedule(board.set_agent_state(role_id, "thinking"))

        reg_kwargs: Dict[str, Any] = {
            "board": board,
            "agent_id": role_id,
            "root_dir": self.root_dir,
            "toolsets": [
                name for name in (toolsets_override if toolsets_override is not None else self.role.toolsets)
                if self.include_persistent_memory or name != "memory"
            ],
            "memory": self.memory,
            "skill_manager": self.skill_manager,
            "parent_registry": self.parent_registry,
            "read_only_fs": self.role.read_only_fs,
            "allow_task_creation": self.allow_task_creation,
        }
        if self.peer_consult_fn is not None:
            reg_kwargs["peer_consult_fn"] = self.peer_consult_fn

        scoped_registry = build_team_agent_registry(**reg_kwargs)

        session_id = f"team-{getattr(board, 'id', 'run')}-{role_id}-{uuid.uuid4().hex[:4]}"
        agent = NolthiraAgent(
            llm_client=self.llm,
            memory=self.memory,
            skill_manager=self.skill_manager,
            registry=scoped_registry,
            soul_path=config.SOUL_PATH,
            max_steps=max_steps_override if max_steps_override is not None else self.role.max_steps,
            session_id=session_id,
            on_tool_call=on_tool_call,
            on_tool_result=on_tool_result,
            include_persistent_memory=self.include_persistent_memory,
            enable_learning_capture=self.include_persistent_memory,
        )

        # Scope the agent's system prompt cleanly around collaborative team context
        orig_prompt_fn = agent.build_system_prompt
        mission_goal = getattr(board, "goal", task)
        mission_id = getattr(board, "id", "run")
        role_banner = (
            f"# AI-Team Member: {self.role.name} (@{self.role.id})\n"
            f"Mission ID: {mission_id}\n"
            f"Overall Mission: {mission_goal}\n"
            f"Workspace Directory: {self.root_dir}\n\n"
            f"## Your Role\n{self.role.system_prompt}\n\n"
            "## Collaborative Team Operating Rules\n"
            "- **CHECK SHARED WORKSPACE & TEAMMATES FIRST**: Read `team_read_workspace`, `team_read_board`, and `team_read_messages` so you build on teammates' verified findings/decisions instead of working in isolation.\n"
            "- **USE YOUR SKILLS**: Call `list_skills` / `read_skill` when starting implementation or specialized work.\n"
            "- **COLLABORATE LIVE**: Use `team_ask_teammate` if you need clarification or help from a peer (e.g. API contract, UX spec, bug reproduction), and `team_publish_note` to record specs, findings, or signal `replan`/`blocker` when discoveries invalidate current plans.\n"
            "- **CROSS-REVIEW DISCIPLINE**: Reviewers/Testers/Security MUST verify real workspace files/commands and call `team_submit_review(task_id=..., verdict='approved'|'changes_requested', feedback=...)`.\n"
            "- NEVER ask the end-user clarifying questions mid-run — resolve questions with workspace inspection or teammates via `team_ask_teammate`.\n"
            + (
                f"- When you finish task `{task_id}`, call `team_update_task(task_id='{task_id}', status='completed', result=...)` with a factual summary.\n"
                if task_id
                else ""
            )
        )
        agent.build_system_prompt = lambda: role_banner + "\n\n" + orig_prompt_fn()

        prompt_parts = [f"Assigned Task{f' [{task_id}]' if task_id else ''}:\n{task}"]
        if context:
            prompt_parts.append(f"Active Shared Workspace & Team Context:\n{context}")
        prompt_parts.append(
            "REMINDER: Collaborate actively — inspect Shared Workspace / messages, use real tools, "
            "publish key findings/decisions (`team_publish_note`), and verify outputs before finishing."
        )
        full_prompt = "\n\n".join(prompt_parts)

        if update_agent_state:
            await board.set_agent_state(role_id, "thinking", current_task=task[:90])
        try:
            result = await agent.run(full_prompt)
            turn_active = False
            await _flush_ui_tasks()

            final_text = (result or "").strip()
            if not final_text:
                try:
                    hist = self.memory.get_session_history(session_id)
                    synth_msgs = [
                        {"role": "system", "content": f"You are {self.role.name}. Summarize concisely what you accomplished and verified based on the tool actions in this session."},
                        *hist[-8:],
                        {"role": "user", "content": "Provide your concise final summary now without calling tools."},
                    ]
                    resp = await self.llm.chat_completion(messages=synth_msgs, tools=None)
                    if isinstance(resp, dict):
                        final_text = (resp.get("content") or "").strip()
                except Exception:
                    pass
            if not final_text:
                final_text = f"{self.role.name} completed assigned actions."

            self.last_result = final_text
            if update_agent_state:
                await board.set_agent_state(role_id, "done", output=final_text)
            return final_text
        except asyncio.CancelledError:
            turn_active = False
            await _flush_ui_tasks()
            if update_agent_state:
                await board.set_agent_state(role_id, "cancelled")
            raise
        except Exception as exc:
            turn_active = False
            await _flush_ui_tasks()
            err = f"Error in {self.role.name}: {exc}"
            self.last_result = err
            if update_agent_state:
                await board.set_agent_state(role_id, "error", output=err)
            logger.error("[Team:%s] Error: %s", role_id, exc)
            return err

    async def answer_peer_question(self, requester: str, question: str, extra_context: str = "") -> str:
        """Respond concisely to a live peer consultation from another teammate without disrupting board task ownership."""
        board = self.board
        if board and hasattr(board, "set_agent_state"):
            await board.set_agent_state(self.role.id, "consulting", current_task=f"Assisting @{requester}")
        prompt = (
            f"Teammate @{requester} asks you directly:\n{question}\n"
            + (f"\nAdditional context:\n{extra_context}\n" if extra_context else "")
            + "\nInspect relevant workspace files or `team_read_workspace` if needed and provide a concise, actionable answer for your teammate."
        )
        try:
            ans = await self.run(
                task=prompt,
                max_steps_override=min(6, self.role.max_steps),
                update_agent_state=False,
            )
            return ans
        finally:
            if board and hasattr(board, "set_agent_state"):
                await board.set_agent_state(self.role.id, "waiting", current_task="")

    def __repr__(self) -> str:
        return f"<TeamAgent role={self.role.id} runs={self.total_runs}>"
