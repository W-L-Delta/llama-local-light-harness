# -*- coding: utf-8 -*-
"""GTK 外壳渲染回归：默认不能强制 WebKitGTK 软件渲染（卡顿 + 磨砂失效）。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

try:
    from test_gtk_shell import SRC, _load_shell  # noqa: E402
except ImportError:  # pragma: no cover - 从 repo 根以 tests.xxx 方式运行时走这里
    from tests.test_gtk_shell import SRC, _load_shell  # noqa: E402

KEYS = ("WEBKIT_DISABLE_COMPOSITING_MODE", "WEBKIT_DISABLE_DMABUF_RENDERER")


class GtkShellAccelerationTest(unittest.TestCase):
    def test_shell_does_not_force_software_rendering(self):
        """默认必须走硬件合成；两行 setdefault 会强制软件渲染（旧 NVIDIA workaround）。"""
        for key in KEYS:
            self.assertNotIn(f'setdefault("{key}"', SRC)
            self.assertNotIn(f"setdefault('{key}'", SRC)
            # 仍保留操作者显式 opt-out 的说明（不阻止外部 env）
            self.assertIn(key, SRC)

    def test_import_leaves_acceleration_env_untouched(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in KEYS:
                os.environ.pop(key, None)
            _load_shell()
            for key in KEYS:
                self.assertNotIn(key, os.environ, "导入外壳不能偷偷设置 " + key)
            for key in KEYS:
                os.environ[key] = "0"
            _load_shell()
            for key in KEYS:
                self.assertEqual(os.environ[key], "0")


if __name__ == "__main__":
    unittest.main()
