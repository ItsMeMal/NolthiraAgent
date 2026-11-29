"""
nolthira/team/board.py
Shared Task Board, Active Shared Workspace, Threaded Team Mailbox, Tool Log, and Artifact Tracker.

Provides the shared collaborative state for a real multi-agent AI-Team:
  - TeamTask      : tasks with priority, dependencies, review status, and revision tracking
  - SharedNote    : active workspace findings, architectural decisions, specs, & signals
  - TeamMessage   : threaded inter-agent / lead / user communication bus
  - TeamToolEvent : live tool invocations (write_file, read_file, run_command, ...)
  - TeamBoard     : async-safe workspace state + live event pub/sub
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional


EventCallback = Callable[[str, Dict[str, Any]], Any]

REVIEWER_ROLE_IDS = {"reviewer", "tester", "security"}


def _now_hms() -> str:
    return time.strftime("%H:%M:%S")


def normalize_task_id(raw: Any) -> str:
    """Normalize task ID references like 't1', '1', 'T1: Build UI' -> 'T1'."""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^[Tt]?(\d+)\b", s)
    if m:
        return f"T{m.group(1)}"
    return s


def normalize_depends_on(depends_on: Any) -> List[str]:
    """Safely normalize depends_on from list, JSON array string, or comma-separated string."""
    if not depends_on:
        return []
    items: List[Any]
    if isinstance(depends_on, str):
        s = depends_on.strip()
        if not s:
            return []
        if s.startswith("[") and s.endswith("]"):
            try:
                parsed = json.loads(s)
                items = parsed if isinstance(parsed, list) else [s]
            except Exception:
                items = [x.strip() for x in s.strip("[]").split(",")]
        else:
            items = [x.strip() for x in s.split(",")]
    elif isinstance(depends_on, (list, tuple, set)):
        items = list(depends_on)
    else:
        items = [depends_on]

    out: List[str] = []
    for item in items:
        norm = normalize_task_id(item)
        if norm and norm not in out:
            out.append(norm)
    return out


@dataclass
class TeamTask:
    id: str
    title: str
    description: str
    assigned_to: str
    status: str = "pending"  # pending | in_progress | in_review | needs_revision | completed | failed | blocked
    depends_on: List[str] = field(default_factory=list)
    result: str = ""
    files: List[str] = field(default_factory=list)
    created_by: str = "lead"
    created_at: str = field(default_factory=_now_hms)
    updated_at: str = field(default_factory=_now_hms)
    priority: int = 2  # 1=high, 2=normal, 3=low
    requires_review: bool = False
    review_status: str = ""  # "" | pending_review | approved | changes_requested
    reviewed_by: str = ""
    review_feedback: str = ""
    reviews_task_id: str = ""
    parent_task_id: str = ""
    revision_round: int = 0
    max_revisions: int = 2

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SharedNote:
    id: str
    author: str
    category: str  # finding | architecture | decision | spec | review | bug | integration
    title: str
    content: str
    artifacts: List[str] = field(default_factory=list)
    signal: str = "info"  # info | needs_help | replan | blocker
    timestamp: str = field(default_factory=_now_hms)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TeamMessage:
    id: str
    sender: str
    recipient: str  # "all" | "lead" | role_id | "user"
    content: str
    kind: str = "chat"  # directive | handoff | feedback | question | answer | debate | status | user | chat
    timestamp: str = field(default_factory=_now_hms)
    thread_id: str = ""
    reply_to: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TeamToolEvent:
    id: str
    agent_id: str
    role_name: str
    tool_name: str
    args_summary: str
    status: str = "running"  # running | done | error
    result_preview: str = ""
    elapsed: float = 0.0
    timestamp: str = field(default_factory=_now_hms)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TeamBoard:
    """Shared collaborative state and real-time event hub for one AI-Team mission."""

    def __init__(
        self,
        run_id: str,
        goal: str,
        preset: str,
        mode: str,
        roles: List[str],
        workspace_dir: str = "",
    ) -> None:
        self.id = run_id
        self.goal = goal
        self.preset = preset
        self.mode = mode  # "team" | "parallel" | "sequential"
        self.roles = list(roles)
        self.workspace_dir = workspace_dir
        self.status = "planning"  # planning | executing | reviewing | integrating | completed | completed_with_issues | cancelled | failed
        self.started_at = _now_hms()
        self._start_mono = time.monotonic()
        self.total_elapsed: float = 0.0
        self.done: bool = False
        self.summary: str = ""
        self.error: Optional[str] = None

        self._lock = asyncio.Lock()
        self._task_seq = 0
        self._subscribers: List[EventCallback] = []

        self.tasks: List[TeamTask] = []
        self.shared_notes: List[SharedNote] = []
        self.messages: List[TeamMessage] = []
        self.tool_events: List[TeamToolEvent] = []
        self.files_touched: List[Dict[str, str]] = []  # [{"path": ..., "action": ..., "by": ..., "timestamp": ...}]
        self.agents: Dict[str, Dict[str, Any]] = {}

        # Adaptive planning signals
        self.needs_replan: bool = False
        self.replan_reason: str = ""
        self.replan_count: int = 0

    # ------------------------------------------------------------------
    # Event subscription
    # ------------------------------------------------------------------

    def subscribe(self, cb: EventCallback) -> None:
        if cb not in self._subscribers:
            self._subscribers.append(cb)

    def unsubscribe(self, cb: EventCallback) -> None:
        if cb in self._subscribers:
            self._subscribers.remove(cb)

    async def emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        self.total_elapsed = round(time.monotonic() - self._start_mono, 1)
        for cb in list(self._subscribers):
            try:
                res = cb(event_type, payload)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Agent state tracking
    # ------------------------------------------------------------------

    def init_agent(self, role_id: str, name: str, description: str = "", is_lead: bool = False) -> None:
        self.agents[role_id] = {
            "id": role_id,
            "name": name,
            "description": description,
            "is_lead": is_lead,
            "state": "waiting",  # waiting | thinking | tool | consulting | done | error | cancelled
            "current_task": "",
            "current_tool": "",
            "tool_count": 0,
            "elapsed": 0.0,
            "output": "",
            "_started": 0.0,
        }

    async def set_agent_state(
        self,
        role_id: str,
        state: str,
        current_task: Optional[str] = None,
        current_tool: Optional[str] = None,
        output: Optional[str] = None,
        increment_tool: bool = False,
    ) -> None:
        async with self._lock:
            ag = self.agents.get(role_id)
            if not ag:
                return
            if state in ("thinking", "tool", "consulting") and not ag.get("_started"):
                ag["_started"] = time.monotonic()
            if ag.get("_started"):
                ag["elapsed"] = round(time.monotonic() - ag["_started"], 1)
            ag["state"] = state
            if current_task is not None:
                ag["current_task"] = current_task
            if current_tool is not None:
                ag["current_tool"] = current_tool
            elif state != "tool":
                ag["current_tool"] = ""
            if increment_tool:
                ag["tool_count"] = int(ag.get("tool_count", 0)) + 1
            if output is not None:
                ag["output"] = output
            snapshot = {k: v for k, v in ag.items() if not k.startswith("_")}

        await self.emit("agent_update", {"run_id": self.id, "role_id": role_id, "agent": snapshot})

    # ------------------------------------------------------------------
    # Task Board operations (Priority + Dependencies + Review State)
    # ------------------------------------------------------------------

    async def create_task(
        self,
        title: str,
        description: str,
        assigned_to: str,
        depends_on: Any = None,
        created_by: str = "lead",
        priority: int = 2,
        requires_review: bool = False,
        reviews_task_id: str = "",
        parent_task_id: str = "",
        revision_round: int = 0,
    ) -> TeamTask:
        try:
            prio = max(1, min(3, int(priority)))
        except (TypeError, ValueError):
            prio = 2
        async with self._lock:
            self._task_seq += 1
            tid = f"T{self._task_seq}"
            deps = [d for d in normalize_depends_on(depends_on) if d != tid]
            task = TeamTask(
                id=tid,
                title=title.strip(),
                description=description.strip(),
                assigned_to=assigned_to.strip().lower(),
                depends_on=deps,
                created_by=created_by,
                priority=prio,
                requires_review=bool(requires_review),
                reviews_task_id=normalize_task_id(reviews_task_id) if reviews_task_id else "",
                parent_task_id=normalize_task_id(parent_task_id) if parent_task_id else "",
                revision_round=int(revision_round or 0),
            )
            self.tasks.append(task)
        await self.emit("board_update", {"run_id": self.id, "tasks": [t.to_dict() for t in self.tasks]})
        return task

    async def update_task(
        self,
        task_id: str,
        status: Optional[str] = None,
        result: Optional[str] = None,
        files: Optional[List[str]] = None,
        assigned_to: Optional[str] = None,
        priority: Optional[int] = None,
        review_status: Optional[str] = None,
        reviewed_by: Optional[str] = None,
        review_feedback: Optional[str] = None,
        revision_round: Optional[int] = None,
        description: Optional[str] = None,
        depends_on: Any = None,
    ) -> Optional[TeamTask]:
        norm_id = normalize_task_id(task_id)
        updated: Optional[TeamTask] = None
        async with self._lock:
            for t in self.tasks:
                if t.id == norm_id or t.id.lower() == str(task_id).strip().lower():
                    if status:
                        t.status = status
                    if result is not None:
                        t.result = result
                    if files:
                        for f in files:
                            if f not in t.files:
                                t.files.append(f)
                    if assigned_to is not None and assigned_to.strip():
                        t.assigned_to = assigned_to.strip().lower()
                    if priority is not None:
                        try:
                            t.priority = max(1, min(3, int(priority)))
                        except (TypeError, ValueError):
                            pass
                    if review_status is not None:
                        t.review_status = review_status
                    if reviewed_by is not None:
                        t.reviewed_by = reviewed_by
                    if review_feedback is not None:
                        t.review_feedback = review_feedback
                    if revision_round is not None:
                        t.revision_round = int(revision_round)
                    if description is not None:
                        t.description = description
                    if depends_on is not None:
                        t.depends_on = [d for d in normalize_depends_on(depends_on) if d != t.id]
                    t.updated_at = _now_hms()
                    updated = t
                    break
        if updated:
            await self.emit("board_update", {"run_id": self.id, "tasks": [t.to_dict() for t in self.tasks]})
        return updated

    async def reassign_task(
        self,
        task_id: str,
        new_assignee: str,
        reason: str = "",
        updated_description: Optional[str] = None,
    ) -> Optional[TeamTask]:
        """Reassign a failed, blocked, or pending task to another specialist and re-open it cleanly."""
        norm_id = normalize_task_id(task_id)
        reassigned: Optional[TeamTask] = None
        async with self._lock:
            for t in self.tasks:
                if t.id == norm_id or t.id.lower() == str(task_id).strip().lower():
                    t.assigned_to = new_assignee.strip().lower()
                    if t.status in ("failed", "blocked", "needs_revision"):
                        t.status = "pending"
                    t.priority = 1
                    if updated_description:
                        t.description = updated_description.strip()
                    elif reason:
                        t.description = f"{t.description}\n\n[Leader Reassignment Note]: {reason.strip()}"
                    t.updated_at = _now_hms()
                    reassigned = t
                    break
        if reassigned:
            await self.emit("board_update", {"run_id": self.id, "tasks": [t.to_dict() for t in self.tasks]})
        return reassigned

    def get_task(self, task_id: str) -> Optional[TeamTask]:
        norm_id = normalize_task_id(task_id)
        for t in self.tasks:
            if t.id == norm_id or t.id.lower() == str(task_id).strip().lower():
                return t
        return None

    def _resolve_deps(self, task: TeamTask) -> List[str]:
        """Resolve dependency entries to real task IDs on this board (ignoring phantom refs)."""
        all_ids = {t.id for t in self.tasks}
        resolved: List[str] = []
        for dep in task.depends_on:
            norm = normalize_task_id(dep)
            if norm in all_ids and norm != task.id:
                resolved.append(norm)
            else:
                role_match = [t.id for t in self.tasks if t.assigned_to == dep.lower() and t.id != task.id]
                resolved.extend(role_match)
        return resolved

    def _dep_satisfied_for_task(self, dep_task: TeamTask, candidate: TeamTask) -> bool:
        """Reviewers/testers can inspect deliverables in 'in_review'; other tasks require 'completed'."""
        if dep_task.status == "completed":
            return True
        is_review_consumer = (
            candidate.reviews_task_id == dep_task.id
            or candidate.assigned_to in REVIEWER_ROLE_IDS
        )
        if is_review_consumer and dep_task.status == "in_review":
            return True
        return False

    def get_ready_tasks(self) -> List[TeamTask]:
        """Return pending tasks whose dependencies are satisfied, ordered by priority."""
        task_map = {t.id: t for t in self.tasks}
        failed_ids = {t.id for t in self.tasks if t.status in ("failed", "blocked")}
        indexed_ready: List[tuple[int, int, TeamTask]] = []
        for idx, t in enumerate(self.tasks):
            if t.status != "pending":
                continue
            deps = self._resolve_deps(t)
            if any(dep in failed_ids for dep in deps):
                continue
            if all(self._dep_satisfied_for_task(task_map[dep], t) for dep in deps if dep in task_map):
                indexed_ready.append((t.priority, idx, t))
        indexed_ready.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in indexed_ready]

    async def propagate_dependency_blocks(self) -> List[TeamTask]:
        """Mark pending tasks whose upstream prerequisite failed/blocked as 'blocked'."""
        blocked_now: List[TeamTask] = []
        async with self._lock:
            changed = True
            while changed:
                changed = False
                failed_map = {t.id: t for t in self.tasks if t.status in ("failed", "blocked")}
                for t in self.tasks:
                    if t.status != "pending":
                        continue
                    deps = self._resolve_deps(t)
                    bad = [d for d in deps if d in failed_map]
                    if bad:
                        t.status = "blocked"
                        t.result = f"Blocked: prerequisite {', '.join(bad)} failed/blocked."
                        t.updated_at = _now_hms()
                        blocked_now.append(t)
                        changed = True
        if blocked_now:
            await self.emit("board_update", {"run_id": self.id, "tasks": [t.to_dict() for t in self.tasks]})
        return blocked_now

    async def unblock_stalled_tasks(self) -> bool:
        """Last-resort recovery only when circular pending deps exist with zero failed tasks."""
        await self.propagate_dependency_blocks()
        target: Optional[TeamTask] = None
        async with self._lock:
            failed_ids = {t.id for t in self.tasks if t.status in ("failed", "blocked")}
            for t in self.tasks:
                if t.status == "pending":
                    deps = self._resolve_deps(t)
                    if not any(d in failed_ids for d in deps):
                        t.depends_on = []
                        target = t
                        break
        if target:
            await self.emit("board_update", {"run_id": self.id, "tasks": [t.to_dict() for t in self.tasks]})
            return True
        return False

    def has_open_tasks(self) -> bool:
        return any(t.status in ("pending", "in_progress", "in_review", "needs_revision") for t in self.tasks)

    # ------------------------------------------------------------------
    # Active Shared Workspace (Findings, Decisions, Specs, Bug Reports)
    # ------------------------------------------------------------------

    async def publish_note(
        self,
        author: str,
        category: str,
        title: str,
        content: str,
        artifacts: Optional[List[str]] = None,
        signal: str = "info",
    ) -> SharedNote:
        norm_sig = (signal or "info").strip().lower()
        note = SharedNote(
            id=uuid.uuid4().hex[:8],
            author=author.strip().lower(),
            category=(category or "finding").strip().lower(),
            title=title.strip(),
            content=content.strip(),
            artifacts=[str(a).strip() for a in (artifacts or []) if str(a).strip()],
            signal=norm_sig,
        )
        async with self._lock:
            self.shared_notes.append(note)
            if len(self.shared_notes) > 100:
                self.shared_notes = self.shared_notes[-100:]
            if norm_sig in ("replan", "blocker"):
                self.needs_replan = True
                self.replan_reason = f"[{note.author}] {note.title}: {note.content[:180]}"
        await self.emit("workspace_note", {"run_id": self.id, "note": note.to_dict()})
        return note

    def get_workspace_notes(self, category: Optional[str] = None, limit: int = 25) -> List[SharedNote]:
        notes = self.shared_notes
        if category:
            cat = category.strip().lower()
            notes = [n for n in notes if n.category == cat]
        return notes[-limit:]

    # ------------------------------------------------------------------
    # Threaded Team Mailbox
    # ------------------------------------------------------------------

    async def post_message(
        self,
        sender: str,
        recipient: str,
        content: str,
        kind: str = "chat",
        thread_id: str = "",
        reply_to: str = "",
    ) -> TeamMessage:
        msg = TeamMessage(
            id=uuid.uuid4().hex[:8],
            sender=sender,
            recipient=recipient or "all",
            content=content.strip(),
            kind=kind,
            thread_id=thread_id or uuid.uuid4().hex[:6],
            reply_to=reply_to,
        )
        async with self._lock:
            self.messages.append(msg)
            if len(self.messages) > 250:
                self.messages = self.messages[-250:]
        await self.emit("message", {"run_id": self.id, "message": msg.to_dict()})
        return msg

    def get_messages(self, for_agent: Optional[str] = None, limit: int = 30) -> List[TeamMessage]:
        if not for_agent:
            return self.messages[-limit:]
        filtered = [
            m for m in self.messages
            if m.recipient in ("all", for_agent) or m.sender == for_agent
        ]
        return filtered[-limit:]

    # ------------------------------------------------------------------
    # Tool Events & Files
    # ------------------------------------------------------------------

    async def record_tool_start(
        self,
        agent_id: str,
        role_name: str,
        tool_name: str,
        args_summary: str,
    ) -> str:
        ev = TeamToolEvent(
            id=uuid.uuid4().hex[:8],
            agent_id=agent_id,
            role_name=role_name,
            tool_name=tool_name,
            args_summary=args_summary[:180],
            status="running",
        )
        async with self._lock:
            self.tool_events.append(ev)
            if len(self.tool_events) > 250:
                self.tool_events = self.tool_events[-250:]
        await self.emit("tool_event", {"run_id": self.id, "event": ev.to_dict()})
        return ev.id

    async def record_tool_end(
        self,
        agent_id: str,
        tool_name: str,
        result_preview: str,
        elapsed: float,
        is_error: bool = False,
    ) -> None:
        target: Optional[TeamToolEvent] = None
        async with self._lock:
            for ev in reversed(self.tool_events):
                if ev.agent_id == agent_id and ev.tool_name == tool_name and ev.status == "running":
                    ev.status = "error" if is_error else "done"
                    ev.result_preview = (result_preview or "")[:300]
                    ev.elapsed = round(elapsed, 2)
                    target = ev
                    break
        if target:
            await self.emit("tool_event", {"run_id": self.id, "event": target.to_dict()})

    async def record_file(self, path: str, action: str, agent_id: str) -> None:
        clean_path = str(path).strip()
        if not clean_path:
            return
        entry = {
            "path": clean_path,
            "action": action,
            "by": agent_id,
            "timestamp": _now_hms(),
        }
        async with self._lock:
            existing = next((f for f in self.files_touched if f["path"] == clean_path), None)
            if existing:
                existing["action"] = action
                existing["by"] = agent_id
                existing["timestamp"] = entry["timestamp"]
            else:
                self.files_touched.append(entry)
        await self.emit("file_touched", {"run_id": self.id, "files": list(self.files_touched), "latest": entry})

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "task": self.goal,
            "goal": self.goal,
            "preset": self.preset,
            "mode": self.mode,
            "status": self.status,
            "roles": list(self.roles),
            "workspace_dir": self.workspace_dir,
            "started_at": self.started_at,
            "total_elapsed": round(time.monotonic() - self._start_mono, 1) if not self.done else self.total_elapsed,
            "done": self.done,
            "summary": self.summary,
            "error": self.error,
            "needs_replan": self.needs_replan,
            "replan_count": self.replan_count,
            "agents": {
                k: {ak: av for ak, av in v.items() if not ak.startswith("_")}
                for k, v in self.agents.items()
            },
            "tasks": [t.to_dict() for t in self.tasks],
            "shared_notes": [n.to_dict() for n in self.shared_notes],
            "messages": [m.to_dict() for m in self.messages],
            "tool_events": [e.to_dict() for e in self.tool_events],
            "files_touched": list(self.files_touched),
        }
