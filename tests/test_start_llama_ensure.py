# -*- coding: utf-8 -*-
"""SYS-01：``--ensure`` 遇到「单元已安装、未被 mask、但没 active」时不许再手动拉一份。

旧版只把 ``is-active`` 的 active/activating/reloading/deactivating 当「有人管」；
``enabled + inactive``（安装脚本只 enable 不 start、或操作者 ``systemctl --user stop`` 过）
被当成「没人管」，``--ensure`` 直接手动 nohup 一个 llama-server——服务从此逃出
systemd 托管：面板「停止」空转、``restart`` 起第二个实例抢 8080、手动实例继续跑旧配置。

这里不再只做静态断言：用**真 bash**（Windows 上是 Git Bash，Linux CI 是原生 bash）
配假 ``systemctl`` / ``curl`` / ``llama-server`` 跑行为，断言：

* 单元文件在、UnitFileState=enabled、is-active=inactive/failed：
  只调 ``systemctl --user start tlh-server`` 并等 /health，绝不手动拉起 llama-server；
* ``systemctl --user start`` 失败 / 等 /health 超时：非零退出并报错，同样不手动拉第二份；
* 单元被 mask、没装单元、systemd 不认识单元：保持旧回退（脚本自己 do_start）。
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "start-llama.sh"

CONF = """[models]
active = base

[model]
model = {model}

[server]
host = 127.0.0.1
port = 18099
threads = 1
parallel = 1

[gpu]
backend = cpu
n_gpu_layers = 1
ctx_size = 4096
"""

# 假 systemctl：只实现 start-llama.sh 会用到的那几个查询/动作，全部记进日志。
# 环境变量由测试注入：FAKE_IS_ACTIVE / FAKE_UNIT_FILE_STATE / FAKE_START_RC /
# FAKE_START_HEALTH（start 成功时是否写健康标记）。
FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_SYSTEMCTL_LOG"
case "$*" in
  *" is-active "*) printf '%s\n' "${FAKE_IS_ACTIVE:-inactive}" ;;
  *" show "*)      printf '%s\n' "${FAKE_UNIT_FILE_STATE-enabled}" ;;  # 空串=systemd 不认识
  *" start "*|*" restart "*)
    if [ "${FAKE_START_RC:-0}" = "0" ] && [ "${FAKE_START_HEALTH:-1}" = "1" ]; then
      : > "$FAKE_HEALTH_FILE"
    fi
    exit "${FAKE_START_RC:-0}" ;;
  *) exit 0 ;;
esac
"""

# 假 curl：只认 /health，健康标记在就返回成功，否则模拟连不上（不碰真网络）。
FAKE_CURL = r"""#!/usr/bin/env bash
for a in "$@"; do
  case "$a" in
    *"/health")
      if [ -f "$FAKE_HEALTH_FILE" ]; then exit 0; fi
      exit 7 ;;
  esac
done
exit 7
"""

# 假 llama-server：真被手动 nohup 拉起时留下记录 + 写健康标记（让 do_start 的 wait_ready 能过）。
FAKE_SERVER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_SERVER_LOG"
if [ -n "$FAKE_HEALTH_FILE" ]; then : > "$FAKE_HEALTH_FILE"; fi
sleep 0.2
"""

LEASE_HELPER = r"""
import sys
action = sys.argv[1] if len(sys.argv) > 1 else ""
if action == "acquire":
    print("test-lease")
elif action == "release":
    print('{"ok": true}')
"""

# 测试入口：把假命令目录放到 PATH 最前面再跑被测算例。
# 必须这样做：Git Bash/MSYS 启动时会把 /ucrt64/bin、/usr/bin 插到 Windows PATH 前面，
# 直接把假目录拼进 PATH 会被真 curl / systemctl 盖住。
WRAPPER = r"""#!/usr/bin/env bash
fake_dir="$1"; shift
case "$(uname -s)" in
  MSYS*|CYGWIN*|MINGW*) fake_dir="$(cygpath -u "$fake_dir")" ;;
esac
export PATH="$fake_dir:$PATH"
exec bash "$@"
"""


def _find_bash():
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        cands += [g.parent / "bash.exe",
                  g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


def _write_exe(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n"：Windows 上默认会写成 CRLF，shebang 带 CR 在 Linux 上就不可执行了
    path.write_text(text, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)


@unittest.skipUnless(_find_bash() and SCRIPT.exists(),
                     "需要 bash，且当前分支带 Linux 启动器")
class EnsureDelegatesToSystemdTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = _find_bash()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ensure-sysd-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        self.fake_bin = self.tmp / "fakebin"
        _write_exe(self.fake_bin / "systemctl", FAKE_SYSTEMCTL)
        _write_exe(self.fake_bin / "curl", FAKE_CURL)
        self.wrapper = self.tmp / "run-with-fake-path.sh"
        _write_exe(self.wrapper, WRAPPER)

        # 假仓库根：find_server 从 $ROOT/bin/<backend>/llama-server 找二进制
        self.root = self.tmp / "root"
        (self.root / "models").mkdir(parents=True)
        (self.root / "models" / "fake.gguf").write_text("fake", encoding="ascii")
        _write_exe(self.root / "bin" / "cpu" / "llama-server", FAKE_SERVER)
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(
            CONF.format(model=(self.root / "models" / "fake.gguf").as_posix()),
            encoding="utf-8")

        # 个人级单元文件的落点（脚本用 $XDG_CONFIG_HOME/systemd/user）
        self.config_home = self.tmp / "config"
        self.unit_file = self.config_home / "systemd" / "user" / "tlh-server.service"
        self.unit_file.parent.mkdir(parents=True)
        self.unit_file.write_text("[Unit]\nDescription=fake tlh-server\n", encoding="utf-8")

        self.health = self.tmp / "health.ok"
        self.systemctl_log = self.tmp / "systemctl.log"
        self.server_log = self.tmp / "server.log"
        self.lease_helper = self.tmp / "lease_helper.py"
        self.lease_helper.write_text(LEASE_HELPER, encoding="utf-8")

    # ---------------------------------------------------------------- 工具
    def _run(self, *, unit_installed=True, unit_file_state="enabled",
             is_active="inactive", start_rc=0, start_health=True, wait_timeout=None):
        """跑一次 ``--ensure``，返回 CompletedProcess。"""
        if unit_installed:
            self.unit_file.write_text("[Unit]\nDescription=fake tlh-server\n",
                                      encoding="utf-8")
        elif self.unit_file.exists():
            self.unit_file.unlink()
        for f in (self.health, self.systemctl_log, self.server_log):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        env = dict(os.environ)
        # 直接调 Git 的 usr/bin/bash.exe 时不会自带 /usr/bin；先把它加进 PATH，
        # 否则包装脚本里的 uname / cygpath / bash 都找不到（Windows 专有坑）。
        bash_dir = str(Path(self.bash).parent)
        env["PATH"] = bash_dir + os.pathsep + env.get("PATH", "")
        env.update({
            "LLAMA_CPP_ROOT": str(self.root),
            "LLAMA_PANEL_CONF": str(self.conf),
            "XDG_CONFIG_HOME": str(self.config_home),
            "FAKE_SYSTEMCTL_LOG": str(self.systemctl_log),
            "FAKE_SERVER_LOG": str(self.server_log),
            "FAKE_HEALTH_FILE": str(self.health),
            "FAKE_IS_ACTIVE": is_active,
            "FAKE_UNIT_FILE_STATE": unit_file_state,
            "FAKE_START_RC": str(start_rc),
            "FAKE_START_HEALTH": "1" if start_health else "0",
            "TLH_MODEL_LEASE_HELPER": str(self.lease_helper),
        })
        if wait_timeout is not None:
            env["LLAMA_WAIT_READY_TIMEOUT"] = str(wait_timeout)
        return subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin),
             "scripts/start-llama.sh", "--ensure"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90,
        )

    def _systemctl_calls(self):
        if not self.systemctl_log.exists():
            return []
        return [ln.strip() for ln in
                self.systemctl_log.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def _manual_server_spawned(self):
        return self.server_log.exists() and bool(
            self.server_log.read_text(encoding="utf-8", errors="replace").strip())

    def _out(self, proc):
        return proc.stdout + proc.stderr

    # ---------------------------------------------------------------- 用例
    def test_enabled_but_inactive_is_started_via_systemd(self):
        """SYS-01 主用例：enabled + inactive/failed 必须 systemctl start，不许手动 nohup。"""
        for active_state in ("inactive", "failed"):
            with self.subTest(is_active=active_state):
                proc = self._run(is_active=active_state)
                self.assertEqual(proc.returncode, 0, self._out(proc))
                self.assertIn("--user start tlh-server", self._systemctl_calls(),
                              "单元已安装（enabled）时必须交给 systemctl --user start")
                self.assertFalse(self._manual_server_spawned(),
                                 "不能再手动 nohup 一份 llama-server：服务会逃出 systemd 托管")
                self.assertIn("systemctl --user start tlh-server", proc.stdout)

    def test_active_but_unhealthy_is_restarted_after_grace(self):
        """保活 timer 的健康检查：active 但 /health 持续不通，宽限期满后 restart 单元。"""
        stamp = self.root / "logs" / ".unit-activating"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("1", encoding="utf-8")
        proc = self._run(is_active="active", start_health=True)
        self.assertEqual(proc.returncode, 0, self._out(proc))
        self.assertIn("--user restart tlh-server", self._systemctl_calls())
        self.assertFalse(self._manual_server_spawned())

    def test_start_failure_errors_without_manual_spawn(self):
        """systemctl --user start 失败：报错退出，不偷偷手动拉第二份。"""
        proc = self._run(start_rc=1, start_health=False)
        self.assertNotEqual(proc.returncode, 0, self._out(proc))
        self.assertIn("--user start tlh-server", self._systemctl_calls())
        self.assertFalse(self._manual_server_spawned())
        self.assertIn("systemctl --user start tlh-server 失败", self._out(proc))

    def test_health_timeout_errors_without_manual_spawn(self):
        """start 成功但 /health 一直不通：等满上限后报错退出，同样不手动拉。"""
        proc = self._run(start_health=False, wait_timeout=1)
        self.assertNotEqual(proc.returncode, 0, self._out(proc))
        self.assertIn("--user start tlh-server", self._systemctl_calls())
        self.assertFalse(self._manual_server_spawned())
        self.assertIn("journalctl --user -u tlh-server", self._out(proc))

    def test_masked_unit_keeps_manual_fallback(self):
        """被 mask 的单元 systemd 会拒绝 start：保持旧回退（脚本自己拉起）。"""
        proc = self._run(unit_file_state="masked")
        self.assertEqual(proc.returncode, 0, self._out(proc))
        self.assertNotIn("--user start tlh-server", self._systemctl_calls())
        self.assertTrue(self._manual_server_spawned(),
                        "masked 时必须保留原有回退，不能把切换/重启彻底堵死")

    def test_missing_unit_keeps_manual_fallback(self):
        """没装单元（仓库直接运行 / --no-service）：保持旧回退。"""
        proc = self._run(unit_installed=False)
        self.assertEqual(proc.returncode, 0, self._out(proc))
        self.assertNotIn("--user start tlh-server", self._systemctl_calls())
        self.assertTrue(self._manual_server_spawned())

    def test_unknown_unit_state_falls_back_to_manual(self):
        """systemd 不认识该单元 / 连不上 user bus（UnitFileState 为空）：回退手动路径。"""
        proc = self._run(unit_file_state="")
        self.assertEqual(proc.returncode, 0, self._out(proc))
        self.assertNotIn("--user start tlh-server", self._systemctl_calls())
        self.assertTrue(self._manual_server_spawned())


if __name__ == "__main__":
    unittest.main()
