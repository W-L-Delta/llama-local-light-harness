# -*- coding: utf-8 -*-
"""组件安装/更新的后台任务：可查询进度、取消与 JSON 侧车。

进程内任务表由面板线程托管；同一组件同一时刻只允许一个运行中的任务。
每个任务在 ``<组件根>/.tasks/<component>-<kind>.json`` 原子写侧车（开始、阶段切换、
结束时），面板重启后旧侧车里的 running 以 ``interrupted`` 报告，不假装仍在下载。
取消只设置 threading.Event；临时文件清理与资源租约释放仍由内核 finally 完成。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

from .atomicfile import write_json

TERMINAL = ("succeeded", "failed", "cancelled")
FINISHED_TTL = 1800.0
RATE_MIN_SPAN = 0.05
STAGE_TEXT = {
    "starting": "正在处理…", "download": "下载", "verify": "校验",
    "extract": "解压", "install": "安装", "done": "完成",
    "cancelled": "已取消", "interrupted": "已中断",
}
_PUBLIC_KEYS = (
    "taskId", "component", "kind", "version", "variant", "status", "stage",
    "downloaded", "total", "rate", "error", "code", "cancelRequested",
    "startedAt", "finishedAt", "result", "source", "signature",
)


def sidecar_path(root, component: str, kind: str) -> Path | None:
    if root is None or not str(root):
        return None
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_"
                   for ch in f"{component}-{kind}")
    return Path(root) / ".tasks" / f"{safe}.json"


def _public(task: dict) -> dict:
    now = time.time()
    end = task.get("finishedAt") or now
    total = int(task.get("total") or 0)
    downloaded = int(task.get("downloaded") or 0)
    rate = int(task.get("rate") or 0)
    elapsed = max(0.0, end - float(task.get("startedAt") or end or now))
    out = {key: task.get(key) for key in _PUBLIC_KEYS if key in task}
    percent = min(100, round(downloaded * 100.0 / total)) if total > 0 else 0
    mb, total_mb, mbps = (round(downloaded / 1048576.0, 1),
                          round(total / 1048576.0, 1), round(rate / 1048576.0, 1))
    out.update({
        "elapsed": round(elapsed, 2), "percent": percent, "mb": mb,
        "totalMb": total_mb, "mbps": mbps,
        "active": task.get("status") not in TERMINAL,
        "progress": f"{percent}% {mb}/{total_mb}MB {mbps}MB/s {round(elapsed, 1)}s",
        "stageText": STAGE_TEXT.get(str(task.get("stage") or ""), str(task.get("stage") or "")),
    })
    return out


class ComponentTasks:
    def __init__(self):
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        self._events: dict[str, threading.Event] = {}

    def reset(self) -> None:
        with self._lock:
            self._tasks.clear()
            self._events.clear()

    def _prune(self, now: float) -> None:
        for key in [k for k, t in self._tasks.items()
                    if t["status"] in TERMINAL
                    and now - float(t.get("finishedAt") or now) > FINISHED_TTL]:
            self._tasks.pop(key, None)
            self._events.pop(key, None)

    def _persist(self, task: dict | None) -> None:
        if not task:
            return
        path = task.get("_sidecar")
        if path is None:
            return
        record = {k: v for k, v in task.items() if not k.startswith("_")}
        record["updatedAt"] = time.time()
        try:
            write_json(path, record)
        except Exception:  # noqa: BLE001 - 侧车失败不影响下载
            pass

    def start(self, *, component_id: str, kind: str, runner, version: str = "",
              variant: str = "", root=None) -> dict:
        with self._lock:
            now = time.time()
            self._prune(now)
            for task in self._tasks.values():
                if task["status"] not in TERMINAL and task["component"] == component_id:
                    return {"ok": False, "code": "component_busy",
                            "error": f"组件 {component_id} 已有正在进行的任务",
                            "task": _public(task)}
            task_id = "ct_" + secrets.token_hex(5)
            task = {
                "taskId": task_id, "component": component_id, "kind": kind,
                "version": version or "", "variant": variant or "",
                "status": "queued", "stage": "starting", "downloaded": 0, "total": 0,
                "rate": 0, "error": "", "code": "", "cancelRequested": False,
                "startedAt": now, "finishedAt": None, "result": None, "source": "",
                "_sidecar": sidecar_path(root, component_id, kind),
                "_lastAt": now, "_lastBytes": 0, "_lastStage": "starting",
            }
            self._tasks[task_id] = task
            self._events[task_id] = threading.Event()
        self._persist(task)
        thread = threading.Thread(target=self._run, args=(task_id, runner), daemon=True,
                                  name="tlh-component-" + task_id)
        thread.start()
        return {"ok": True, "task": _public(task)}

    def _update(self, task_id: str, event: dict) -> None:
        persist = False
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task["status"] in TERMINAL:
                return
            now = time.time()
            stage = str(event.get("stage") or task["stage"])
            if stage != task["stage"] or stage != task.get("_lastStage"):
                task["stage"] = stage
                task["_lastStage"] = stage
                persist = True
            if "downloaded" in event:
                downloaded = max(0, int(event.get("downloaded") or 0))
                span = now - float(task.get("_lastAt") or now)
                previous_bytes = int(task.get("_lastBytes") or 0)
                if downloaded < previous_bytes:
                    task["_lastAt"] = now
                    task["_lastBytes"] = downloaded
                    task["rate"] = 0
                elif downloaded > previous_bytes and span >= RATE_MIN_SPAN:
                    rate = int((downloaded - previous_bytes) / span)
                    old = int(task.get("rate") or 0)
                    task["rate"] = rate if old <= 0 else int((rate * 2 + old) / 3)
                    task["_lastAt"] = now
                    task["_lastBytes"] = downloaded
                task["downloaded"] = downloaded
            total = int(event.get("total") or 0)
            if total > 0:
                task["total"] = total
            if event.get("url"):
                task["source"] = str(event["url"])
            if event.get("signature"):
                task["signature"] = str(event["signature"])
        if persist:
            self._persist(task)

    def _run(self, task_id: str, runner) -> None:
        event = self._events[task_id]
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "running"
        status, error, code, result = "succeeded", "", "", None

        def progress(update) -> None:
            if isinstance(update, dict):
                self._update(task_id, update)

        try:
            result = runner(event, progress)
            if hasattr(result, "as_dict"):
                result = result.as_dict()
            if not isinstance(result, dict):
                result = {"result": str(result) if result is not None else ""}
        except Exception as exc:  # noqa: BLE001 - 线程必须收尾并给出明确状态
            code = str(getattr(exc, "code", "") or "component_task_failed")
            error = str(exc)[:500]
            status = "cancelled" if (code == "install_cancelled" or event.is_set()) else "failed"
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = status
                task["error"] = error
                task["code"] = code
                task["result"] = result
                task["finishedAt"] = time.time()
                if status == "succeeded" and isinstance(result, dict):
                    task["version"] = task["version"] or str(result.get("version") or "")
                    task["variant"] = task["variant"] or str(result.get("variant") or "")
                    if task["total"] and not task["downloaded"]:
                        task["downloaded"] = task["total"]
                if status == "cancelled":
                    task["stage"] = "cancelled"
                    task["cancelRequested"] = False
                elif status == "succeeded":
                    task["stage"] = "done"
                    task["cancelRequested"] = False
                self._persist(task)

    def get(self, *, task_id=None, component_id=None, kind=None) -> dict | None:
        with self._lock:
            self._prune(time.time())
            if task_id:
                task = self._tasks.get(str(task_id))
                return _public(task) if task is not None else None
            if component_id:
                matches = [t for t in self._tasks.values() if t["component"] == component_id]
                if kind:
                    matches = [t for t in matches if t["kind"] == kind]
                if not matches:
                    return None
                matches.sort(key=lambda t: (
                    0 if t["status"] not in TERMINAL else 1,
                    -float(t.get("startedAt") or 0)))
                return _public(matches[0])
            return None

    def active(self) -> list[dict]:
        with self._lock:
            self._prune(time.time())
            return [_public(t) for t in self._tasks.values()
                    if t["status"] not in TERMINAL]

    def cancel(self, *, task_id=None, component_id=None, kind=None) -> dict | None:
        with self._lock:
            task = None
            if task_id:
                task = self._tasks.get(str(task_id))
            elif component_id:
                matches = [t for t in self._tasks.values()
                           if t["component"] == component_id
                           and (not kind or t["kind"] == kind)
                           and t["status"] not in TERMINAL]
                if matches:
                    matches.sort(key=lambda t: -float(t.get("startedAt") or 0))
                    task = matches[0]
            if task is None:
                return None
            if task["status"] not in TERMINAL:
                task["cancelRequested"] = True
                self._events.get(task["taskId"], threading.Event()).set()
            snapshot = _public(task)
        self._persist(task)
        return snapshot


def read_sidecar(root, component: str, kind: str) -> dict | None:
    """读取最近一次任务侧车；未结束的记录诚实标成 interrupted。"""
    path = sidecar_path(root, component, kind)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("taskId"):
        return None
    if data.get("status") not in TERMINAL:
        data["status"] = "interrupted"
        data["stage"] = "interrupted"
        data["cancelRequested"] = False
        data["finishedAt"] = data.get("updatedAt") or time.time()
        data["error"] = "任务已中断（面板重启或进程退出）；重试安装可从 .part 续传"
        data["code"] = data.get("code") or "task_interrupted"
    return _public(data)


TASKS = ComponentTasks()


__all__ = ["ComponentTasks", "STAGE_TEXT", "TASKS", "read_sidecar", "sidecar_path"]
