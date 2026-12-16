# -*- coding: utf-8 -*-
"""`--instance-*` 的取参行为（L-11）：顺序无关、值不会被当成未知参数。

旧实现用 `${2:-}` 取值：只有「每个实例开关恰好落在当前 $1」时才碰巧对，
前面多一个开关（`--force` / `--conf`）就错位；而且 role/port 的值本身也会
各打一条「忽略未知参数」。这里用真 bash 跑 `--print-args` 对比 argv。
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
port = 18080
threads = 8
parallel = 1

[gpu]
n_gpu_layers = 10
ctx_size = 4096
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


@unittest.skipUnless(_find_bash() and SCRIPT.exists(), "需要 bash，且当前分支带 Linux 启动器")
class InstanceArgsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="instance-args-"))
        model = cls.tmp / "m.gguf"
        model.write_text("not-a-real-model", encoding="ascii")
        cls.conf = cls.tmp / "c.ini"
        cls.conf.write_text(CONF.format(model=str(model).replace("\\", "/")), encoding="utf-8")
        cls.bash = _find_bash()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, args):
        env = dict(os.environ)
        env["PATH"] = str(Path(self.bash).parent) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run([self.bash, "scripts/start-llama.sh", *args],
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, f"命令失败：{proc.stderr[-800:]}")
        self.assertNotIn("忽略未知参数", proc.stderr,
                         "实例开关的值被当成未知参数了——${2:-} 那种取法会这样")
        return proc.stdout.split()

    def test_port_and_role_parsed(self):
        tokens = self._run(["--conf", str(self.conf), "--instance-port", "18081",
                            "--instance-role", "base", "--print-args"])
        i = tokens.index("--port")
        self.assertEqual(tokens[i + 1], "18081")
        j = tokens.index("--alias")
        self.assertEqual(tokens[j + 1], "llama")

    def test_order_does_not_matter(self):
        a = self._run(["--conf", str(self.conf), "--instance-port", "18081",
                       "--instance-role", "base", "--print-args"])
        b = self._run(["--conf", str(self.conf), "--instance-role", "base",
                       "--instance-port", "18081", "--print-args"])
        self.assertEqual(a, b)

    def test_leading_flag_does_not_shift_values(self):
        # 旧实现在这里会把 --conf 当成 port、把 --print-args 当成别的东西
        tokens = self._run(["--force", "--conf", str(self.conf), "--instance-port", "18081",
                            "--instance-role", "base", "--print-args"])
        i = tokens.index("--port")
        self.assertEqual(tokens[i + 1], "18081")


if __name__ == "__main__":
    unittest.main()
