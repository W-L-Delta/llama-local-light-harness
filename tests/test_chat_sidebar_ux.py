# -*- coding: utf-8 -*-
"""侧栏体验回归（2027-01-01）：设置重绘不跳滚动位置 / 侧栏不可选 / 拖拽排序接线。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
NODE_TEST = ROOT / "tests" / "js" / "sidebar_dnd.test.cjs"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class SidebarUxTest(unittest.TestCase):
    def test_settings_render_preserves_scroll_top(self):
        render = read(CHAT / "render.js")
        self.assertIn("function renderAll(opts)", render)
        self.assertIn("const keepScroll = !!(opts && opts.noScroll) || settingsOpen;", render)
        self.assertIn("renderChat(keepScroll ? { noScroll: true } : undefined);", render)
        msg = read(CHAT / "render-msg.js")
        self.assertIn("const scroller = $(\"chatScroll\");", msg)
        self.assertIn("const keepTop = (sameConv && opts && opts.noScroll && scroller) ? scroller.scrollTop : null;", msg)
        self.assertIn("if (keepTop != null && scroller) scroller.scrollTop = keepTop;", msg)
        settings = read(CHAT / "events-settings.js")
        self.assertIn("renderAll({ noScroll: true }); connect(); setClose();", settings)
        self.assertIn('renderAll({ noScroll: true }); fillSettings(); connect(); toast(I18N.t("已恢复默认设置"))', settings)

    def test_sidebar_text_is_not_selectable(self):
        css = read(ROOT / "web" / "assets" / "chat-layout.css")
        self.assertIn("#sidebar, #sidebar * { -webkit-user-select: none; user-select: none; }", css)
        # 只禁侧栏；聊天消息必须仍可选中复制
        self.assertNotIn("#thread, #thread * { -webkit-user-select: none", css)
        self.assertIn("user-select: text", read(ROOT / "web" / "assets" / "chat-refresh.css"))

    def test_conversation_and_workspace_rows_are_draggable(self):
        main = read(CHAT / "main.js")
        self.assertIn('import "./sidebar-dnd.js";', main)
        self.assertIn('import "./state.js";', main)
        self.assertLess(main.index("./state.js"), main.index("./sidebar-dnd.js"))
        dnd = read(CHAT / "sidebar-dnd.js")
        for token in ("dragstart", "dragover", "drop", "dragend", "window.sidebarBindDrag = sidebarBindDrag;",
                      "window.sidebarReorder = sidebarReorder;",
                      "sidebarMoveItem(kind, fromId, id, after);", "window.sidebarDragActive = () => !!sidebarDragState;"):
            self.assertIn(token, dnd)
        events_input = read(CHAT / "events-input.js")
        self.assertIn('typeof window.sidebarDragActive === "function" && window.sidebarDragActive()', events_input)
        self.assertIn('target.closest(".drag-sortable")', events_input)
        sidebar = read(CHAT / "render-sidebar.js")
        self.assertIn('if (typeof window.sidebarBindDrag === "function") window.sidebarBindDrag(el, "ws", w.id);', sidebar)
        self.assertIn('if (typeof window.sidebarBindDrag === "function") window.sidebarBindDrag(el, "conv", c.id);', sidebar)
        self.assertGreaterEqual(sidebar.count("window.sidebarJustDragged && window.sidebarJustDragged()"), 2)
        css = read(ROOT / "web" / "assets" / "chat-layout.css")
        self.assertIn("#sidebar .drag-sortable { cursor: grab; }", css)
        self.assertIn("#sidebar .ws.drop-before::before", css)
        self.assertIn("#sidebar .conv.drop-before::before", css)
        self.assertIn("#sidebar .ws.dragging, #sidebar .conv.dragging", css)

    def test_sidebar_dnd_node_behavior_test(self):
        self.assertTrue(NODE_TEST.exists(), "tests/js/sidebar_dnd.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过侧栏拖拽排序测试")
        proc = subprocess.run(
            [node, str(NODE_TEST)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0, f"侧栏拖拽排序测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
