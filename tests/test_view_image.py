# -*- coding: utf-8 -*-
"""view_image：图片读取/存储、多模态 tool 消息、运行时视觉门控。"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from agent import attachments, executor as executor_mod, prompt, runtime  # noqa: E402
from agent.executor import Executor  # noqa: E402
from agent.view import SessionView  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80


def make_view(*, vision=False, tool_names=("view_image",)):
    return SessionView(
        conv="c1", perm="read", effective_perm="read", workspace="", workspace_note="",
        role="base", alias="m", max_tokens=100, tool_names=tuple(tool_names),
        all_tools=("view_image",), tool_levels={"view_image": "read"}, vision=vision,
    )


class ViewImageCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-view-image-test-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.store = self.tmp / "data" / "attachments"
        self.patch = mock.patch.object(attachments, "storage_dir", return_value=self.store)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_view_image_returns_attachment_id_not_text_base64(self):
        (self.ws / "red.png").write_bytes(PNG)
        r = tools.run("view_image", {"path": "red.png"}, "read", str(self.ws))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(r["images"]), 1)
        self.assertRegex(r["images"][0], r"^\w{16}$")
        self.assertNotIn("base64", r["output"])
        self.assertIn("red.png", r["output"])
        self.assertTrue(attachments.path_for(r["images"][0]).is_file(), "附件已短时落盘")
        data = attachments.data_url(r["images"][0])
        self.assertTrue(data.startswith("data:image/png;base64,"))

    def test_view_image_rejects_missing_non_image_and_outside_at_read(self):
        r = tools.run("view_image", {"path": "missing.png"}, "read", str(self.ws))
        self.assertFalse(r.get("ok"))
        self.assertIn("不存在", r.get("error", ""))
        (self.ws / "fake.txt").write_bytes(b"not an image at all")
        r = tools.run("view_image", {"path": "fake.txt"}, "read", str(self.ws))
        self.assertFalse(r.get("ok"))
        self.assertIn("PNG", r.get("error", ""))
        outside = self.tmp / "outside.png"
        outside.write_bytes(PNG)
        r = tools.run("view_image", {"path": str(outside)}, "read", str(self.ws))
        self.assertFalse(r.get("ok"), "read 权限不允许越出工作区")
        r = tools.run("view_image", {"path": str(outside)}, "full", str(self.ws))
        self.assertTrue(r.get("ok"), r)

    def test_tool_message_with_attachment_ids_becomes_multimodal_content(self):
        (self.ws / "red.png").write_bytes(PNG)
        r = tools.run("view_image", {"path": "red.png"}, "read", str(self.ws))
        msg = prompt.to_api_message(
            {"role": "tool", "tool_call_id": "call_1", "content": r["output"],
             "attachment_ids": r["images"]}, runtime.image_resolver)
        self.assertEqual(msg["role"], "tool")
        self.assertEqual(msg["tool_call_id"], "call_1")
        self.assertIsInstance(msg["content"], list)
        self.assertEqual([p["type"] for p in msg["content"]], ["text", "image_url"])
        self.assertTrue(msg["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
        plain = prompt.to_api_message({"role": "tool", "tool_call_id": "call_2", "content": "ok"})
        self.assertEqual(plain["content"], "ok")

    def test_tools_schema_hides_view_image_without_runtime_vision(self):
        off = runtime.tools_schema(make_view(vision=False), "zh", "read")
        self.assertFalse(off and any(t["function"]["name"] == "view_image" for t in off))
        on = runtime.tools_schema(make_view(vision=True), "zh", "read")
        self.assertTrue(on and any(t["function"]["name"] == "view_image" for t in on))

    def test_executor_rejects_stale_view_image_call_without_vision(self):
        calls = []
        ex = Executor(make_view(vision=False), interactive=True,
                      runner=lambda payload: calls.append(payload) or {"ok": True, "output": "seen"})
        out = ex.run("view_image", {"path": "red.png"})
        self.assertFalse(out.ok)
        self.assertIn("未启用视觉", out.output)
        self.assertEqual(calls, [], "守卫在 runner 之前，不能执行")
        ex2 = Executor(make_view(vision=True), interactive=True,
                       runner=lambda payload: {"ok": True, "output": "seen", "images": ["abcd"]})
        out2 = ex2.run("view_image", {"path": "red.png"})
        self.assertTrue(out2.ok, out2.output)
        self.assertEqual(out2.images, ("abcd",))

    def test_runtime_vision_uses_actual_props_and_resolve_view_overlays_it(self):
        view = make_view()
        props_on = {"modalities": {"vision": True}, "chat_template_caps": {"supports_tools": True}}
        patches = [
            mock.patch("config.parse_conf", return_value={}),
            mock.patch("core.panelproc.pool_cfg", return_value={"enabled": False}),
            mock.patch.object(runtime, "server_base_for", return_value="http://127.0.0.1:43123"),
            mock.patch("core.llama_props.props", return_value=props_on),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertTrue(runtime.runtime_vision(view))
        with mock.patch("core.llama_props.props", return_value={"modalities": {"vision": False}}):
            self.assertFalse(runtime.runtime_vision(view))
        with mock.patch("core.llama_props.props", return_value={}):
            self.assertFalse(runtime.runtime_vision(view), "旧版/加载中无字段必须 fail-closed")
        with mock.patch.object(runtime.view_mod, "resolve", return_value=view), \
             mock.patch.object(runtime, "runtime_vision", return_value=True):
            resolved = runtime.resolve_view("c1")
            self.assertTrue(resolved.vision)
        # 常驻池：本卡实例不在跑，不能偷用其它端口的能力
        with mock.patch("core.panelproc.pool_cfg", return_value={"enabled": True}), \
             mock.patch("core.panelproc.pool_port_map", return_value={"base": 43123}), \
             mock.patch("core.panelproc.health", return_value=False):
            self.assertFalse(runtime.runtime_vision(view))


if __name__ == "__main__":
    unittest.main()
