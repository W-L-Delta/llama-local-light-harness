# -*- coding: utf-8 -*-
r"""R-02：setup-linux.sh 的 cudart 下载与校验行为（真 bash + 假 curl/tar，不联网）。

旧版把 cudart 的 digest 传成 ``"-"``，而 pin 表只有旧版 b12681；当前上游 b13331 的
cudart 没有 pin，于是校验必然 fail-closed（审计 REL-04）。这里用临时构造的 release
JSON 验证真实行为：

* cudart 的 URL 与 digest 和主包来自同一个 release；digest 校验通过后才解包 .so；
* cudart 内容与 API digest 不一致时校验失败（不降级，不落 .so）；
* 当前 release 没有 cudart 时，不会去拿别的 release 的 cudart 来配；
* API digest 缺失时，仓库 pin 表仍能兜底（保留无 digest 时的 pin/fail-closed 语义）。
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
        self.fakeweb = self.tmp / "web"
        for d in (self.root / "scripts", self.root / "models", self.home, self.fakeweb):
            d.mkdir(parents=True, exist_ok=True)
        for name in ("setup-linux.sh", "llama-assets.json", "llama-bin-hashes.txt",
                     "llama.conf.example.ini"):
            shutil.copyfile(ROOT / "scripts" / name, self.root / "scripts" / name)

        self.fake_bin = self.tmp / "fakebin"
        _write_exe(self.fake_bin / "curl", FAKE_CURL)
        _write_exe(self.fake_bin / "tar", FAKE_TAR)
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

    def _run(self, *extra):
        env = _bash_env(self.bash)
        env["HOME"] = _posix(self.bash, self.home)
        env["USER"] = "tlh-test"
        env["FAKE_WEB_DIR"] = _posix(self.bash, self.fakeweb)
        env["FAKE_WEB_LOG"] = _posix(self.bash, self.log)
        for key in ("LLAMA_CPP_ROOT", "LLAMA_API", "LLAMA_MIRROR", "LLAMA_MIRROR_FIRST",
                    "LLAMA_SKIP_DOWNLOAD"):
            env.pop(key, None)
        return subprocess.run(
            [self.bash, str(self.wrapper), str(self.fake_bin),
             "scripts/setup-linux.sh", "--backend", "cuda", "--no-service", "--no-desktop",
             *extra],
            cwd=str(self.root), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)

    def _out(self, proc) -> str:
        return proc.stdout + proc.stderr

    def _bin(self):
        return self.root / "bin" / "cuda"

    # -------------------------------------------------------------- 用例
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
        self.assertTrue((self._bin() / "llama-server").exists(), out)
        self.assertTrue((self._bin() / "libcudart.so.13").exists(),
                        "cudart 包的 .so 没有解包进 bin/cuda：" + out)

    def test_cudart_digest_mismatch_fails_and_so_not_installed(self):
        main_name = "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        cu_name = "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"
        rel = {"tag_name": "b13331", "assets": []}
        self._add_asset(rel, main_name, b"fake-main-13.5")
        # JSON 里的 digest 与下载到的 cudart 内容不一致（模拟被篡改的镜像/坏包）
        self._add_asset(rel, cu_name, b"fake-cudart-tampered",
                        digest="sha256:" + self._sha(b"different-cudart"))
        self._write_api([rel])

        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 2, out)
        self.assertIn("SHA-256 不匹配", out)
        self.assertIn(cu_name, out)
        self.assertFalse((self._bin() / "libcudart.so.13").exists(),
                         "校验失败后不能解压 cudart：" + out)
        # 降级契约：二进制失败仍继续装配置
        self.assertTrue((self.root / "scripts" / "llama.conf.ini").exists(), out)

    def test_cudart_comes_from_same_release_as_main(self):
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
        self.assertIn("当前版本（b13332）没有 cudart_linux 包", out)
        log = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        self.assertNotIn(old_cu, log, "不能拿别的 release 的 cudart 配主包：" + log)
        self.assertIn(new_main, log, out)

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


if __name__ == "__main__":
    unittest.main()
