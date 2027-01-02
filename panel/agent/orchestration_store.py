# -*- coding: utf-8 -*-
"""编排运行状态存储：默认落在面板数据目录，支持注入根目录与中断恢复。"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Iterable

from agent.orchestration_state import ConversationRun

TERMINAL_RUN = frozenset({"done", "failed", "cancelled", "interrupted"})


def default_root(root: str | os.PathLike[str] | None = None) -> Path:
    if root:
        return Path(root)
    override = str(os.environ.get("LLAMA_ORCHESTRATION_DIR") or "").strip()
    if override:
        return Path(override)
    from core.panelpaths import DATA_DIR

    return Path(DATA_DIR) / "orchestration"


def _slug(value: str, limit: int = 40) -> str:
    raw = str(value or "")
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("._")[:limit] or "item"
    digest = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:8]
    return clean + "-" + digest


class OrchestrationStore:
    """按会话/回合分文件的原子状态存储；读取不会自动执行任何工具。"""

    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        self.root = default_root(root)

    def conv_dir(self, conv: str) -> Path:
        return self.root / _slug(conv)

    def path_for(self, conv: str, turn_id: str) -> Path:
        return self.conv_dir(conv) / (_slug(turn_id) + ".json")

    def save(self, run: ConversationRun) -> Path:
        path = self.path_for(run.conv, run.turn_id)
        run.touch()
        run.save(path)
        return path

    def load(self, conv: str, turn_id: str) -> ConversationRun | None:
        path = self.path_for(conv, turn_id)
        if not path.is_file():
            return None
        return ConversationRun.load(path)

    def latest(self, conv: str, *, exclude_turn: str = "") -> ConversationRun | None:
        folder = self.conv_dir(conv)
        if not folder.is_dir():
            return None
        candidates = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime,
                            reverse=True)
        for path in candidates:
            try:
                run = ConversationRun.load(path)
            except (OSError, ValueError):
                continue
            if run.conv == conv and run.turn_id != exclude_turn:
                return run
        return None

    def list_runs(self, limit: int = 20) -> list[ConversationRun]:
        if not self.root.is_dir():
            return []
        paths: list[Path] = []
        for folder in self.root.iterdir():
            if folder.is_dir():
                paths.extend(folder.glob("*.json"))
        paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        out: list[ConversationRun] = []
        for path in paths[:max(1, int(limit or 20))]:
            try:
                out.append(ConversationRun.load(path))
            except (OSError, ValueError):
                continue
        return out

    def recover_pending(self, *, active_turn_ids: Iterable[str] = (),
                        limit: int = 200) -> list[dict[str, Any]]:
        """把不在活跃集合中的非终态运行恢复为 interrupted 并落盘。"""
        active = {str(x) for x in active_turn_ids if str(x or "").strip()}
        recovered: list[dict[str, Any]] = []
        for run in self.list_runs(limit=limit):
            if run.status in TERMINAL_RUN or run.turn_id in active:
                continue
            changes = run.recover_interrupted(ticket_states=approval_states(run))
            self.save(run)
            recovered.append({"conv": run.conv, "turn_id": run.turn_id,
                              "changed": changes["changed"]})
        return recovered

    def recover_previous(self, conv: str, current_turn_id: str) -> dict[str, Any] | None:
        """新回合开始前恢复同一会话的旧非终态运行（不重放工具）。"""
        run = self.latest(conv, exclude_turn=current_turn_id)
        if run is None or run.status in TERMINAL_RUN:
            return None
        changes = run.recover_interrupted(ticket_states=approval_states(run))
        self.save(run)
        return {"conv": run.conv, "turn_id": run.turn_id, "changed": changes["changed"]}

    def state_summary(self, *, active_turn_ids: Iterable[str] = (),
                      limit: int = 8) -> dict[str, Any]:
        active = {str(x) for x in active_turn_ids if str(x or "").strip()}
        self.recover_pending(active_turn_ids=active)
        runs = []
        for run in self.list_runs(limit=max(1, int(limit or 8))):
            states = approval_states(run)
            if states and run.sync_approvals(states):
                self.save(run)
            item = run.to_dict()
            workers = item.get("workers") or {}
            item["workers"] = list(workers.values()) if isinstance(workers, dict) else []
            runs.append(item)
        return {"root": str(self.root), "schemaVersion": 1, "runs": runs}


def from_limits(limits: Any) -> OrchestrationStore:
    """从 run_turn 的 limits 读取注入的 store/root；都缺省时用默认数据目录。"""
    if isinstance(limits, dict) and isinstance(limits.get("orchestration_store"),
                                               OrchestrationStore):
        return limits["orchestration_store"]
    root = limits.get("orchestration_root") if isinstance(limits, dict) else None
    return OrchestrationStore(root)


def approval_states(run: ConversationRun) -> dict[str, str] | None:
    """把运行里 pending 审批的票据状态映射成 {ticket: state}；读取失败返回 None。"""
    pending = {str(item.get("ticket") or "") for item in run.approvals
               if isinstance(item, dict) and item.get("decision") == "pending"
               and item.get("ticket")}
    if not pending:
        return {}
    try:
        from core import approval

        return {ticket: approval.ticket_state(ticket) for ticket in pending}
    except Exception:  # noqa: BLE001 - 审批存储不可用时保留未过期票据的 pending
        return None


def state_summary(active_turn_ids: Iterable[str] = (), limit: int = 8) -> dict[str, Any]:
    return OrchestrationStore().state_summary(active_turn_ids=active_turn_ids,
                                              limit=limit)
