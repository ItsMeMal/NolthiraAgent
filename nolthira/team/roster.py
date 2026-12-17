"""
nolthira/team/roster.py
Permanent AI-Team employees: each role has a stable name and a persistent work history
that survives missions and CLI restarts (~/.nolthira/team/roster.json).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import config

DEFAULT_NAMES: Dict[str, str] = {
    "lead": "Arka", "researcher": "Rina", "planner": "Dimas", "designer": "Sekar",
    "backend": "Bagas", "frontend": "Laras", "coder": "Raka", "reviewer": "Nadia",
    "tester": "Tegar", "writer": "Maya", "analyst": "Indra", "devops": "Fajar",
    "security": "Wulan",
}
_HISTORY_LIMIT = 8
_STATES = ("standby", "working")


@dataclass
class Employee:
    role_id: str
    name: str
    tasks_done: int = 0
    last_task: str = ""
    last_active: str = ""
    history: List[Dict[str, str]] = field(default_factory=list)
    state: str = "standby"       # runtime only, never persisted
    current_task: str = ""       # runtime only

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role_id": self.role_id, "name": self.name, "tasks_done": self.tasks_done,
            "last_task": self.last_task, "last_active": self.last_active,
            "state": self.state, "current_task": self.current_task,
        }

    def _stored(self) -> Dict[str, Any]:
        return {
            "name": self.name, "tasks_done": self.tasks_done, "last_task": self.last_task,
            "last_active": self.last_active, "history": self.history[-_HISTORY_LIMIT:],
        }


class Roster:
    """Permanent staff list. One employee per role id."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else Path(config.NOLTHIRA_HOME) / "team" / "roster.json"
        self._lock = threading.Lock()
        self._staff: Dict[str, Employee] = {}
        self._load()

    # -- persistence ---------------------------------------------------
    def _load(self) -> None:
        raw: Dict[str, Any] = {}
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("employees"), dict):
                    raw = data["employees"]
        except Exception:
            raw = {}
        for rid, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            hist = [h for h in rec.get("history", []) if isinstance(h, dict)][-_HISTORY_LIMIT:]
            self._staff[rid] = Employee(
                role_id=rid,
                name=str(rec.get("name") or DEFAULT_NAMES.get(rid, rid.title())),
                tasks_done=int(rec.get("tasks_done") or 0),
                last_task=str(rec.get("last_task") or ""),
                last_active=str(rec.get("last_active") or ""),
                history=[{k: str(v) for k, v in h.items()} for h in hist],
            )

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "employees": {r: e._stored() for r, e in self._staff.items()}}
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass  # roster persistence is best-effort, never blocks a mission

    # -- access ----------------------------------------------------------
    def get(self, role_id: str) -> Employee:
        with self._lock:
            emp = self._staff.get(role_id)
            if emp is None:
                emp = Employee(role_id=role_id, name=DEFAULT_NAMES.get(role_id, role_id.title()))
                self._staff[role_id] = emp
            return emp

    def all(self, role_ids: Optional[List[str]] = None) -> List[Employee]:
        ids = role_ids if role_ids is not None else list(DEFAULT_NAMES)
        return [self.get(r) for r in ids]

    def rename(self, role_id: str, name: str) -> Employee:
        name = " ".join(str(name).split())[:24]
        if not name:
            raise ValueError("Name must not be empty.")
        emp = self.get(role_id)
        with self._lock:
            emp.name = name
            self._save()
        return emp

    def snapshot(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self.all()]

    # -- work tracking -----------------------------------------------------
    def start_work(self, role_id: str, task: str) -> Employee:
        emp = self.get(role_id)
        emp.state, emp.current_task = "working", task[:120]
        return emp

    def finish_work(self, role_id: str, task: str, result: str, ok: bool = True) -> Employee:
        emp = self.get(role_id)
        with self._lock:
            emp.state, emp.current_task = "standby", ""
            emp.last_task = task[:120]
            emp.last_active = time.strftime("%Y-%m-%d %H:%M")
            if ok:
                emp.tasks_done += 1
            emp.history.append({
                "task": task[:160], "result": " ".join(result.split())[:320],
                "ts": emp.last_active, "ok": "yes" if ok else "no",
            })
            emp.history = emp.history[-_HISTORY_LIMIT:]
            self._save()
        return emp

    def reset_runtime(self) -> None:
        for emp in self._staff.values():
            emp.state, emp.current_task = "standby", ""

    def briefing(self, role_id: str, role_name: str) -> str:
        """Identity + own work history, injected as context so the employee remembers past work."""
        emp = self.get(role_id)
        lines = [
            f"You are {emp.name}, the permanent {role_name} on this team. Teammates know you as {emp.name} (@{role_id}).",
            f"You have completed {emp.tasks_done} task(s) so far.",
        ]
        if emp.history:
            lines.append("Your recent work (most recent last) — build on it, do not redo it:")
            for h in emp.history[-5:]:
                flag = "" if h.get("ok") == "yes" else " [failed]"
                lines.append(f"- {h.get('ts','')} {h.get('task','')}{flag}: {h.get('result','')[:200]}")
        return "\n".join(lines)


_roster: Optional[Roster] = None


def get_roster() -> Roster:
    global _roster
    if _roster is None:
        _roster = Roster()
    return _roster
