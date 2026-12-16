# -*- coding: utf-8 -*-
r"""R-02 / R-12 / R-13：setup-linux.sh 的 cudart、选版配对与完整性中止行为
（真 bash + 假 curl/tar/systemctl，不联网）。

* R-02：cudart 的 URL 与 digest 和主包来自同一 release；digest 校验通过后才解包 .so；
  API digest 缺失时仓库 pin 表兜底。
* R-12：主包或 cudart 的 SHA-256 不匹配（API digest / 白名单）→ 整脚本立即中止（exit 3），
  不写配置、不装 systemd 单元 / 桌面入口（即使未传 --no-service/--no-desktop）。
* R-13：按上游 release 顺序选第一个「主包 + 同 CUDA 版本 cudart」都存在的成对版本；
  同一 release 多 CUDA 版本时按版本配对（不拿第一个 cudart 硬配第一个主包）；
  没有成对版本时退化为第一个主包并明确告警、不拿错版本的 cudart 凑数。
"""
import hashlib
import json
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

WRAPPER = r"""#!/usr/bin/env bash
fake_dir="$1"; shift
case "$(uname -s)" in
  MSYS*|CYGWIN*|MINGW*) fake_dir="$(cygpath -u "$fake_dir")" ;;
esac
export PATH="$fake_dir:$PATH"
exec bash "$@"
"""

# 假 curl：把请求 URL 记到日志；API 请求回 api.json，其余按 URL 的 basename 回 fake web 目录里的文件。
FAKE_CURL = r"""#!/usr/bin/env bash
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    --max-time|-H) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
printf '%s\n' "$url" >> "${FAKE_WEB_LOG:-/dev/null}"
base="${url%%\?*}"
case "$url" in
  *api.github.com*) src="$FAKE_WEB_DIR/api.json" ;;
  *) src="$FAKE_WEB_DIR/$(basename "$base")" ;;
esac
[ -f "$src" ] || exit 22
if [ -n "$out" ]; then cp "$src" "$out"; else cat "$src"; fi
"""

# 假 tar：不真的解压，只为两个包各自造出脚本预期会找的文件。
FAKE_TAR = r"""#!/usr/bin/env bash
dest=""; archive=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) dest="$2"; shift 2 ;;
    --strip-components=*) shift ;;
    -*) shift ;;
    *) archive="$1"; shift ;;
  esac
done
[ -n "$dest" ] || exit 1
mkdir -p "$dest"
case "$archive" in
  *llama.tar.gz)
    cat > "$dest/llama-server" <<'SH'
#!/usr/bin/env bash
echo "version: fake"
SH
    chmod +x "$dest/llama-server"
    ;;
  *cudart.tar.gz)
    mkdir -p "$dest/cudart"
    printf 'fake-cudart\n' > "$dest/cudart/libcudart.so.13"
    ;;
esac
exit 0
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
    env = dict(os.environ)
    env["PATH"] = str(Path(bash).parent) + os.pathsep + env.get("PATH", "")
    return env


def _posix(bash: str, path) -> str:
    raw = str(path)
    if os.name != "nt":
        return raw
    done = subprocess.run(
        [bash, "-c", 'command -v cygpath >/dev/null 2>&1 && cygpath -u "$1" || printf %s "$1"',
         "--", raw],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env=_bash_env(bash))
    return done.stdout.strip() or raw


@unittest.skipUnless(find_bash() and SETUP.exists(), "需要 bash，且当前分支带 setup-linux.sh")
class SetupCudartBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = find_bash()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="setup-cudart-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.config_home = self.tmp / "xdgconfig"
        self.desktop = self.tmp / "Desktop"
        self.fakeweb = self.tmp / "web"
        for d in (self.root / "scripts", self.root / "models", self.home, self.config_home,
                  self.desktop, self.fakeweb):
            d.mkdir(parents=True, exist_ok=True)
        # 配置/systemd/桌面入口测试需要模板齐全；exit 3 时应一个都不写
        for name in ("setup-linux.sh", "llama-assets.json", "llama-bin-hashes.txt",
                     "llama.conf.example.ini", "tlh-server.service",
                     "tlh-keepalive.service", "tlh-keepalive.timer", "tlh.desktop",
                     "open-tlh.sh"):
            shutil.copyfile(ROOT / "scripts" / name, self.root / "scripts" / name)

        self.fake_bin = self.tmp / "fakebin"
        _write_exe(self.fake_bin / "curl", FAKE_CURL)
        _write_exe(self.fake_bin / "tar", FAKE_TAR)
        _write_exe(self.fake_bin / "systemctl", FAKE_SYSTEMCTL)
        _write_exe(self.fake_bin / "xdg-user-dir", FAKE_XDG_USER_DIR)
        for name in ("gio", "update-desktop-database"):
            _write_exe(self.fake_bin / name, FAKE_NOOP)
        py = _posix(self.bash, sys.executable)
        _write_exe(self.fake_bin / "python3", '#!/usr/bin/env bash\nexec "%s" "$@"\n' % py)
        self.wrapper = self.tmp / "run-with-fake-path.sh"
        _write_exe(self.wrapper, WRAPPER)
        self.log = self.tmp / "web.log"

    def _sha(self, data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _add_asset(self, release, name, data, digest=True):
        url = "https://example.invalid/" + name
        (self.fakeweb / name).write_bytes(data)
        asset = {"name": name, "browser_download_url": url}
        if digest is True:
            asset["digest"] = "sha256:" + self._sha(data)
        elif isinstance(digest, str):
            asset["digest"] = digest
        release["assets"].append(asset)
        return asset

    def _write_api(self, releases):
        (self.fakeweb / "api.json").write_text(json.dumps(releases), encoding="utf-8")

    def _run(self, *extra, with_ui=False):
        """with_ui=True 时不传 --no-service/--no-desktop：用来证明完整性失败不会装服务/入口。"""
        ui = [] if with_ui else ["--no-service", "--no-desktop"]
        env = _bash_env(self.bash)
        env["HOME"] = _posix(self.bash, self.home)
        env["USER"] = "tlh-test"
        env["XDG_CONFIG_HOME"] = _posix(self.bash, self.config_home)
        env["FAKE_DESKTOP_DIR"] = _posix(self.bash, self.desktop)
        env["FAKE_SYSTEMCTL_LOG"] = _posix(self.bash, self.tmp / "systemctl.log")
        env["FAKE_WEB_DIR"] = _posix(self.bash, self.fakeweb)
        env["FAKE_WEB_LOG"] = _posix(self.bash, self.log)
        for key in ("LLAMA_CPP_ROOT", "LLAMA_API", "LLAMA_MIRROR", "LLAMA_MIRROR_FIRST",
                    "LLAMA_SKIP_DOWNLOAD"):
            env.pop(key, None)
        return subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin),
             "scripts/setup-linux.sh", "--backend", "cuda", *ui, *extra],
            cwd=str(self.root), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)

    def _out(self, proc) -> str:
        return proc.stdout + proc.stderr

    def _bin(self):
        return self.root / "bin" / "cuda"

    def _unit_file(self):
        return self.config_home / "systemd" / "user" / "tlh-server.service"

    def _desktop_file(self):
        return self.home / ".local" / "share" / "applications" / "tlh.desktop"

    def _assert_nothing_installed(self, out):
        self.assertFalse((self.root / "scripts" / "llama.conf.ini").exists(),
                         "完整性失败不应写配置：" + out)
        self.assertFalse(self._unit_file().exists(), "完整性失败不应装 systemd 单元：" + out)
        self.assertFalse(self._desktop_file().exists(), "完整性失败不应装桌面入口：" + out)
        self.assertFalse((self.desktop / "tlh.desktop").exists(),
                         "完整性失败不应往桌面拷贝入口：" + out)

    def _web_log(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    # -------------------------------------------------------------- R-02
    def test_cudart_digest_from_api_is_verified_and_so_installed(self):
        main_name = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_name = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        # 上游资产顺序：cudart 排在主包前面
        self._add_asset(rel, cu_name, b"fake-cudart-13.5")
        self._add_asset(rel, main_name, b"fake-main-13.5")
        self._write_api([rel])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn(f"SHA-256 校验通过（{main_name}）", out)
        self.assertIn(f"SHA-256 校验通过（{cu_name}）", out)
        self.assertIn("同 CUDA 版本 13.5 配对", out)
        self.assertTrue((self._bin() / "llama-server").exists(), out)
        self.assertTrue((self._bin() / "libcudart.so.13").exists(),
                        "cudart 包的 .so 没有解包进 bin/cuda：" + out)

    def test_pin_table_still_backs_up_when_api_digest_missing(self):
        main_name = "llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_name = "cudart-llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz"
        main_data = b"pin-main-b12681"
        cu_data = b"pin-cudart-b12681"
        rel = {"tag_name": "b12681", "assets": []}
        self._add_asset(rel, main_name, main_data, digest=False)
        self._add_asset(rel, cu_name, cu_data, digest=False)
        self._write_api([rel])
        # 用测试自己的 pin 表（仓库真实 pin 表只有 b12681 的官方哈希，对不上假包）
        (self.root / "scripts" / "llama-bin-hashes.txt").write_text(
            f"{main_name}   {self._sha(main_data)}\n{cu_name}   {self._sha(cu_data)}\n",
            encoding="utf-8")

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn(f"SHA-256 校验通过（{main_name}）", out)
        self.assertIn(f"SHA-256 校验通过（{cu_name}）", out)
        self.assertTrue((self._bin() / "libcudart.so.13").exists(), out)

    # -------------------------------------------------------------- R-13
    def test_multiple_cuda_versions_in_one_release_pair_same_version(self):
        """同一 release 有 12.8 与 13.5 两个 CUDA 版本：主包 12.8 必须配 cudart 12.8。"""
        main_128 = "llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz"
        main_135 = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_128 = "cudart-llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz"
        cu_135 = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        # 故意让第一个主包(12.8)与第一个 cudart(13.5)版本不一致：旧逻辑会错配
        self._add_asset(rel, main_128, b"main-12.8")
        self._add_asset(rel, cu_135, b"cudart-13.5")
        self._add_asset(rel, main_135, b"main-13.5")
        self._add_asset(rel, cu_128, b"cudart-12.8")
        self._write_api([rel])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        log = self._web_log()
        self.assertIn(main_128, log, out)
        self.assertIn(cu_128, log, "主包 CUDA 12.8 必须配同版本 cudart 12.8：" + log)
        self.assertNotIn(cu_135, log, "不能拿 13.5 的 cudart 配 12.8 的主包：" + log)
        self.assertIn("同 CUDA 版本 12.8 配对", out)

    def test_skips_main_without_same_version_cudart(self):
        """同 release 里第一个主包没有同版本 cudart 时，继续找下一个能配对的 CUDA 版本。"""
        main_124 = "llama-b13331-bin-ubuntu-cuda-12.4-x64.tar.gz"
        main_135 = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_135 = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel, main_124, b"main-12.4")   # 没有 cudart 12.4
        self._add_asset(rel, main_135, b"main-13.5")
        self._add_asset(rel, cu_135, b"cudart-13.5")
        self._write_api([rel])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        log = self._web_log()
        self.assertIn(main_135, log, out)
        self.assertIn(cu_135, log, out)
        self.assertNotIn(main_124, log, "12.4 没有同版本 cudart，应改用 13.5 成对版本：" + log)
        self.assertIn("同 CUDA 版本 13.5 配对", out)

    def test_falls_back_to_older_paired_release(self):
        """最新 release 缺少成对 cudart 时，按上游顺序退到下一个有完整配对的 release。"""
        new_main = "llama-b13332-bin-ubuntu-cuda-13.5-x64.tar.gz"
        old_main = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        old_cu = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel_new = {"tag_name": "b13332", "assets": []}
        self._add_asset(rel_new, new_main, b"fake-main-b13332")   # 这个版本没有 cudart
        rel_old = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel_old, old_main, b"old-main")
        self._add_asset(rel_old, old_cu, b"old-cudart")
        self._write_api([rel_new, rel_old])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("版本 b13331", out)
        log = self._web_log()
        self.assertIn(old_main, log, out)
        self.assertIn(old_cu, log, out)
        self.assertNotIn(new_main, log, "b13332 没有 cudart 配对，应跳过它选 b13331：" + log)
        self.assertTrue((self._bin() / "libcudart.so.13").exists(), out)

    def test_no_paired_release_degrades_with_warning(self):
        """所有 release 都没有成对版本：退化为第一个主包并明确告警，不拿错版本 cudart。"""
        new_main = "llama-b13332-bin-ubuntu-cuda-13.5-x64.tar.gz"
        old_main = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        wrong_cu = "cudart-llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz"
        rel_new = {"tag_name": "b13332", "assets": []}
        self._add_asset(rel_new, new_main, b"fake-main-b13332")
        rel_old = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel_old, old_main, b"old-main")
        self._add_asset(rel_old, wrong_cu, b"wrong-cudart-12.8")   # 版本不配 13.5
        self._write_api([rel_new, rel_old])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("没有找到与主包同 CUDA 版本的 cudart_linux 包", out)
        self.assertIn("版本 b13332", out)
        self.assertIn("主包 CUDA 13.5", out)
        log = self._web_log()
        self.assertIn(new_main, log, out)
        self.assertNotIn(wrong_cu, log, "不能拿 12.8 的 cudart 配 13.5 的主包：" + log)
        self.assertTrue((self._bin() / "llama-server").exists(), out)
        self.assertFalse((self._bin() / "libcudart.so.13").exists(), out)

    # -------------------------------------------------------------- R-12
    def test_cudart_digest_mismatch_aborts_whole_install(self):
        main_name = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_name = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel, main_name, b"fake-main-13.5")
        # JSON 里的 digest 与下载到的 cudart 内容不一致（模拟被篡改的镜像/坏包）
        self._add_asset(rel, cu_name, b"fake-cudart-tampered",
                        digest="sha256:" + self._sha(b"different-cudart"))
        self._write_api([rel])

        # 不传 --no-service/--no-desktop：R-12 要求整脚本中止，服务与入口也不能装
        proc = self._run(with_ui=True)
        out = self._out(proc)
        self.assertEqual(proc.returncode, 3, out)
        self.assertIn("SHA-256 不匹配", out)
        self.assertIn("已中止整个安装", out)
        self.assertIn(cu_name, out)
        self.assertFalse((self._bin() / "libcudart.so.13").exists(),
                         "校验失败后不能解压 cudart：" + out)
        self._assert_nothing_installed(out)

    def test_main_digest_mismatch_aborts_whole_install(self):
        main_name = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_name = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel, main_name, b"fake-main-tampered",
                        digest="sha256:" + self._sha(b"different-main"))
        self._add_asset(rel, cu_name, b"fake-cudart-13.5")
        self._write_api([rel])

        proc = self._run(with_ui=True)
        out = self._out(proc)
        self.assertEqual(proc.returncode, 3, out)
        self.assertIn("SHA-256 不匹配", out)
        self.assertIn("已中止整个安装", out)
        self.assertFalse((self._bin() / "llama-server").exists(),
                         "主包校验失败后不能解压主包：" + out)
        self.assertNotIn(cu_name, self._web_log(), "主包校验失败后不应继续下载 cudart")
        self._assert_nothing_installed(out)

    def test_pin_mismatch_aborts_whole_install(self):
        """仓库白名单不匹配也算 SHA-256 完整性失败：同样 exit 3、不装配置/服务/入口。"""
        main_name = "llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b12681", "assets": []}
        self._add_asset(rel, main_name, b"pin-main-tampered", digest=False)
        self._write_api([rel])
        (self.root / "scripts" / "llama-bin-hashes.txt").write_text(
            f"{main_name}   {self._sha(b'other-main')}\n", encoding="utf-8")

        proc = self._run(with_ui=True)
        out = self._out(proc)
        self.assertEqual(proc.returncode, 3, out)
        self.assertIn("SHA-256 与仓库白名单不一致", out)
        self.assertIn("已中止整个安装", out)
        self._assert_nothing_installed(out)


if __name__ == "__main__":
    unittest.main()
