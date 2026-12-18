"""
nolthira/team/manager.py
TeamManager — Collaborative Multi-Agent AI-Team Orchestrator.

Implements true collaborative multi-agent execution around TeamBoard:
  1. Adaptive Team Leader planning & mid-flight replanning on findings/blockers
  2. Active Shared Workspace (findings, architectural decisions, specs, files)
  3. Live Agent-to-Agent Communication & Peer Consultation (`team_ask_teammate`)
  4. Priority & Dependency Task Coordination (`depends_on`, failure propagation)
  5. Mandatory Cross-Review & Feedback Loop (`in_review` -> `changes_requested` -> revision -> re-review)
  6. Final Integration & Verification Gate before completion
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..config import config
from .agent import BUILTIN_ROLES, BUILTIN_ROLES_BY_ID, LEAD_ROLE, AgentRole, TeamAgent
from .board import REVIEWER_ROLE_IDS, TeamBoard, TeamTask
from .roster import Roster, get_roster

logger = logging.getLogger(__name__)

_BUILD_ROLE_IDS = {"coder", "backend", "frontend", "devops", "writer"}


@dataclass
class TeamRun:
    """Result of a full AI-Team mission."""
    task: str
    mode: str                          # "team" | "parallel" | "sequential" | "single"
    roles_used: List[str]
    results: Dict[str, str] = field(default_factory=dict)
    elapsed_s: float = 0.0
    error: Optional[str] = None
    board: Optional[TeamBoard] = None

    def summary(self) -> str:
        """Return a structured summary string for CLI / messaging gateways."""
        if self.board and self.board.summary:
            status_tag = f" · {self.board.status}" if self.board.status != "completed" else ""
            lines = [
                f"👥 AI-Team [{self.mode}{status_tag}] · {self.elapsed_s:.1f}s",
                f"📋 Mission: {self.task}",
                "",
                self.board.summary.strip(),
            ]
            if self.board.files_touched:
                lines.append("\n📁 Files touched:")
                for f in self.board.files_touched:
                    lines.append(f"  • {f['path']} ({f['action']} by {f['by']})")
            return "\n".join(lines)

        lines = [
            f"👥 AI-Team [{self.mode}] · {self.elapsed_s:.1f}s",
            f"📋 Mission: {self.task}",
        ]
        for role_id, output in self.results.items():
            role = BUILTIN_ROLES_BY_ID.get(role_id)
            emoji = role.emoji if role else "🤖"
            name = role.name if role else role_id
            lines.append(f"\n{emoji} **{name}**\n{output.strip()}")
        return "\n".join(lines)


# Named preset squads
PRESET_TEAMS: Dict[str, List[str]] = {
    "dev":      ["planner", "coder", "reviewer", "tester"],
    "fulldev":  ["planner", "coder", "reviewer", "tester", "writer", "devops"],
    "webapp":   ["researcher", "designer", "backend", "frontend", "reviewer", "tester"],
    "product":  ["researcher", "planner", "designer", "backend", "frontend", "tester", "reviewer", "security"],
    "audit":    ["security", "reviewer"],
    "docs":     ["writer"],
    "analysis": ["analyst"],
    "review":   ["reviewer", "security"],
}


def auto_mode(preset: str, custom_roles: List[str]) -> str:
    """
    Pick the best coordination strategy:
    - "parallel" when only independent read/audit/analysis roles run without build/plan steps
    - "team" (Lead-coordinated adaptive collaborative loop) for everything else
    """
    if preset in {"audit", "review", "analysis", "docs"} and not custom_roles:
        return "parallel"
    team_markers = {"researcher", "planner", "designer", "backend", "frontend", "coder", "tester", "devops", "writer"}
    if custom_roles and not any(r in team_markers for r in custom_roles):
        return "parallel"
    return "team"


_PRESET_HINTS = (
    ("audit", ("audit", "keamanan", "security", "vulnerab", "celah")),
    ("review", ("review", "tinjau", "periksa kode", "code review")),
    ("docs", ("dokumentasi", "documentation", "readme", "tulis docs")),
    ("analysis", ("analisis", "analisa", "analyze", "analyse", "laporan data")),
    ("webapp", ("website", "web app", "webapp", "landing page", "dashboard web", "aplikasi web")),
)


def pick_preset(text: str) -> str:
    """Choose a squad from the wording of a task; `dev` is the safe default."""
    low = (text or "").lower()
    for preset, words in _PRESET_HINTS:
        if any(w in low for w in words):
            return preset
    return "dev"


class TeamManager:
    """Coordinates a collaborative AI-Team using TeamBoard, Shared Workspace, Peer Dialogue, & Review Loops."""

    def __init__(
        self,
        llm_client,
        memory=None,
        skill_manager=None,
        root_dir: Optional[Path] = None,
        parent_registry=None,
        include_persistent_memory: bool = True,
        roster: Optional[Roster] = None,
    ) -> None:
        self.roster = roster or get_roster()
        self.llm = llm_client
        self.memory = memory
        self.skill_manager = skill_manager
        self.root_dir = root_dir or config.ROOT_DIR
        self.parent_registry = parent_registry
        self.include_persistent_memory = bool(include_persistent_memory)
        self._last_run: Optional[TeamRun] = None

    def _build_board(
        self,
        goal: str,
        preset: str,
        mode: str,
        roles: List[str],
        include_lead: bool = True,
    ) -> TeamBoard:
        run_id = uuid.uuid4().hex[:8]
        board = TeamBoard(
            run_id=run_id,
            goal=goal,
            preset=preset,
            mode=mode,
            roles=roles,
            workspace_dir=str(self.root_dir),
        )
        if include_lead:
            board.init_agent(
                LEAD_ROLE.id,
                f"{self.roster.get(LEAD_ROLE.id).name} · {LEAD_ROLE.name}",
                LEAD_ROLE.description,
                is_lead=True,
            )
        for rid in roles:
            role = BUILTIN_ROLES_BY_ID.get(rid)
            board.init_agent(
                rid,
                f"{self.roster.get(rid).name} · {role.name if role else rid}",
                role.description if role else "",
                is_lead=False,
            )
        return board

    def _build_peer_consult_fn(self, board: TeamBoard, roles: List[str], collab_depth: int = 0):
        async def _consult(requester: str, recipient: str, question: str, extra_ctx: str = "") -> str:
            if collab_depth >= 2:
                return "Consultation depth limit reached; decide based on Shared Workspace context."
            target_role = LEAD_ROLE if recipient == "lead" else BUILTIN_ROLES_BY_ID.get(recipient)
            if target_role is None:
                avail = ", ".join(["lead"] + roles)
                return f"Role @{recipient} is not found. Available teammates: {avail}"
            peer = self._make_agent(
                target_role,
                board,
                allow_task_creation=(target_role.id == "lead"),
                collab_depth=collab_depth + 1,
            )
            ws_notes = board.get_workspace_notes(limit=8)
            notes_txt = "\n".join(f"- ({n.category}) @{n.author}: {n.title} — {n.content[:220]}" for n in ws_notes)
            combined_ctx = "\n".join(p for p in [extra_ctx, f"Shared Workspace Notes:\n{notes_txt}" if notes_txt else ""] if p)
            return await peer.answer_peer_question(requester=requester, question=question, extra_context=combined_ctx)

        return _consult

    def _make_agent(
        self,
        role: AgentRole,
        board: TeamBoard,
        allow_task_creation: bool = False,
        collab_depth: int = 0,
    ) -> TeamAgent:
        peer_fn = self._build_peer_consult_fn(board, getattr(board, "roles", []), collab_depth=collab_depth) if collab_depth < 2 else None
        return TeamAgent(
            role=role,
            llm_client=self.llm,
            memory=self.memory,
            skill_manager=self.skill_manager,
            root_dir=self.root_dir,
            board=board,
            parent_registry=self.parent_registry,
            allow_task_creation=allow_task_creation,
            include_persistent_memory=self.include_persistent_memory,
            peer_consult_fn=peer_fn,
            collab_depth=collab_depth,
        )

    def _format_context_for_task(self, board: TeamBoard, task: TeamTask) -> str:
        lines: List[str] = []

        if task.reviews_task_id:
            target = board.get_task(task.reviews_task_id)
            if target:
                lines.append("### Deliverable Under Cross-Review:")
                lines.append(
                    f"- [{target.id}] {target.title} (@{target.assigned_to})\n"
                    f"  Result: {target.result[:700]}\n"
                    f"  Files: {', '.join(target.files) if target.files else '(check workspace)'}"
                )

        if task.depends_on:
            lines.append("### Prerequisite Task Results:")
            for dep_id in task.depends_on:
                dep = board.get_task(dep_id)
                if dep and dep.id != task.reviews_task_id:
                    lines.append(f"- [{dep.id}] {dep.title} (@{dep.assigned_to}) [{dep.status}]:\n  {dep.result[:600]}")

        notes = board.get_workspace_notes(limit=12)
        if notes:
            lines.append("\n### Shared Workspace Findings, Specs & Decisions:")
            for n in notes:
                art = f" (files: {', '.join(n.artifacts)})" if n.artifacts else ""
                lines.append(f"- [{n.category.upper()}] @{n.author} — {n.title}{art}: {n.content[:360]}")

        recent_msgs = board.get_messages(for_agent=task.assigned_to, limit=12)
        if recent_msgs:
            lines.append("\n### Recent Team Messages:")
            for m in recent_msgs:
                lines.append(f"- [{m.timestamp}] {m.sender} -> {m.recipient} ({m.kind}): {m.content[:350]}")

        if board.files_touched:
            lines.append("\n### Files Already Created/Modified in Workspace:")
            for f in board.files_touched:
                lines.append(f"- {f['path']} ({f['action']} by @{f['by']})")

        return "\n".join(lines)

    async def _populate_fallback_tasks(self, board: TeamBoard, goal: str, roles: List[str], sequential: bool = False) -> None:
        """Create a dependency-aware collaborative task graph when Lead does not emit custom tasks."""
        if sequential:
            prev_id: Optional[str] = None
            for rid in roles:
                role = BUILTIN_ROLES_BY_ID.get(rid)
                t = await board.create_task(
                    title=f"{role.name if role else rid}: execute mission step",
                    description=f"Handle your specialist responsibilities for the mission: {goal}",
                    assigned_to=rid,
                    depends_on=[prev_id] if prev_id else [],
                    created_by="lead",
                )
                prev_id = t.id
            return

        if board.mode == "parallel":
            for rid in roles:
                role = BUILTIN_ROLES_BY_ID.get(rid)
                await board.create_task(
                    title=f"{role.name if role else rid}: specialist execution",
                    description=f"Independently execute your role for: {goal}",
                    assigned_to=rid,
                    depends_on=[],
                    created_by="lead",
                )
            return

        has_reviewers = any(r in REVIEWER_ROLE_IDS for r in roles)

        # Wave 1: Discovery & Architecture (researcher / planner / designer)
        discovery_ids: List[str] = []
        for rid in roles:
            if rid in ("researcher", "planner"):
                role = BUILTIN_ROLES_BY_ID.get(rid)
                t = await board.create_task(
                    title=f"{role.name if role else rid}: analyze & design architecture",
                    description=f"Inspect existing workspace/constraints and publish findings & specs in Shared Workspace for: {goal}",
                    assigned_to=rid,
                    depends_on=[],
                    created_by="lead",
                    priority=1,
                )
                discovery_ids.append(t.id)

        design_ids: List[str] = list(discovery_ids)
        if "designer" in roles:
            role = BUILTIN_ROLES_BY_ID["designer"]
            t = await board.create_task(
                title=f"{role.name}: UX & UI specification",
                description=f"Design user flow, layout hierarchy, and component specs in Shared Workspace for: {goal}",
                assigned_to="designer",
                depends_on=list(discovery_ids),
                created_by="lead",
                priority=1,
            )
            design_ids.append(t.id)

        # Wave 2: Implementation (backend / frontend / coder / devops / writer / analyst)
        backend_ids: List[str] = []
        build_ids: List[str] = []
        if "backend" in roles:
            role = BUILTIN_ROLES_BY_ID["backend"]
            t = await board.create_task(
                title=f"{role.name}: build API & data layer",
                description=f"Implement backend APIs/models/services, publish API contract to Shared Workspace, for: {goal}",
                assigned_to="backend",
                depends_on=list(discovery_ids),
                created_by="lead",
                priority=2,
                requires_review=has_reviewers,
            )
            backend_ids.append(t.id)
            build_ids.append(t.id)

        for rid in roles:
            if rid in ("frontend", "coder", "devops", "writer", "analyst"):
                role = BUILTIN_ROLES_BY_ID.get(rid)
                deps = list(design_ids)
                if rid == "frontend" and backend_ids:
                    deps = list(dict.fromkeys(design_ids + backend_ids))
                t = await board.create_task(
                    title=f"{role.name if role else rid}: implement deliverables",
                    description=f"Build and write real deliverables grounded in Shared Workspace specs for: {goal}",
                    assigned_to=rid,
                    depends_on=deps,
                    created_by="lead",
                    priority=2,
                    requires_review=(has_reviewers and rid in _BUILD_ROLE_IDS),
                )
                build_ids.append(t.id)

        # Wave 3: Mandatory Cross-Review & Verification (reviewer / tester / security)
        verify_deps = build_ids if build_ids else design_ids
        for rid in roles:
            if rid in REVIEWER_ROLE_IDS:
                role = BUILTIN_ROLES_BY_ID.get(rid)
                await board.create_task(
                    title=f"{role.name if role else rid}: cross-review & verify deliverables",
                    description=(
                        f"Inspect actual workspace deliverables, run verification checks/tests, and call `team_submit_review` "
                        f"with 'approved' or 'changes_requested' for: {goal}"
                    ),
                    assigned_to=rid,
                    depends_on=list(verify_deps),
                    created_by="lead",
                    priority=1,
                    reviews_task_id=build_ids[0] if len(build_ids) == 1 else "",
                )

    def _has_covering_review_task(self, board: TeamBoard, build_task: TeamTask) -> bool:
        """Check whether an open or completed review task already covers build_task.id."""
        for other in board.tasks:
            if other.id == build_task.id:
                continue
            if other.reviews_task_id == build_task.id:
                return True
            deps = board._resolve_deps(other)
            if build_task.id in deps and other.assigned_to in REVIEWER_ROLE_IDS:
                if not other.reviews_task_id:
                    other.reviews_task_id = build_task.id
                return True
        return False

    async def _post_task_review_transition(
        self,
        board: TeamBoard,
        task: TeamTask,
        output: str,
        roles: List[str],
        mode: str,
        task_count_before: int,
    ) -> None:
        """Apply cross-review gate state transitions after a specialist finishes a task."""
        has_reviewers = any(r in REVIEWER_ROLE_IDS for r in roles)
        latest = board.get_task(task.id)
        if not latest or latest.status in ("failed", "blocked", "needs_revision"):
            return

        # 1) Deliverable completed -> enter in_review when review coverage exists or is auto-scheduled
        is_build_deliverable = (
            (latest.assigned_to in _BUILD_ROLE_IDS or latest.requires_review)
            and not latest.reviews_task_id
            and not latest.parent_task_id
        )
        if is_build_deliverable and has_reviewers and mode == "team":
            covered = self._has_covering_review_task(board, latest)
            if not covered and len(board.tasks) < 20:
                reviewer_role = next((r for r in ("reviewer", "tester", "security") if r in roles), "reviewer")
                await board.create_task(
                    title=f"Cross-review {latest.id}: {latest.title[:44]}",
                    description=(
                        f"Perform mandatory cross-review of [{latest.id}] (@{latest.assigned_to}). "
                        f"Inspect actual files/tests and call `team_submit_review(task_id='{latest.id}', verdict='approved'|'changes_requested', feedback=...)`."
                    ),
                    assigned_to=reviewer_role,
                    depends_on=[latest.id],
                    created_by="lead",
                    priority=1,
                    reviews_task_id=latest.id,
                )
                covered = True
            if covered and latest.review_status != "approved":
                await board.update_task(
                    latest.id,
                    status="in_review",
                    review_status="pending_review",
                    result=latest.result or output[:1200],
                )
            return

        # 2) Review task completed -> finalize linked deliverables if reviewer approved cleanly or created no rejections
        is_review_task = bool(latest.reviews_task_id) or latest.assigned_to in REVIEWER_ROLE_IDS
        if is_review_task and latest.status == "completed":
            created_fix = len(board.tasks) > task_count_before and any(
                tk.created_by == latest.assigned_to and tk.id != latest.id
                for tk in board.tasks[task_count_before:]
            )
            linked_targets: List[TeamTask] = []
            if latest.reviews_task_id:
                tgt = board.get_task(latest.reviews_task_id)
                if tgt:
                    linked_targets.append(tgt)
            else:
                for dep_id in board._resolve_deps(latest):
                    tgt = board.get_task(dep_id)
                    if tgt and tgt.status == "in_review":
                        linked_targets.append(tgt)

            for tgt in linked_targets:
                if tgt.status == "in_review" and tgt.review_status != "changes_requested" and not created_fix:
                    await board.update_task(
                        tgt.id,
                        status="completed",
                        review_status="approved",
                        reviewed_by=latest.assigned_to,
                        review_feedback=tgt.review_feedback or output[:400],
                    )

    async def _maybe_replan_with_lead(self, board: TeamBoard, roles: List[str]) -> bool:
        """Invoke Team Leader dynamically when teammates report blockers/findings or failures stall progress."""
        if board.mode != "team" or self.memory is None or self.skill_manager is None:
            return False
        if board.replan_count >= 3:
            return False

        has_failures = any(t.status in ("failed", "blocked") for t in board.tasks)
        has_stalled_open = (not board.get_ready_tasks()) and board.has_open_tasks()
        should_replan = board.needs_replan or has_stalled_open or (has_failures and not board.get_ready_tasks())
        if not should_replan:
            return False

        board.replan_count += 1
        reason = board.replan_reason or ("Task failures/blockers stalled workflow" if has_failures else "Stalled task dependencies")
        board.needs_replan = False
        board.replan_reason = ""
        board.status = "replanning"
        await board.emit("board_update", {"run_id": board.id, "tasks": [t.to_dict() for t in board.tasks]})

        lead_agent = self._make_agent(LEAD_ROLE, board, allow_task_creation=True)
        tasks_before = len(board.tasks)
        reopen_snap = {t.id: t.status for t in board.tasks}
        notes_preview = "\n".join(
            f"- ({n.category} · {n.signal}) @{n.author}: {n.title} — {n.content[:240]}"
            for n in board.get_workspace_notes(limit=10)
        )
        replan_prompt = (
            f"ADAPTIVE REPLANNING CHECKPOINT (#{board.replan_count}) for Mission: {board.goal}\n"
            f"Trigger Reason: {reason}\n\n"
            f"Recent Shared Workspace Notes:\n{notes_preview or '(none)'}\n\n"
            "Call `team_read_board` and `team_read_workspace` now. Adapt the plan based on teammates' findings/failures:\n"
            "- Use `team_reassign_task` to reassign or reopen failed/blocked tasks.\n"
            "- Use `team_create_task` to add missing prerequisite, fix, or recovery tasks.\n"
            "- Post coordination instructions with `team_send_message(recipient='all', ...)`."
        )
        await lead_agent.run(replan_prompt)
        board.status = "executing"

        made_progress = len(board.tasks) > tasks_before or any(
            t.status != reopen_snap.get(t.id) for t in board.tasks
        )
        return made_progress

    async def _run_wave_loop(
        self,
        board: TeamBoard,
        roles: List[str],
        results: Dict[str, str],
        max_waves: int = 16,
    ) -> None:
        """
        Employees work continuously: every role is its own worker that takes the next ready task
        the moment it is free. There is no wave barrier — a slow teammate never holds others back.
        One employee handles one task at a time; different employees run concurrently.
        """
        max_dispatches = max(60, max_waves * 8)
        dispatched = 0
        stall_count = 0
        running: Dict[str, "asyncio.Task[None]"] = {}   # role_id -> task currently being worked

        async def _work(t: TeamTask, role_id: str) -> None:
            role = BUILTIN_ROLES_BY_ID.get(role_id, BUILTIN_ROLES[1])
            employee = self.roster.start_work(role_id, t.title)
            await board.emit("roster_update", {"run_id": board.id, "roster": self.roster.snapshot()})
            await board.update_task(t.id, status="in_progress")
            ctx = self._format_context_for_task(board, t)
            ctx = self.roster.briefing(role_id, role.name) + ("\n\n" + ctx if ctx else "")
            can_create = len(board.tasks) < 20
            task_count_before = len(board.tasks)
            agent = self._make_agent(role, board, allow_task_creation=can_create)
            ok = True
            out = ""
            try:
                out = await agent.run(task=t.description, context=ctx, task_id=t.id)
                ok = not out.startswith("Error in ")
                results[role_id] = f"{results[role_id]}\n\n{out}" if results.get(role_id) else out

                current_status = next((tk.status for tk in board.tasks if tk.id == t.id), "in_progress")
                if current_status == "in_progress":
                    await board.update_task(t.id, status="completed" if ok else "failed", result=out[:1200])

                await self._post_task_review_transition(
                    board=board, task=t, output=out, roles=roles,
                    mode=board.mode, task_count_before=task_count_before,
                )
            finally:
                self.roster.finish_work(role_id, t.title, out or "(no output)", ok=ok)
                await board.set_agent_state(role_id, "waiting", current_task="")
                await board.emit("roster_update", {"run_id": board.id, "roster": self.roster.snapshot()})
            _ = employee

        def _role_for(t: TeamTask) -> str:
            if t.assigned_to in BUILTIN_ROLES_BY_ID:
                return t.assigned_to
            return roles[0] if roles else "coder"

        try:
            while True:
                await board.propagate_dependency_blocks()

                if board.needs_replan and not running:
                    await self._maybe_replan_with_lead(board, roles)

                # Hand every ready task to its employee if that employee is free.
                started = False
                for t in board.get_ready_tasks():
                    rid = _role_for(t)
                    if rid in running or dispatched >= max_dispatches:
                        continue
                    dispatched += 1
                    started = True
                    stall_count = 0
                    running[rid] = asyncio.create_task(_work(t, rid))

                if running:
                    done, _pending = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
                    for rid in [r for r, tk in running.items() if tk in done]:
                        tk = running.pop(rid)
                        exc = tk.exception() if not tk.cancelled() else None
                        if exc is not None:
                            logger.error("[Team:%s] worker crashed: %s", rid, exc)
                    continue

                if started:
                    continue
                if dispatched >= max_dispatches:
                    break

                # Nobody is working and nothing is ready: replan once, or recover a stalled graph.
                if await self._maybe_replan_with_lead(board, roles):
                    continue
                if board.has_open_tasks():
                    unblocked = await board.unblock_stalled_tasks()
                    if unblocked:
                        stall_count += 1
                        if stall_count <= 3:
                            continue
                break
        except asyncio.CancelledError:
            for tk in running.values():
                tk.cancel()
            await asyncio.gather(*running.values(), return_exceptions=True)
            raise

    async def run_team(
        self,
        task: str,
        roles: Optional[List[str]] = None,
        preset: str = "dev",
        mode: Optional[str] = None,
        board: Optional[TeamBoard] = None,
        progress_cb: Optional[Callable[[str, str], Any]] = None,
    ) -> TeamRun:
        """
        Execute a collaborative AI-Team mission with Shared Workspace, Peer Consultation,
        Mandatory Cross-Review, Adaptive Replanning, & Final Integration.
        """
        selected_roles = list(roles) if roles else list(PRESET_TEAMS.get(preset, PRESET_TEAMS["dev"]))
        resolved_mode = mode or auto_mode(preset, selected_roles if roles else [])
        if resolved_mode == "pipeline":
            resolved_mode = "sequential"

        if board is None:
            board = self._build_board(
                goal=task,
                preset=preset,
                mode=resolved_mode,
                roles=selected_roles,
                include_lead=(resolved_mode == "team"),
            )

        start = time.monotonic()
        results: Dict[str, str] = {}

        if progress_cb:
            async def _bridge(ev_type: str, payload: Dict[str, Any]):
                if ev_type == "agent_update":
                    ag = payload.get("agent", {})
                    if ag.get("state") == "done" and payload.get("role_id") != "lead":
                        res = progress_cb(payload["role_id"], ag.get("output", ""))
                        if asyncio.iscoroutine(res):
                            await res
            board.subscribe(_bridge)

        try:
            await board.post_message("user", "lead", task, kind="user")

            # Phase 1: Leader Strategy & Task Graph
            if resolved_mode == "team" and self.memory is not None and self.skill_manager is not None:
                board.status = "planning"
                await board.emit("board_update", {"run_id": board.id, "tasks": [t.to_dict() for t in board.tasks]})
                lead_agent = self._make_agent(LEAD_ROLE, board, allow_task_creation=True)
                roster_desc = ", ".join(
                    f"@{r} ({BUILTIN_ROLES_BY_ID[r].name})" for r in selected_roles if r in BUILTIN_ROLES_BY_ID
                )
                try:
                    from ..tools.filesystem import get_filesystem_tools
                    fs_tools = get_filesystem_tools(self.root_dir)
                    list_dir_tool = next((t for t in fs_tools if t.name == "list_dir"), None)
                    if list_dir_tool:
                        ws_snapshot = await list_dir_tool.handler(path=".")
                        ws_snapshot = str(ws_snapshot)[:600]
                    else:
                        ws_snapshot = f"Workspace root: {self.root_dir}"
                except Exception:
                    ws_snapshot = f"Workspace root: {self.root_dir}"

                lead_prompt = (
                    f"User Mission: {task}\n\n"
                    f"Available Team Roster: {roster_desc}\n\n"
                    f"Workspace Snapshot:\n{ws_snapshot}\n\n"
                    "Plan this mission for the collaborative AI-Team by creating tasks on the Shared Task Board.\n\n"
                    "RULES:\n"
                    "1. Call `team_create_task` for each task with priority (1=high, 2=normal) and `requires_review=true` on build/code deliverables.\n"
                    "2. `depends_on` must contain ONLY exact task IDs like ['T1'] or ['T1','T2'] (use [] for parallel tasks).\n"
                    "3. Include review/QA tasks assigned to reviewer/tester/security depending on the build task(s).\n"
                    "4. Publish strategy/kickoff via `team_publish_note(category='architecture', ...)` and `team_send_message(recipient='all', ...)`.\n"
                    "5. Do NOT ask the user questions. Create tasks NOW."
                )
                await lead_agent.run(lead_prompt)

            if not board.tasks:
                await self._populate_fallback_tasks(
                    board,
                    goal=task,
                    roles=selected_roles,
                    sequential=(resolved_mode == "sequential"),
                )

            # Phase 2: Adaptive Wave Execution + Peer Dialogue + Review Loops
            board.status = "executing"
            await board.emit("board_update", {"run_id": board.id, "tasks": [t.to_dict() for t in board.tasks]})
            await self._run_wave_loop(board, selected_roles, results)

            # Phase 3: Final Integration & Verification
            unresolved = [t for t in board.tasks if t.status in ("failed", "blocked", "needs_revision", "in_review", "pending")]
            if resolved_mode == "team" and self.memory is not None and self.skill_manager is not None:
                board.status = "integrating"
                lead_agent = self._make_agent(LEAD_ROLE, board, allow_task_creation=False)
                synth_prompt = (
                    f"Integration & Final Verification for mission '{task}'.\n"
                    "Call `team_read_board`, `team_read_workspace`, and `team_read_messages`, then produce a concise, "
                    "factual final integration report listing verified deliverables, files created/modified, "
                    "cross-review verdicts, test outputs, and any remaining blockers or unresolved tasks."
                )
                summary = await lead_agent.run(synth_prompt)
                if not summary or summary.strip() in ("", "No output.", f"{LEAD_ROLE.name} completed assigned actions."):
                    completed = [t for t in board.tasks if t.status == "completed"]
                    lines = [f"Mission: {task}\n"]
                    for t in completed:
                        lines.append(f"✓ [{t.id}] {t.title} (@{t.assigned_to})")
                        if t.result:
                            lines.append(f"  → {t.result[:300]}")
                    if unresolved:
                        lines.append("\nUnresolved / Blocked Tasks:")
                        for t in unresolved:
                            lines.append(f"✗ [{t.id}] ({t.status}) {t.title} (@{t.assigned_to}): {t.result[:220]}")
                    if board.files_touched:
                        lines.append("\nFiles created/modified:")
                        for f in board.files_touched:
                            lines.append(f"  • {f['path']} ({f['action']} by @{f['by']})")
                    summary = "\n".join(lines) if len(lines) > 1 else f"Mission '{task}' processed {len(board.tasks)} tasks."
                board.summary = summary
                await board.post_message("lead", "all", summary, kind="status")
            else:
                board.summary = "\n\n".join(
                    f"### {BUILTIN_ROLES_BY_ID[r].name if r in BUILTIN_ROLES_BY_ID else r}\n{txt}"
                    for r, txt in results.items()
                )

            hard_failures = [t for t in board.tasks if t.status in ("failed", "blocked", "needs_revision")]
            completed_tasks = [t for t in board.tasks if t.status == "completed"]
            if hard_failures and not completed_tasks:
                board.status = "failed"
            elif hard_failures:
                board.status = "completed_with_issues"
            else:
                board.status = "completed"

            board.done = True
            board.total_elapsed = round(time.monotonic() - start, 1)
            await board.emit("run_done", {"run": board.to_dict()})

            run = TeamRun(
                task=task,
                mode=resolved_mode,
                roles_used=selected_roles,
                results=results,
                elapsed_s=board.total_elapsed,
                board=board,
            )
            self._last_run = run
            return run

        except asyncio.CancelledError:
            board.status = "cancelled"
            board.done = True
            board.total_elapsed = round(time.monotonic() - start, 1)
            for t in board.tasks:
                if t.status in ("pending", "in_progress", "in_review", "needs_revision"):
                    await board.update_task(t.id, status="blocked", result="Cancelled by user")
            await board.post_message("lead", "all", "Team mission cancelled by user.", kind="status")
            await board.emit("run_done", {"run": board.to_dict()})
            raise

        except Exception as exc:
            board.status = "failed"
            board.error = str(exc)
            board.done = True
            board.total_elapsed = round(time.monotonic() - start, 1)
            await board.emit("error", {"msg": str(exc)})
            await board.emit("run_done", {"run": board.to_dict()})
            return TeamRun(
                task=task,
                mode=resolved_mode,
                roles_used=selected_roles,
                results=results,
                elapsed_s=board.total_elapsed,
                error=str(exc),
                board=board,
            )

    async def handle_followup(self, board: TeamBoard, prompt: str) -> TeamRun:
        """Steer or assign follow-up work to the team on an existing board/workspace."""
        text = prompt.strip()
        target_role: Optional[str] = None
        if text.startswith("@"):
            first, _, rest = text.partition(" ")
            candidate = first[1:].strip().lower()
            if candidate in BUILTIN_ROLES_BY_ID:
                target_role = candidate
                text = rest.strip() or text

        board.done = False
        board.status = "executing"
        await board.post_message("user", target_role or "lead", prompt, kind="user")

        if target_role:
            await board.create_task(
                title=f"Follow-up: {text[:60]}",
                description=text,
                assigned_to=target_role,
                depends_on=[],
                created_by="user",
                priority=1,
            )
        elif self.memory is not None and self.skill_manager is not None:
            lead_agent = self._make_agent(LEAD_ROLE, board, allow_task_creation=True)
            await lead_agent.run(
                f"User follow-up request: {text}\n\n"
                "Inspect `team_read_board` and `team_read_workspace`, then create follow-up task(s) via `team_create_task`."
            )
            if not board.get_ready_tasks():
                fallback_role = "coder" if "coder" in board.roles else board.roles[0]
                await board.create_task(
                    title=f"Follow-up: {text[:60]}",
                    description=text,
                    assigned_to=fallback_role,
                    depends_on=[],
                    created_by="user",
                    priority=1,
                )
        else:
            fallback_role = "coder" if "coder" in board.roles else board.roles[0]
            await board.create_task(
                title=f"Follow-up: {text[:60]}",
                description=text,
                assigned_to=fallback_role,
                depends_on=[],
                created_by="user",
                priority=1,
            )

        results: Dict[str, str] = {}
        start = time.monotonic()
        await self._run_wave_loop(board, board.roles, results)
        hard_failures = [t for t in board.tasks if t.status in ("failed", "blocked", "needs_revision")]
        board.status = "completed_with_issues" if hard_failures else "completed"
        board.done = True
        board.total_elapsed = round(time.monotonic() - board._start_mono, 1)
        summary = "\n\n".join(results.values()) or "Follow-up completed."
        board.summary = summary
        await board.post_message("lead", "all", summary, kind="status")
        await board.emit("run_done", {"run": board.to_dict()})

        run = TeamRun(
            task=text,
            mode=board.mode,
            roles_used=board.roles,
            results=results,
            elapsed_s=round(time.monotonic() - start, 1),
            board=board,
        )
        self._last_run = run
        return run

    # ------------------------------------------------------------------
    # Backwards-compatible methods (delegate to unified run_team engine)
    # ------------------------------------------------------------------

    async def run_pipeline(self, task: str, roles: List[str], progress_cb=None) -> TeamRun:
        return await self.run_team(task=task, roles=roles, mode="sequential", progress_cb=progress_cb)

    async def run_parallel(self, task: str, roles: List[str], progress_cb=None) -> TeamRun:
        return await self.run_team(task=task, roles=roles, mode="parallel", progress_cb=progress_cb)

    async def run_single(self, task: str, role_id: str) -> TeamRun:
        start = time.monotonic()
        board = self._build_board(goal=task, preset="single", mode="single", roles=[role_id], include_lead=False)
        role = BUILTIN_ROLES_BY_ID.get(role_id)
        if not role:
            return TeamRun(task=task, mode="single", roles_used=[role_id], error=f"Unknown role: `{role_id}`")
        agent = self._make_agent(role, board, allow_task_creation=False)
        result = await agent.run(task=task)
        elapsed = round(time.monotonic() - start, 1)
        run = TeamRun(task=task, mode="single", roles_used=[role_id], results={role_id: result}, elapsed_s=elapsed, board=board)
        self._last_run = run
        return run

    async def run_preset(self, task: str, preset: str, mode: Optional[str] = None, progress_cb=None) -> TeamRun:
        roles = PRESET_TEAMS.get(preset.lower())
        if not roles:
            return TeamRun(
                task=task,
                mode=mode or "team",
                roles_used=[],
                error=f"Unknown preset: `{preset}`. Available: {', '.join(PRESET_TEAMS)}",
            )
        return await self.run_team(task=task, roles=roles, preset=preset.lower(), mode=mode, progress_cb=progress_cb)

    @staticmethod
    def list_roles() -> List[AgentRole]:
        return BUILTIN_ROLES

    @staticmethod
    def list_presets() -> Dict[str, List[str]]:
        return PRESET_TEAMS

    @property
    def last_run(self) -> Optional[TeamRun]:
        return self._last_run
