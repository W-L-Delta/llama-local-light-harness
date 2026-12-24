# -*- coding: utf-8 -*-
r"""P2-27/28/32：setup-linux.sh 的真行为（真 bash + 假 systemctl，不联网）。

* 27：仓库根 / HOME / XDG_CONFIG_HOME 故意带 ``& #``（POSIX 上再加 ``\``），
  断言装出来的 unit / desktop / conf 里是**字面路径**——旧版 sed 直接代值，
  ``&`` 会展开成整个匹配、``#`` 会截断 sed 表达式、``\`` 会被当转义，
  要么写坏文件，要么安装直接中断。
* 28：单元必须写进 ``${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user``，
  XDG_CONFIG_HOME 设了却写 ~/.config 的话，start-llama.sh / 面板会认不出单元。
* 32：``--no-service`` 只跳过 systemd 单元，桌面入口照装；另有 ``--no-desktop``。

脚本本身是 Linux 安装器，这里只跑「配置/单元/入口」这三段：先在临时目录里
搭一个假仓库（bin/<backend>/llama-server 存在 → 不触发下载），再用 --backend cpu
跳过显卡探测的不确定性。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bashutil import find_bash  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "scripts" / "setup-linux.sh"

# 假命令：setup 只用到 systemctl（enable/daemon-reload）、xdg-user-dir、gio、
# update-desktop-database；另外把 curl/tar 也挡掉，保证测试永不联网。
WRAPPER = r"""#!/usr/bin/env bash
fake_dir="$1"; shift
case "$(uname -s)" in
  MSYS*|CYGWIN*|MINGW*) fake_dir="$(cygpath -u "$fake_dir")" ;;
esac
export PATH="$fake_dir:$PATH"
exec bash "$@"
"""

FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_SYSTEMCTL_LOG:-/dev/null}"
exit 0
"""

FAKE_XDG_USER_DIR = r"""#!/usr/bin/env bash
printf '%s\n' "${FAKE_DESKTOP_DIR:-$HOME/Desktop}"
"""

FAKE_NOOP = r"""#!/usr/bin/env bash
exit 0
"""


def _write_exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n"：Windows 上默认会写 CRLF，shebang 带 \r 在 bash 里直接不可执行
    path.write_text(text, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)


def _bash_env(bash: str) -> dict:
    """跑 bash 时用的环境：Git Bash 的 dir 必须在 PATH 里，否则 dirname/cygpath 都找不到。"""
    env = dict(os.environ)
    env["PATH"] = str(Path(bash).parent) + os.pathsep + env.get("PATH", "")
    return env


def _posix(bash: str, path) -> str:
    """Windows 上把 C:\\... 转成 /c/...（bash 进程里看到的形态）。"""
    raw = str(path)
    if os.name != "nt":
        return raw
    done = subprocess.run(
        [bash, "-c", 'command -v cygpath >/dev/null 2>&1 && cygpath -u "$1" || printf %s "$1"',
         "--", raw],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env=_bash_env(bash))
    return done.stdout.strip() or raw


def _mixed(bash: str, posix_path: str) -> str:
    """Git Bash 把 /c/... 参数转给原生 python 时的形态（C:/...）；没有 cygpath 就原样。"""
    done = subprocess.run(
        [bash, "-c", 'command -v cygpath >/dev/null 2>&1 && cygpath -m "$1" || printf %s "$1"',
         "--", posix_path],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env=_bash_env(bash))
    return done.stdout.strip() or posix_path


@unittest.skipUnless(find_bash() and SETUP.exists(), "需要 bash，且当前分支带 setup-linux.sh")
class SetupRenderingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = find_bash()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="setup-p2-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # 特殊字符：& 是 sed 的「整个匹配」、# 是 sed 分隔符、\ 是转义符。
        # Windows 文件名里不能有 \，所以只在 POSIX 上把反斜杠也塞进路径。
        self.special = "TL & Test #dir" if os.name == "nt" else "TL & Test #dir\\more"
        self.root = self.tmp / self.special / "root"
        self.home = self.tmp / self.special / "home"
        self.config_home = self.tmp / self.special / "cfg#home"
        self.desktop_dir = self.tmp / "桌面 & dir"
        for d in (self.home, self.config_home, self.desktop_dir, self.root / "models"):
            d.mkdir(parents=True)

        scripts = self.root / "scripts"
        scripts.mkdir(parents=True)
        for name in ("setup-linux.sh", "tlh-server.service", "tlh-keepalive.service",
                     "tlh-keepalive.timer", "tlh.desktop",
                     "llama.conf.example.ini", "open-tlh.sh"):
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)
        # bin/<backend>/llama-server 存在 → setup 不会进下载分支；可执行与否都行
        _write_exe(self.root / "bin" / "cpu" / "llama-server", "#!/usr/bin/env bash\nexit 0\n")

        self.fake_bin = self.tmp / "fakebin"
        _write_exe(self.fake_bin / "systemctl", FAKE_SYSTEMCTL)
        _write_exe(self.fake_bin / "xdg-user-dir", FAKE_XDG_USER_DIR)
        for name in ("gio", "update-desktop-database", "curl", "tar"):
            _write_exe(self.fake_bin / name, FAKE_NOOP)
        # setup 第一步强制要求 python3：用当前跑的 Python 做一个 shim，避免 CI 上没
        # python3 而整组跳过（Windows 的 setup-python 只保证 python）。
        py = _posix(self.bash, sys_executable())
        _write_exe(self.fake_bin / "python3", '#!/usr/bin/env bash\nexec "%s" "$@"\n' % py)

        self.wrapper = self.tmp / "run-with-fake-path.sh"
        _write_exe(self.wrapper, WRAPPER)

        # 路径别名：Linux 上就是 POSIX 路径；Windows Git Bash 会把「/ 开头」的参数
        # 转成 C:/... 再交给原生 python，两种形态都算「字面路径没被 sed 写坏」。
        self.root_alias = self._aliases(_posix(self.bash, self.root))
        self.home_alias = self._aliases(_posix(self.bash, self.home))
        self.home_posix = _posix(self.bash, self.home)
        self.config_home_posix = _posix(self.bash, self.config_home)

    # ------------------------------------------------------------------ 工具
    def _aliases(self, posix_path: str) -> tuple:
        if os.name != "nt":
            return (posix_path,)
        return (posix_path, _mixed(self.bash, posix_path))

    def _run(self, *args, xdg=True):
        env = _bash_env(self.bash)
        env["HOME"] = self.home_posix
        if xdg:
            env["XDG_CONFIG_HOME"] = self.config_home_posix
        else:
            env.pop("XDG_CONFIG_HOME", None)
        env["USER"] = "tlh-test"   # setup 会打印 loginctl 提示（$USER 在 set -u 下必须存在）
        env["FAKE_DESKTOP_DIR"] = _posix(self.bash, self.desktop_dir)
        env["FAKE_SYSTEMCTL_LOG"] = str(self.tmp / "systemctl.log")
        env.pop("LLAMA_CPP_ROOT", None)          # 让脚本用「假仓库」当根
        env.pop("LLAMA_SKIP_DOWNLOAD", None)     # 显式传 --skip-download
        return subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin),
             "scripts/setup-linux.sh", "--backend", "cpu", "--skip-download", *args],
            cwd=str(self.root), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )

    def _out(self, proc) -> str:
        return proc.stdout + proc.stderr

    def _unit_file(self):
        return self.config_home / "systemd" / "user" / "tlh-server.service"

    def _keepalive_service_file(self):
        return self.config_home / "systemd" / "user" / "tlh-keepalive.service"

    def _timer_file(self):
        return self.config_home / "systemd" / "user" / "tlh-keepalive.timer"

    def _desktop_file(self):
        return self.home / ".local" / "share" / "applications" / "tlh.desktop"

    def _assert_any_alias(self, text: str, template: str, aliases: tuple, msg: str):
        """路径字面形态：Linux 是 POSIX 路径；Windows Git Bash 交给原生 python 时是 C:/...。"""
        tried = []
        for alias in aliases:
            wanted = template.format(p=alias)
            tried.append(wanted)
            if wanted in text:
                return
        self.fail(f"{msg}（期望之一：{tried}）")

    def _assert_installed_ok(self, proc):
        # --skip-download 且二进制不可执行时会以 2 退出（降级路径），配置/入口照装；
        # 可执行时是 0。两种都算安装流程完整。
        self.assertIn(proc.returncode, (0, 2), self._out(proc))

    # ------------------------------------------------------------------ 用例
    def test_27_special_chars_rendered_literally(self):
        proc = self._run()
        self._assert_installed_ok(proc)

        unit = self._unit_file()
        self.assertTrue(unit.exists(), "单元没写进 XDG_CONFIG_HOME：" + self._out(proc))
        utext = unit.read_text(encoding="utf-8")
        self._assert_any_alias(utext, "WorkingDirectory={p}", self.root_alias,
                               "unit 的 WorkingDirectory 被写坏")
        self._assert_any_alias(utext, 'Environment="LD_LIBRARY_PATH={p}/bin/cpu"',
                               self.root_alias, "unit 的 LD_LIBRARY_PATH 被写坏")
        self._assert_any_alias(
            utext, 'ExecStart=/usr/bin/env bash "{p}/scripts/start-llama.sh" --foreground',
            self.root_alias, "unit 的 ExecStart 路径/引号被写坏")
        self.assertNotIn("%h/llama-local-light-harness", utext, "占位符没被替换")
        self.assertNotIn("%BACKEND%", utext)

        kunit = self._keepalive_service_file()
        self.assertTrue(kunit.exists(), "保活 service 没写进 unit 目录")
        ktext = kunit.read_text(encoding="utf-8")
        self._assert_any_alias(
            ktext, 'ExecStart=/usr/bin/env bash "{p}/scripts/start-llama.sh" --ensure',
            self.root_alias, "保活 service 的 ExecStart 路径/引号被写坏")
        self.assertNotIn("%h/llama-local-light-harness", ktext)
        timer = self._timer_file()
        self.assertTrue(timer.exists(), "保活 timer 没写进 unit 目录")
        ttext = timer.read_text(encoding="utf-8")
        self.assertIn("Unit=tlh-keepalive.service", ttext)
        self.assertIn("OnUnitInactiveSec=180s", ttext)

        desktop = self._desktop_file()
        self.assertTrue(desktop.exists())
        dtext = desktop.read_text(encoding="utf-8")
        # Exec 的整条路径必须仍被双引号包住（安装目录含空格时桌面启动器才不拆参）
        self._assert_any_alias(dtext, 'Exec="{p}/scripts/open-tlh.sh"', self.root_alias,
                               "desktop Exec 的路径/引号被写坏")
        self._assert_any_alias(dtext, "TryExec={p}/scripts/open-tlh.sh", self.root_alias,
                               "desktop TryExec 被写坏")
        self._assert_any_alias(dtext, "Icon={p}/web/assets/app.png", self.root_alias,
                               "desktop Icon 被写坏")
        # 桌面图标副本落到 xdg-user-dir 指出的目录（中文 + 空格 + &）
        self.assertTrue((self.desktop_dir / "tlh.desktop").exists(),
                        "桌面图标没拷到 xdg-user-dir DESKTOP 指出的目录")

        conf = self.root / "scripts" / "llama.conf.ini"
        self.assertTrue(conf.exists())
        ctext = conf.read_text(encoding="utf-8")
        self._assert_any_alias(ctext, "workspace  = {p}/llama-workspace", self.home_alias,
                               "HOME 里的 & # 被 sed 写坏了")
        self.assertIn("backend      = cpu", ctext)
        self.assertNotIn("models\\", ctext, "models\\ 没有换成 Linux 风格 models/")

    def test_28_unit_dir_follows_xdg_config_home(self):
        proc = self._run()
        self._assert_installed_ok(proc)
        self.assertTrue(self._unit_file().exists(), self._out(proc))
        # 不能同时再写一份到 ~/.config：面板/启动脚本只认 XDG_CONFIG_HOME 那个
        self.assertFalse((self.home / ".config" / "systemd" / "user" / "tlh-server.service").exists())
        self.assertIn(self.config_home_posix, proc.stdout,
                      "输出里应打印实际单元目录，便于操作者核对")

    def test_28_falls_back_to_home_config(self):
        proc = self._run(xdg=False)
        self._assert_installed_ok(proc)
        self.assertTrue(
            (self.home / ".config" / "systemd" / "user" / "tlh-server.service").exists(),
            "没设 XDG_CONFIG_HOME 时应回退 ~/.config/systemd/user：" + self._out(proc))

    def test_32_no_service_still_installs_desktop_entry(self):
        proc = self._run("--no-service")
        self._assert_installed_ok(proc)
        out = self._out(proc)
        self.assertFalse(self._unit_file().exists(), "按 --no-service 不该装 systemd 单元")
        self.assertTrue(self._desktop_file().exists(),
                        "--no-service 不能连桌面入口一起跳过：" + out)
        self.assertTrue((self.desktop_dir / "tlh.desktop").exists())
        self.assertIn("按 --no-service 跳过 systemd 单元（桌面入口照装）", out)
        self.assertIn("按 --no-service 没有安装 systemd 单元（桌面入口已安装）", out)
        # 没装单元就不该去 enable
        log = self.tmp / "systemctl.log"
        self.assertFalse(log.exists() and "enable" in log.read_text(encoding="utf-8"),
                         "跳过单元安装时不能还去 systemctl enable")

    def test_32_no_desktop_still_installs_unit(self):
        proc = self._run("--no-desktop")
        self._assert_installed_ok(proc)
        out = self._out(proc)
        self.assertTrue(self._unit_file().exists(), "按 --no-desktop 仍应装 systemd 单元：" + out)
        self.assertFalse(self._desktop_file().exists(),
                         "按 --no-desktop 不该装桌面入口")
        self.assertIn("按 --no-desktop 跳过桌面入口（systemd 单元照装）", out)
        log = self.tmp / "systemctl.log"
        calls = log.read_text(encoding="utf-8") if log.exists() else ""
        self.assertIn("enable --now tlh-keepalive.timer", calls,
                      "服务照装时应执行 systemctl --user enable --now tlh-keepalive.timer")
        self.assertNotIn("enable tlh-server", calls,
                         "旧版登录自启服务不再 enable；自启与保活统一交给 timer")

    def test_32_help_lists_both_flags(self):
        env = _bash_env(self.bash)
        env["HOME"] = self.home_posix
        env["USER"] = "tlh-test"
        proc = subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin), "scripts/setup-linux.sh", "--help"],
            cwd=str(self.root), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, self._out(proc))
        self.assertIn("--no-service  只跳过 systemd 单元；桌面入口照装", proc.stdout)
        self.assertIn("--no-desktop  只跳过桌面入口；systemd 单元照装", proc.stdout)
        self.assertNotIn("set -euo pipefail", proc.stdout, "帮助不该把 set 行也打出来")


def sys_executable() -> str:
    """当前测试进程的 Python（给假仓库做 python3 shim）。"""
    import sys
    return sys.executable


if __name__ == "__main__":
    unittest.main()
