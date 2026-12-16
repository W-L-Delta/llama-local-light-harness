# -*- coding: utf-8 -*-
"""后台任务：跑启动/重启脚本，把输出按行喂给 /api/job。"""
from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time

from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW, PANEL_DIR, SCRIPTS
from core.panelproc import ROLE_ARG_MAP, control_cmd
from core.systemd import UNIT
from models import ROLE_KEY_RE

JOB_TIMEOUT = 300          # start-llama.ps1 自身最多等 240s 就绪


class JobRunner:
    def __init__(self):
        self._lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.running = False
        self.kind = None
        self.started = 0.0
        self.finished = 0.0
        self.output: list[str] = []
        self.ok = None
        self.code = None
        self.steps: list[list[str]] = []
        self._extra_flags = 0
        self._on_done = None

    def start(self, kind: str, args: list[str] | None = None,
              steps: list[list[str]] | None = None,
              extra_flags: int = 0, on_done=None) -> bool:
        """起一个后台任务。

        ``steps`` 给了就按顺序跑（常驻模式要「停 A 起 A 停 B 起 B」），
        否则按 ``kind`` 走原来的单命令逻辑。

        ``extra_flags`` 追加到 Popen 的 creationflags（常驻实例需要
        DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB，否则面板重启会把实例带走）。
        ``on_done`` 在任务结束后（任务线程里）调用一次，用于「启动后实测显存」这类收尾。
        """
        with self._lock:
            if self.running:
                return False
            self._reset()
            self.running = True
            self.kind = kind
            self.steps = [list(x) for x in (steps or [])]
            self._extra_flags = int(extra_flags or 0)
            self._on_done = on_done
            self.started = time.time()
        threading.Thread(target=self._run, args=(list(args or []),), daemon=True).start()
        return True

    def _append(self, line: str) -> None:
        with self._lock:
            self.output.append(line)
            if len(self.output) > 400:
                del self.output[:100]

    @staticmethod
    def _with_reset(cmd: list[str]) -> list[list[str]]:
        """systemd start/restart 前清掉 failed/start-limit；旧单元连续失败后否则起不来。"""
        if not cmd or cmd[0] not in ("systemctl", "sudo"):
            return [cmd]
        if "start" not in cmd and "restart" not in cmd:
            return [cmd]
        if cmd[0] == "systemctl" and "--user" in cmd:
            prefix = ["systemctl", "--user"]
        elif cmd[0] == "sudo" and len(cmd) >= 4 and cmd[1:3] == ["-n", "systemctl"]:
            prefix = ["sudo", "-n", "systemctl"]
        else:
            return [cmd]
        reset = " ".join(shlex.quote(x) for x in prefix + ["reset-failed", UNIT + ".service"])
        return [["sh", "-c", reset + " >/dev/null 2>&1 || true"], cmd]

    def _plan(self, args: list[str]) -> list[list[str]]:
        role = ""
        if args:
            # 切换时传进来的是「槽位名」（可能带 - 前缀），不再只认三个固定值
            cand = str(args[0]).strip().lstrip("-").lower()
            if cand in ROLE_ARG_MAP:
                cand = ROLE_ARG_MAP[cand]
            if cand == "base" or cand in ("qwen36", "deepseek") or ROLE_KEY_RE.match(cand):
                role = cand
        if self.kind == "apply":
            self._append(f"[panel] 切换模型 -> {role or '(未指定)'}")
            return self._with_reset(control_cmd("switch", role))
        if self.kind == "restart":
            return self._with_reset(control_cmd("restart"))
        if self.kind == "stop":
            return [control_cmd("stop")]
        return self._with_reset(control_cmd("start"))

    def _run(self, args: list[str]) -> None:
        code = -1
        try:
            steps = self.steps or self._plan(args)
            code = 0
            for index, command in enumerate(steps):
                if len(steps) > 1:
                    self._append(f"[panel] ({index + 1}/{len(steps)}) 执行: " + " ".join(command))
                else:
                    self._append("[panel] 执行: " + " ".join(command))
                code = self._exec(command)
                if code != 0:
                    if len(steps) > 1:
                        self._append(f"[panel] 第 {index + 1} 步失败（退出码 {code}），后面的步骤跳过")
                    break
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 任务异常：{type(exc).__name__}: {exc}")
            code = -1
        finally:
            with self._lock:
                self.running = False
                self.code = code
                self.ok = code == 0
                self.finished = time.time()
                callback = self._on_done
                self._on_done = None
            if callback is not None:
                try:
                    callback(code)
                except Exception as exc:  # noqa: BLE001  收尾回调不能把任务状态搞坏
                    self._append(f"[panel] 任务回调失败：{type(exc).__name__}: {exc}")

    def _exec(self, command: list[str]) -> int:
        # 输出重定向到文件而不是管道：llama-server 是 Start-Process 拉起的
        # 孙进程，会继承 stdout 句柄，用 PIPE 时父进程退出后 read() 永远等不到
        # EOF（实测任务卡死 3 分钟以上）。文件轮询没有这个继承问题。
        out_file = PANEL_DIR / ".job-output.log"
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass

        try:
            with open(out_file, "wb") as handle:
                env = None
                if os.name != "nt" and not os.environ.get("XDG_RUNTIME_DIR"):
                    runtime = f"/run/user/{os.getuid()}"
                    if os.path.isdir(runtime):
                        env = dict(os.environ, XDG_RUNTIME_DIR=runtime)
                proc = subprocess.Popen(
                    command, cwd=str(SCRIPTS),
                    stdout=handle, stderr=subprocess.STDOUT, env=env,
                    creationflags=CREATE_NO_WINDOW | self._extra_flags,
                )
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 启动失败: {exc}")
            return -1

        pos = 0
        buffer = ""
        deadline = time.time() + JOB_TIMEOUT
        code = None

        def drain() -> None:
            nonlocal pos, buffer
            try:
                with open(out_file, "rb") as handle:
                    handle.seek(pos)
                    chunk = handle.read()
                    pos = handle.tell()
            except OSError:
                return
            if not chunk:
                return
            buffer += decode_bytes(chunk)
            parts = buffer.split("\n")
            buffer = parts.pop()
            for line in parts:
                self._append(line.rstrip("\r"))

        while True:
            time.sleep(0.4)
            drain()
            code = proc.poll()
            if code is not None:
                time.sleep(0.2)
                drain()
                if buffer.strip():
                    self._append(buffer.strip())
                    buffer = ""
                break
            if time.time() > deadline:
                proc.kill()
                # kill 之后必须 reap：不 wait 会留僵尸/句柄（Windows 上句柄泄漏，
                # POSIX 上是 zombie）。tools.py 的 shell 超时也是 kill + wait 的写法。
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                code = -1
                self._append("[panel] 超时，已终止启动进程")
                break

        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass
        return code

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "kind": self.kind,
                "started": self.started,
                "finished": self.finished,
                "ok": self.ok,
                "code": self.code,
                "elapsed": round((time.time() if self.running else self.finished) - self.started, 1)
                if self.started else 0,
                "output": self.output[-40:],
            }

JOB = JobRunner()

