# -*- coding: utf-8 -*-
"""真浏览器回归：拖拽加入文字/图片/文本文件（用户反馈：拖拽加文字和图片没反应）。

由 scripts/dev/smoke-drop.mjs 用合成 DragEvent + DataTransfer 覆盖：
- 纯文字拖到线程 → 追加到输入框；拖到输入框 → 插到光标处；
- 文本文件/图片文件（DataTransfer.files）→ 进入 pendingAtts（text/image）；
- 网页图片（text/html 里 data:image 的 <img>）→ 图片附件；
- 没有 text/plain 的富文本 → 从 HTML 取文字插入。
"""
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase


class BrowserChatDropCase(BrowserSmokeBase):
    def test_drop_text_and_images_into_chat(self):
        self._reset(scripts=[])
        payload = self._run_smoke("drop", "/chat")
        self.assertEqual(payload.get("clientErrors"), [], payload.get("clientErrors"))
        self.assertEqual(payload.get("mode"), "drop")

        # 1) 纯文字拖到线程：换行追加到已有草稿
        t = payload.get("textToThread") or {}
        self.assertTrue(t.get("prevented"), "纯文字 drop 必须 preventDefault: %r" % (t,))
        self.assertEqual(t.get("path"), "/chat", "拖入文字不能把页面导航走: %r" % (t,))
        self.assertEqual(t.get("input"), "已有的草稿\n拖入的文字", "拖入文字应追加到输入框: %r" % (t,))

        # 2) 拖到输入框：插入光标处
        ti = payload.get("textToInput") or {}
        self.assertEqual(ti.get("input"), "光标处文字", "拖到输入框应在光标处插入: %r" % (ti,))

        # 3) 文本文件
        tf = payload.get("textFile") or {}
        atts = tf.get("atts") or []
        self.assertEqual(len(atts), 1, "拖入 .txt 应得到一个文本附件: %r" % (tf,))
        self.assertEqual(atts[0].get("kind"), "text", tf)
        self.assertEqual(atts[0].get("name"), "笔记.txt", tf)
        self.assertIn("第一行", atts[0].get("text") or "", tf)
        self.assertEqual(tf.get("input"), "", "拖入文件不应把文件名当文字塞进输入框: %r" % (tf,))

        # 4) 图片文件（PNG）→ 缩小成 data URL 图片附件
        imf = payload.get("imageFile") or {}
        iatts = imf.get("atts") or []
        self.assertEqual(len(iatts), 1, "拖入 .png 应得到一个图片附件: %r" % (imf,))
        self.assertEqual(iatts[0].get("kind"), "image", imf)
        self.assertEqual(iatts[0].get("name"), "dot.png", imf)
        self.assertTrue((iatts[0].get("url") or "").startswith("data:image/"), imf)

        # 5) 网页图片（text/html 的 data:image <img>）→ 图片附件，不导航
        hi = payload.get("htmlImage") or {}
        hatts = hi.get("atts") or []
        self.assertTrue(hi.get("prevented"), hi)
        self.assertEqual(len(hatts), 1, "拖入网页图片应成为图片附件: %r" % (hi,))
        self.assertEqual(hatts[0].get("kind"), "image", hi)
        self.assertEqual(hatts[0].get("name"), "小图", hi)
        self.assertTrue((hatts[0].get("url") or "").startswith("data:image/"), hi)
        self.assertEqual(hi.get("input"), "", "图片不应被当文字塞进输入框: %r" % (hi,))

        # 6) 富文本无 text/plain → 从 HTML 取文字
        ht = payload.get("htmlText") or {}
        self.assertEqual(ht.get("input"), "富文本文字", "富文本拖入应从 HTML 取文字: %r" % (ht,))
        self.assertEqual(ht.get("atts"), [], "文字拖入不应生成附件: %r" % (ht,))


if __name__ == "__main__":
    unittest.main()
