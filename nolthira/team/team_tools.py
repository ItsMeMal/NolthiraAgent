"""
nolthira/team/team_tools.py
Builds role-scoped ToolRegistry instances for Team Lead and Specialist Teammates.

Combines real Nolthira workspace tools (filesystem, terminal, web, memory, skills, MCP)
with collaborative AI-Team tools:
  - Shared Task Board (read, update, create, reassign)
  - Active Shared Workspace (publish notes/findings/specs, read workspace context)
  - Peer-to-Peer Dialogue (live team_ask_teammate consultation, threaded mailbox)
  - Mandatory Cross-Review Loop (team_submit_review -> approved | changes_requested + auto-revision)
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ..tools.base import Tool, ToolRegistry
from ..tools.filesystem import get_filesystem_tools
from ..tools.terminal import get_terminal_tools
from ..tools.web import get_web_tools
from ..tools.memory_tools import get_memory_tools
from ..tools.skill_tools import get_skill_tools
from .board import TeamBoard


PeerConsultFn = Callable[[str, str, str, str], Awaitable[str]]


def _wrap_file_tracker(tool: Tool, board: TeamBoard, agent_id: str) -> Tool:
    """Wrap write_file / patch_file so successful edits automatically register on TeamBoard."""
    orig_handler = tool.handler

    async def tracked_handler(**kwargs) -> Any:
        if inspect.iscoroutinefunction(orig_handler):
            res = await orig_handler(**kwargs)
        else:
            res = orig_handler(**kwargs)

        res_str = str(res)
        path = kwargs.get("path", "")
        if path and res_str.startswith("Successfully"):
            action = "written" if tool.name == "write_file" else "patched"
            await board.record_file(path=path, action=action, agent_id=agent_id)
        return res

    return Tool(
        name=tool.name,
        description=tool.description,
        parameters=tool.parameters,
        handler=tracked_handler,
    )


def get_team_collaboration_tools(
    board: TeamBoard,
    agent_id: str,
    allow_task_creation: bool = True,
    peer_consult_fn: Optional[PeerConsultFn] = None,
) -> List[Tool]:
    """Create shared Task Board, Shared Workspace, Peer Consultation, and Cross-Review tools."""

    async def team_read_board() -> str:
        """Inspect all tasks, priorities, review states, dependencies, and touched files."""
        lines = [f"Mission: {board.goal}", f"Status: {board.status}", ""]
        if not board.tasks:
            lines.append("Tasks: (none yet)")
        else:
            lines.append("Tasks:")
            for t in board.tasks:
                deps = f" (depends_on: {', '.join(t.depends_on)})" if t.depends_on else ""
                rev = f" [review:{t.review_status}]" if t.review_status else ""
                rnd = f" [rev#{t.revision_round}]" if t.revision_round else ""
                lines.append(f"- [{t.id}] P{t.priority} ({t.status}{rev}{rnd}) @{t.assigned_to}: {t.title}{deps}")
                if t.result:
                    lines.append(f"    Result: {t.result[:240]}")
                if t.review_feedback:
                    lines.append(f"    Review Feedback: {t.review_feedback[:200]}")
        if board.files_touched:
            lines.append("\nFiles touched:")
            for f in board.files_touched:
                lines.append(f"- {f['path']} ({f['action']} by {f['by']})")
        return "\n".join(lines)

    async def team_read_workspace(category: str = "") -> str:
        """Read teammates' Shared Workspace notes, architectural decisions, specs, bugs, and touched files."""
        notes = board.get_workspace_notes(category=category or None, limit=25)
        lines = [f"Shared Workspace — Mission: {board.goal}"]
        if notes:
            lines.append("\nShared Notes & Findings:")
            for n in notes:
                art = f" | Artifacts: {', '.join(n.artifacts)}" if n.artifacts else ""
                sig = f" [SIGNAL:{n.signal.upper()}]" if n.signal != "info" else ""
                lines.append(f"- [{n.timestamp}] ({n.category}{sig}) @{n.author} — {n.title}{art}\n  {n.content}")
        else:
            lines.append("\nShared Notes: (none published yet)")

        if board.files_touched:
            lines.append("\nShared Files Touched:")
            for f in board.files_touched:
                lines.append(f"- {f['path']} ({f['action']} by @{f['by']})")

        return "\n".join(lines)

    async def team_publish_note(
        category: str,
        title: str,
        content: str,
        artifacts: Optional[List[str]] = None,
        signal: str = "info",
    ) -> str:
        """Publish a finding, architectural decision, spec, bug report, or replan signal to Shared Workspace."""
        if not title or not content:
            return "Error: title and content are required."
        valid_signals = {"info", "needs_help", "replan", "blocker"}
        sig = (signal or "info").strip().lower()
        if sig not in valid_signals:
            sig = "info"
        note = await board.publish_note(
            author=agent_id,
            category=category,
            title=title,
            content=content,
            artifacts=artifacts if isinstance(artifacts, list) else ([str(artifacts)] if artifacts else []),
            signal=sig,
        )
        extra = " Team Lead notified for adaptive replanning." if sig in ("replan", "blocker") else ""
        return f"Published Shared Workspace note [{note.category}] '{note.title}' ({note.id}).{extra}"

    async def team_update_task(task_id: str, status: str, result: str = "") -> str:
        """Update a task status on the shared board (in_progress | in_review | completed | failed | blocked | needs_revision)."""
        allowed = {"pending", "in_progress", "in_review", "needs_revision", "completed", "failed", "blocked"}
        norm_status = (status or "").strip().lower()
        if norm_status not in allowed:
            return f"Invalid status '{status}'. Must be one of: {', '.join(sorted(allowed))}."
        updated = await board.update_task(task_id=task_id.strip(), status=norm_status, result=result)
        if not updated:
            return f"Task '{task_id}' not found."
        return f"Updated {updated.id} -> {updated.status}"

    async def team_send_message(recipient: str, content: str, kind: str = "handoff", reply_to: str = "") -> str:
        """Send a message or debate note to 'all', 'lead', or a teammate role ID."""
        if not content or not content.strip():
            return "Error: message content cannot be empty."
        msg = await board.post_message(
            sender=agent_id,
            recipient=(recipient or "all").strip().lower(),
            content=content,
            kind=kind or "chat",
            reply_to=reply_to or "",
        )
        return f"Message sent to {msg.recipient} (id={msg.id}, thread={msg.thread_id}) at {msg.timestamp}."

    async def team_read_messages(limit: int = 20) -> str:
        """Read recent threaded messages addressed to you or broadcast to 'all'."""
        msgs = board.get_messages(for_agent=agent_id, limit=limit)
        if not msgs:
            return "No team messages yet."
        return "\n".join(
            f"[{m.timestamp}] (thread:{m.thread_id}) {m.sender} -> {m.recipient} ({m.kind}): {m.content}"
            for m in msgs
        )

    async def team_ask_teammate(recipient: str, question: str, context: str = "") -> str:
        """Ask another specialist or Team Lead directly and receive a live answer mid-turn."""
        target = (recipient or "").strip().lower().lstrip("@")
        if not target or target == agent_id:
            return "Error: specify a valid teammate role ID other than yourself."
        if not question or not question.strip():
            return "Error: question cannot be empty."

        q_msg = await board.post_message(
            sender=agent_id,
            recipient=target,
            content=question.strip(),
            kind="question",
        )
        if peer_consult_fn is None:
            return f"Question posted to @{target} mailbox (thread={q_msg.thread_id}); live consultation handler unavailable."

        answer = await peer_consult_fn(agent_id, target, question.strip(), context.strip())
        await board.post_message(
            sender=target,
            recipient=agent_id,
            content=answer,
            kind="answer",
            thread_id=q_msg.thread_id,
            reply_to=q_msg.id,
        )
        return f"Response from @{target} (thread={q_msg.thread_id}):\n{answer}"

    async def team_submit_review(
        task_id: str,
        verdict: str,
        feedback: str,
        target_role: str = "",
    ) -> str:
        """
        Submit a mandatory cross-review verdict ('approved' | 'changes_requested') for a task.
        Rejections automatically schedule a high-priority revision + re-review loop.
        """
        norm_verdict = (verdict or "").strip().lower()
        if norm_verdict not in ("approved", "changes_requested"):
            return "Error: verdict must be 'approved' or 'changes_requested'."
        target_task = board.get_task(task_id)
        if not target_task:
            return f"Error: task '{task_id}' not found on board."

        clean_fb = (feedback or "").strip() or ("Approved." if norm_verdict == "approved" else "Revision requested.")
        if norm_verdict == "approved":
            await board.update_task(
                target_task.id,
                status="completed",
                review_status="approved",
                reviewed_by=agent_id,
                review_feedback=clean_fb,
            )
            await board.publish_note(
                author=agent_id,
                category="review",
                title=f"Approved {target_task.id}: {target_task.title}",
                content=clean_fb,
                artifacts=list(target_task.files),
                signal="info",
            )
            await board.post_message(
                sender=agent_id,
                recipient=target_task.assigned_to,
                content=f"[APPROVED {target_task.id}] {clean_fb}",
                kind="feedback",
            )
            return f"Task {target_task.id} APPROVED by @{agent_id}."

        # changes_requested -> trigger adaptive revision + re-review cycle
        next_round = target_task.revision_round + 1
        fix_owner = (target_role or target_task.assigned_to or "coder").strip().lower().lstrip("@")
        await board.update_task(
            target_task.id,
            status="needs_revision",
            review_status="changes_requested",
            reviewed_by=agent_id,
            review_feedback=clean_fb,
            revision_round=next_round,
        )
        await board.publish_note(
            author=agent_id,
            category="bug",
            title=f"Review Failed {target_task.id} (round {next_round})",
            content=clean_fb,
            artifacts=list(target_task.files),
            signal="replan" if next_round > target_task.max_revisions else "info",
        )
        await board.post_message(
            sender=agent_id,
            recipient=fix_owner,
            content=f"[CHANGES REQUESTED on {target_task.id} · Round {next_round}] {clean_fb}",
            kind="feedback",
        )

        if next_round > target_task.max_revisions:
            await board.update_task(
                target_task.id,
                status="blocked",
                result=f"Max revision rounds ({target_task.max_revisions}) exceeded. Escalated to Team Lead.",
            )
            return (
                f"Task {target_task.id} exceeded max revisions ({target_task.max_revisions}) "
                "and was escalated to Team Lead for replanning."
            )

        fix_task = await board.create_task(
            title=f"Revise {target_task.id} (r{next_round}): {target_task.title[:42]}",
            description=(
                f"Address cross-review critique from @{agent_id} on {target_task.id}:\n"
                f"{clean_fb}\n\n"
                f"Original task: {target_task.description}"
            ),
            assigned_to=fix_owner,
            depends_on=[],
            created_by=agent_id,
            priority=1,
            requires_review=False,
            parent_task_id=target_task.id,
            revision_round=next_round,
        )
        review_again = await board.create_task(
            title=f"Re-review {target_task.id} (r{next_round})",
            description=(
                f"Verify revision task {fix_task.id} resolved all feedback on {target_task.id}, "
                f"then call `team_submit_review(task_id='{target_task.id}', verdict='approved'|'changes_requested', feedback=...)`."
            ),
            assigned_to=agent_id,
            depends_on=[fix_task.id],
            created_by=agent_id,
            priority=1,
            reviews_task_id=target_task.id,
        )
        return (
            f"Changes requested on {target_task.id} (round {next_round}). "
            f"Scheduled revision {fix_task.id} (@{fix_owner}) -> re-review {review_again.id} (@{agent_id})."
        )

    async def team_request_fix(target_role: str, issue: str, file_path: str = "", task_id: str = "") -> str:
        """Create a high-priority follow-up fix task when a bug or gap is discovered."""
        if task_id:
            return await team_submit_review(
                task_id=task_id,
                verdict="changes_requested",
                feedback=f"{issue.strip()}" + (f" (file: {file_path})" if file_path else ""),
                target_role=target_role,
            )
        target = (target_role or "coder").strip().lower().lstrip("@")
        desc = issue.strip()
        if file_path:
            desc = f"Target file: {file_path}\nIssue:\n{desc}"
        task = await board.create_task(
            title=f"Fix: {issue.strip()[:60]}",
            description=desc,
            assigned_to=target,
            depends_on=[],
            created_by=agent_id,
            priority=1,
        )
        await board.publish_note(
            author=agent_id,
            category="bug",
            title=f"Bug raised for @{target}",
            content=desc,
            artifacts=[file_path] if file_path else [],
            signal="info",
        )
        await board.post_message(
            sender=agent_id,
            recipient=target,
            content=f"Created {task.id} requesting fix: {desc}",
            kind="feedback",
        )
        return f"Created follow-up fix task {task.id} assigned to @{target}."

    tools = [
        Tool(
            name="team_read_board",
            description="Read all tasks, priorities, review states, dependencies, and touched files on the Shared Team Board.",
            parameters={"type": "object", "properties": {}},
            handler=team_read_board,
        ),
        Tool(
            name="team_read_workspace",
            description="Read teammates' Shared Workspace notes (findings, architecture, specs, bugs) and shared files.",
            parameters={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Optional filter: finding | architecture | decision | spec | review | bug | integration", "default": ""},
                },
            },
            handler=team_read_workspace,
        ),
        Tool(
            name="team_publish_note",
            description="Publish discoveries, architecture decisions, specs, or replan/blocker signals to the Shared Workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "finding | architecture | decision | spec | review | bug | integration"},
                    "title": {"type": "string", "description": "Short descriptive title"},
                    "content": {"type": "string", "description": "Detailed factual findings/decisions/specs"},
                    "artifacts": {"type": "array", "items": {"type": "string"}, "description": "Optional related file paths"},
                    "signal": {"type": "string", "enum": ["info", "needs_help", "replan", "blocker"], "default": "info"},
                },
                "required": ["category", "title", "content"],
            },
            handler=team_publish_note,
        ),
        Tool(
            name="team_update_task",
            description="Update a task status on the Shared Team Board with a concise factual summary.",
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID such as T1"},
                    "status": {"type": "string", "description": "One of: in_progress, in_review, completed, failed, blocked, needs_revision"},
                    "result": {"type": "string", "description": "Concise summary of actions taken and results"},
                },
                "required": ["task_id", "status"],
            },
            handler=team_update_task,
        ),
        Tool(
            name="team_send_message",
            description="Send a threaded message or handoff/debate note to 'all', 'lead', or a teammate role ID.",
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {"type": "string", "description": "Target: 'all', 'lead', or role id ('researcher', 'coder', 'reviewer', 'tester', etc.)"},
                    "content": {"type": "string", "description": "Message content"},
                    "kind": {"type": "string", "description": "handoff | feedback | debate | question | answer | status | chat", "default": "handoff"},
                    "reply_to": {"type": "string", "description": "Optional message ID being replied to", "default": ""},
                },
                "required": ["recipient", "content"],
            },
            handler=team_send_message,
        ),
        Tool(
            name="team_read_messages",
            description="Read recent threaded messages from the Team Lead and teammates.",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 20},
                },
            },
            handler=team_read_messages,
        ),
        Tool(
            name="team_ask_teammate",
            description="Ask another teammate specialist or Lead a direct question and receive a live answer mid-turn.",
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {"type": "string", "description": "Target role ID (e.g. 'researcher', 'backend', 'designer', 'lead')"},
                    "question": {"type": "string", "description": "Specific technical question or help request"},
                    "context": {"type": "string", "description": "Relevant context or file path", "default": ""},
                },
                "required": ["recipient", "question"],
            },
            handler=team_ask_teammate,
        ),
        Tool(
            name="team_submit_review",
            description="Submit cross-review verdict ('approved' | 'changes_requested') for a deliverable task, triggering revision if rejected.",
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Target deliverable task ID (e.g. T2)"},
                    "verdict": {"type": "string", "enum": ["approved", "changes_requested"], "description": "Review verdict"},
                    "feedback": {"type": "string", "description": "Concrete verification evidence or actionable critique"},
                    "target_role": {"type": "string", "description": "Optional override role ID for revision", "default": ""},
                },
                "required": ["task_id", "verdict", "feedback"],
            },
            handler=team_submit_review,
        ),
        Tool(
            name="team_request_fix",
            description="Request another teammate to fix a verified bug or gap (creates high-priority revision task).",
            parameters={
                "type": "object",
                "properties": {
                    "target_role": {"type": "string", "description": "Role ID responsible for fixing (e.g. 'coder', 'backend', 'frontend')"},
                    "issue": {"type": "string", "description": "Exact issue found and how to fix it"},
                    "file_path": {"type": "string", "description": "Relevant file path if applicable", "default": ""},
                    "task_id": {"type": "string", "description": "Optional related task ID to mark needs_revision", "default": ""},
                },
                "required": ["target_role", "issue"],
            },
            handler=team_request_fix,
        ),
    ]

    if allow_task_creation:
        async def team_create_task(
            title: str,
            description: str,
            assigned_to: str,
            depends_on: Any = None,
            priority: int = 2,
            requires_review: bool = False,
        ) -> str:
            """Create a new task on the Shared Team Board assigned to a specific teammate role."""
            task = await board.create_task(
                title=title,
                description=description,
                assigned_to=assigned_to,
                depends_on=depends_on,
                created_by=agent_id,
                priority=priority,
                requires_review=requires_review,
            )
            return f"Created task {task.id} (P{task.priority}) assigned to @{task.assigned_to}: {task.title}"

        async def team_reassign_task(
            task_id: str,
            new_assignee: str,
            reason: str = "",
        ) -> str:
            """Reassign an existing pending, failed, or blocked task to another teammate role and reopen it."""
            updated = await board.reassign_task(
                task_id=task_id.strip(),
                new_assignee=new_assignee.strip().lower().lstrip("@"),
                reason=reason,
            )
            if not updated:
                return f"Task '{task_id}' not found."
            await board.post_message(
                sender=agent_id,
                recipient=updated.assigned_to,
                content=f"Reassigned {updated.id} ({updated.title}) to you. {reason}".strip(),
                kind="directive",
            )
            return f"Reassigned {updated.id} to @{updated.assigned_to} (status={updated.status})."

        tools.extend([
            Tool(
                name="team_create_task",
                description=(
                    "Create a concrete task on the Shared Team Board assigned to a teammate role ID. "
                    "Use depends_on=['T1'] for prerequisites; priority=1 (high), 2 (normal), 3 (low); set requires_review=true for build deliverables."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Short task title"},
                        "description": {"type": "string", "description": "Clear actionable instructions & target files"},
                        "assigned_to": {"type": "string", "description": "Role ID from active team roster"},
                        "depends_on": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional prerequisite task IDs (e.g. ['T1'])",
                        },
                        "priority": {"type": "integer", "description": "1=high, 2=normal, 3=low", "default": 2},
                        "requires_review": {"type": "boolean", "description": "Require cross-review before final acceptance", "default": False},
                    },
                    "required": ["title", "description", "assigned_to"],
                },
                handler=team_create_task,
            ),
            Tool(
                name="team_reassign_task",
                description="Reassign a failed, blocked, or stalled task to a different specialist role and reopen it.",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "Task ID such as T2"},
                        "new_assignee": {"type": "string", "description": "Target specialist role ID"},
                        "reason": {"type": "string", "description": "Context / reason for reassignment", "default": ""},
                    },
                    "required": ["task_id", "new_assignee"],
                },
                handler=team_reassign_task,
            ),
        ])

    return tools


def build_team_agent_registry(
    board: TeamBoard,
    agent_id: str,
    root_dir: Path,
    toolsets: List[str],
    memory=None,
    skill_manager=None,
    parent_registry: Optional[ToolRegistry] = None,
    read_only_fs: bool = False,
    allow_task_creation: bool = False,
    peer_consult_fn: Optional[PeerConsultFn] = None,
) -> ToolRegistry:
    """Build a complete ToolRegistry for a Team Lead or Specialist Teammate."""
    registry = ToolRegistry()

    fs_tools = get_filesystem_tools(root_dir)
    if "filesystem" in toolsets:
        for t in fs_tools:
            if read_only_fs and t.name in ("write_file", "patch_file"):
                continue
            if t.name in ("write_file", "patch_file"):
                registry.register(_wrap_file_tracker(t, board, agent_id))
            else:
                registry.register(t)

    if "terminal" in toolsets:
        for t in get_terminal_tools(root_dir):
            registry.register(t)

    if "web" in toolsets:
        for t in get_web_tools():
            registry.register(t)

    if "memory" in toolsets and memory is not None:
        for t in get_memory_tools(memory):
            registry.register(t)

    if "skills" in toolsets and skill_manager is not None:
        for t in get_skill_tools(skill_manager):
            registry.register(t)

    # Forward active MCP tools from parent registry if available
    if parent_registry is not None:
        for t in parent_registry.get_all():
            if t.name.startswith("mcp_") and registry.get(t.name) is None:
                registry.register(t)

    # Inject shared team coordination tools
    for t in get_team_collaboration_tools(
        board=board,
        agent_id=agent_id,
        allow_task_creation=allow_task_creation,
        peer_consult_fn=peer_consult_fn,
    ):
        registry.register(t)

    return registry
