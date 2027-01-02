# -*- coding: utf-8 -*-
"""P2-29：wait_ready 必须每轮检查子进程是否还活着。

旧版只轮询 /health，llama-server 因模型路径错 / 参数不认识 / 缺 .so 秒退时，
脚本照样空等满 LLAMA_WAIT_READY_TIMEOUT（默认 240s）才报错，完全不知道
进程早退了。这里用真 bash + 假 llama-server/curl/systemctl 跑行为：

* 子进程秒退 → 立即非零退出、打印「已退出」+ 日志尾部，并且耗时远小于超时；
* 子进程还活着但 /health 一直不通 → 等满 LLAMA_WAIT_READY_TIMEOUT（用 1 秒
  验证变量被尊重，不写死 240），提示里用实际配置的秒数。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bashutil import find_bash  # noqa: E402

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

# 假 systemctl：ensure 先查 is-active，必须返回 inactive 才能走到脚本自己 do_start。
FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_SYSTEMCTL_LOG:-/dev/null}"
case "$*" in
  *" is-active "*) printf 'inactive\n' ;;
  *) : ;;
esac
exit 0
"""

# 假 curl：/health 永远连不上（模拟模型还没加载完 / 加载失败）
FAKE_CURL = r"""#!/usr/bin/env bash
exit 7
"""

# 测试入口：把假命令目录放到 PATH 最前面再跑被测算例。
WRAPPER = r"""#!/usr/bin/env bash
fake_dir="$1"; shift
case "$(uname -s)" in
  MSYS*|CYGWIN*|MINGW*) fake_dir="$(cygpath -u "$fake_dir")" ;;
esac
export PATH="$fake_dir:$PATH"
exec bash "$@"
"""

# 秒退的服务：往 stderr 写一行特征串再退出，让脚本的 tail 能抓到
SERVER_EXITS = r"""#!/usr/bin/env bash
printf 'boom: failed to load model (this server exits immediately)\n' >&2
exit 1
"""

# 活着的服务：不写健康标记，让 /health 一直失败
SERVER_ALIVE = r"""#!/usr/bin/env bash
sleep 30
"""

LEASE_HELPER = r"""
import sys
action = sys.argv[1] if len(sys.argv) > 1 else ""
if action == "acquire":
    print("test-lease")
elif action == "release":
    print('{"ok": true}')
"""


def _write_exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)


@unittest.skipUnless(find_bash() and SCRIPT.exists(), "需要 bash，且当前分支带 Linux 启动器")
class WaitReadyFastFailTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = find_bash()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wait-ready-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fake_bin = self.tmp / "fakebin"
        _write_exe(self.fake_bin / "systemctl", FAKE_SYSTEMCTL)
        _write_exe(self.fake_bin / "curl", FAKE_CURL)
        self.wrapper = self.tmp / "run-with-fake-path.sh"
        _write_exe(self.wrapper, WRAPPER)

        self.root = self.tmp / "root"
        (self.root / "models").mkdir(parents=True)
        (self.root / "models" / "fake.gguf").write_text("fake", encoding="ascii")
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(
            CONF.format(model=(self.root / "models" / "fake.gguf").as_posix()),
            encoding="utf-8")
        # 主路径上不装单元文件 → user_unit_installed=false → 回退脚本 do_start
        self.config_home = self.tmp / "config"
        self.config_home.mkdir()
        self.pid_file = self.root / "logs" / "llama-server.pid"
        self.lease_helper = self.tmp / "lease_helper.py"
        self.lease_helper.write_text(LEASE_HELPER, encoding="utf-8")

    def _run(self, server_text: str, wait_timeout: int):
        _write_exe(self.root / "bin" / "cpu" / "llama-server", server_text)
        env = dict(os.environ)
        env["PATH"] = str(Path(self.bash).parent) + os.pathsep + env.get("PATH", "")
        env.update({
            "LLAMA_CPP_ROOT": str(self.root),
            "LLAMA_PANEL_CONF": str(self.conf),
            "XDG_CONFIG_HOME": str(self.config_home),
            "LLAMA_WAIT_READY_TIMEOUT": str(wait_timeout),
            "FAKE_SYSTEMCTL_LOG": str(self.tmp / "systemctl.log"),
            "TLH_MODEL_LEASE_HELPER": str(self.lease_helper),
        })
        started = time.monotonic()
        proc = subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin),
             "scripts/start-llama.sh", "--ensure"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90,
        )
        return proc, time.monotonic() - started

    def _kill_leftover(self):
        """超时用例里假服务还活着：按 PID 文件清掉，别留 sleep 进程。"""
        if not self.pid_file.exists():
            return
        pid = self.pid_file.read_text(encoding="utf-8").strip()
        if not pid:
            return
        subprocess.run([self.bash, "-c", 'kill -9 "$1" 2>/dev/null || true', "--", pid],
                       capture_output=True, timeout=30)
        try:
            self.pid_file.unlink()
        except OSError:
            pass

    def _out(self, proc) -> str:
        return proc.stdout + proc.stderr

    def test_child_exit_fails_fast_and_tails_log(self):
        proc, elapsed = self._run(SERVER_EXITS, wait_timeout=120)
        out = self._out(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertLess(elapsed, 60,
                        f"子进程秒退后不该继续等满超时（实际耗时 {elapsed:.0f}s）")
        self.assertIn("已退出", out, "必须提示 llama-server 已退出，而不是「等了很久」")
        self.assertIn("不再等满 120s", out)
        self.assertIn("boom: failed to load model", out, "必须 tail 日志，给出真正的失败原因")
        self.assertFalse(self.pid_file.exists(), "进程退出后 PID 文件必须清掉，否则 --status 显示运行中")

    def test_timeout_message_uses_configured_value(self):
        try:
            proc, elapsed = self._run(SERVER_ALIVE, wait_timeout=1)
            out = self._out(proc)
            self.assertNotEqual(proc.returncode, 0, out)
            self.assertLess(elapsed, 25, f"LLAMA_WAIT_READY_TIMEOUT=1 却等了 {elapsed:.0f}s")
            self.assertIn("等了 1 秒仍没就绪", out,
                          "超时提示必须用 LLAMA_WAIT_READY_TIMEOUT，不能写死 240")
        finally:
            self._kill_leftover()


if __name__ == "__main__":
    unittest.main()
