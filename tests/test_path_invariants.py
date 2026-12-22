# -*- coding: utf-8 -*-
"""路径不变量：任意输入下「审批是否越界」必须与「真正解析落点是否越界」一致。

审计 2026-12-19 的补充要求：不只测一两个引号样例，还要用确定性的生成式样本锁住
approval._outside / resolve_path / core.paths.is_outside 之间的一致性契约。
同时做一个源码形状守卫：路径归一化只能有 core.paths.normalize_raw 这一个入口。
"""
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import approval  # noqa: E402
from core.paths import inside, is_outside, normalize_raw, resolve_path  # noqa: E402


class PathConsistencyInvariantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="path-invariant-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.out = self.tmp / "out"
        self.ws.mkdir()
        self.out.mkdir()
        (self.ws / "a.txt").write_text("a", encoding="utf-8")
        (self.out / "b.txt").write_text("b", encoding="utf-8")

    def _samples(self):
        ws = str(self.ws)
        b_txt = str(self.out / "b.txt")
        fixed = [
            "", ".", "..", "../", "a.txt", "sub/../a.txt", "../out/b.txt",
            str(self.ws / "a.txt"), b_txt,
            '"a.txt"', f'"{ws}"', f'"{b_txt}"',
            f'  "{b_txt}"  ', f'"../out/b.txt"', "'a.txt'",
            "./a.txt", "~/does-not-exist.txt", "a/../../out/b.txt",
            "C:/definitely/not/in/workspace.txt", "nul", "nul.txt",
        ]
        rng = random.Random(20261219)
        parts = ["a", "b", "sub", ".", "..", "x.txt", '"q"', " ", "ok"]
        seps = ["/", "\\"]
        for _ in range(240):
            n = rng.randint(1, 4)
            raw = rng.choice(seps).join(rng.choice(parts) for _ in range(n))
            if rng.random() < 0.35:
                raw = '"' + raw + '"'
            if rng.random() < 0.2:
                raw = " " + raw + " "
            fixed.append(raw)
        return fixed

    def test_outside_verdict_matches_actual_resolve_for_generated_paths(self):
        for raw in self._samples():
            norm = normalize_raw(raw)
            self.assertEqual(normalize_raw(norm), norm, "normalize_raw 必须幂等：" + repr(raw))
            approval_says = approval._outside(raw, str(self.ws))
            helper_says = is_outside(str(self.ws), raw)
            target = resolve_path(str(self.ws), raw, allow_outside=True)
            resolve_says = not inside(self.ws, target)
            self.assertEqual(approval_says, helper_says, repr(raw))
            self.assertEqual(approval_says, resolve_says, repr(raw))
            if approval_says:
                with self.assertRaises(PermissionError, msg=repr(raw)):
                    resolve_path(str(self.ws), raw)
            else:
                self.assertTrue(inside(self.ws, resolve_path(str(self.ws), raw)), repr(raw))
            # 包裹空白/双引号不应改变归一化后的语义（这是 #1 的根因形态）。
            wrapped = f'  "{norm}"  '
            self.assertEqual(normalize_raw(wrapped), norm, repr(raw))
            self.assertEqual(approval._outside(wrapped, str(self.ws)), approval_says, repr(raw))
            self.assertEqual(resolve_path(str(self.ws), wrapped, allow_outside=True), target, repr(raw))


class PathNormalizationArchitectureTest(unittest.TestCase):
    """把「只有一个归一化/越界判定入口」写成可执行的架构约束。"""

    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_paths_module_owns_normalization_and_outside_verdict(self):
        paths = self._read("panel/core/paths.py")
        approval_src = self._read("panel/core/approval.py")
        self.assertIn("def normalize_raw(", paths)
        self.assertIn("def is_outside(", paths)
        self.assertIn("def resolve_path(", paths)
        # approval 不能再自己实现 normalize（strip 引号）或 inside 比较。
        self.assertIn("return is_outside(workspace, path_text)", approval_src)
        self.assertNotIn(".strip('\"')", approval_src)
        self.assertNotIn("inside(", approval_src)

    def test_other_path_text_consumers_use_the_shared_normalizer(self):
        consumers = (
            "panel/api/post_models_cards.py",
            "panel/api/post_models_meta.py",
            "panel/api/post_sys_files.py",
            "panel/config.py",
            "panel/core/llama_bin.py",
            "panel/core/pickfile.py",
            "panel/core/shellguard.py",
        )
        for rel in consumers:
            src = self._read(rel)
            self.assertIn("normalize_raw", src, rel)
            self.assertNotIn(".strip('\"')", src, rel)
            self.assertNotIn(".strip(\"'\")", src, rel)
        # 拆分后路径解析实现在 tools_fs.py；门面与其余 tools_* 模块都不得自己剥引号。
        tools_src = self._read("panel/tools_fs.py")
        self.assertIn("from core.paths import inside, resolve_path", tools_src)
        for rel in ("panel/tools.py", "panel/tools_fs.py", "panel/tools_exec.py",
                    "panel/tools_common.py"):
            self.assertNotIn(".strip('\"')", self._read(rel), rel)


if __name__ == "__main__":
    unittest.main()
