# -*- coding: utf-8 -*-
"""Office/PDF 工具测试：临时工作区生成最小文件，覆盖 10 个工具、错误路径与快照钩子。"""
import base64
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_office as to  # noqa: E402
import tools_pdf as tp  # noqa: E402
from core import office_pdf_ops, office_pdf_write, office_util  # noqa: E402
from core.office_ooxml import read_package, replace_in_text_elements, write_package  # noqa: E402

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class OfficeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="office-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def call(self, handler, args, level="write", ws=None):
        return handler(args, str(ws or self.ws), level)

    def ok(self, result):
        if isinstance(result, dict):
            self.fail(f"期望成功文本，实际返回错误：{result}")
        return result

    def bad(self, result, *fragments):
        self.assertIsInstance(result, dict, f"期望 _err dict，实际：{result!r}")
        self.assertFalse(result.get("ok"), result)
        for fragment in fragments:
            self.assertIn(fragment, result.get("error", ""), result)
        return result

    def seed(self, name, data):
        path = self.ws / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def assert_xml_parts(self, path):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".xml") or name.endswith(".rels"):
                    ET.fromstring(archive.read(name))

    def create_docx(self, name, content):
        return self.ok(self.call(to._tool_create_docx, {"path": name, "content": content}))

    def create_xlsx(self, name, sheets):
        return self.ok(self.call(to._tool_create_xlsx, {"path": name, "sheets": sheets}))

    def create_pptx(self, name, slides):
        return self.ok(self.call(to._tool_create_pptx, {"path": name, "slides": slides}))


class DocxToolsTest(OfficeCase):
    def test_create_read_markdown_and_parts(self):
        self.seed("pic.png", PNG_1X1)
        md = ("# 标题\n\n第一段\n\n- 甲\n- 乙\n\n1. 第一\n2. 第二\n\n| 名称 | 数值 |\n|---|---|\n"
              "| 苹果 | 10 |\n\n![图](pic.png)\n")
        out = self.ok(self.call(to._tool_create_docx, {"path": "a.docx", "content": md, "title": "文档"}))
        self.assertIn("已创建 DOCX", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "a.docx"}, "read"))
        for fragment in ("DOCX: a.docx（7 段落，1 表格）", "[标题 1 1] 标题", "[段落 2] 第一段",
                         "[列表 3] - 甲", "[列表 5] 1. 第一", "[列表 6] 2. 第二",
                         "| 苹果 | 10 |", "[图片]"):
            self.assertIn(fragment, text)
        parts = read_package(self.ws / "a.docx")
        for name in ("word/document.xml", "word/styles.xml", "word/numbering.xml",
                     "word/_rels/document.xml.rels", "_rels/.rels", "[Content_Types].xml"):
            self.assertIn(name, parts)
        self.assertTrue(any(name.startswith("word/media/image") for name in parts))
        self.assert_xml_parts(self.ws / "a.docx")

    def test_edit_replace_placeholders_table_and_keep_parts(self):
        self.create_docx("t.docx", "# {{title}}\n\n你好 世界\n\n| A | B |\n|---|---|\n| 1 | 2 |\n")
        parts = read_package(self.ws / "t.docx")
        parts["custom/keep.bin"] = b"keep"
        write_package(self.ws / "t.docx", parts)
        out = self.ok(self.call(to._tool_edit_docx, {
            "path": "t.docx", "placeholders": {"{{title}}": "报告"},
            "replace": {"你好 世界": "你好 操作者"},
            "tables": [{"table": 1, "row": 1, "col": 1, "text": "名称"}]}))
        self.assertIn("替换 2 处", out)
        self.assertIn("表格单元格 1 个", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "t.docx"}, "read"))
        for fragment in ("[标题 1 1] 报告", "[段落 2] 你好 操作者", "| 名称 | B |"):
            self.assertIn(fragment, text)
        self.assertEqual(read_package(self.ws / "t.docx").get("custom/keep.bin"), b"keep")
        self.assert_xml_parts(self.ws / "t.docx")

    def test_replace_across_runs(self):
        paragraph = ET.fromstring(
            f'<w:p xmlns:w="{W_NS}"><w:r><w:t>前</w:t></w:r><w:r><w:t>后</w:t></w:r></w:p>')
        elems = [node for node in paragraph.iter() if node.tag == "{" + W_NS + "}t"]
        self.assertEqual(replace_in_text_elements(elems, "前后", "中"), 1)
        self.assertEqual("".join(node.text or "" for node in elems), "中")

    def test_table_cell_by_ref_and_no_op(self):
        self.create_docx("t2.docx", "| A | B |\n|---|---|\n| 1 | 2 |\n")
        self.ok(self.call(to._tool_edit_docx, {
            "path": "t2.docx", "tables": [{"table": 1, "cell": "B2", "text": "改"}]}))
        self.assertIn("| 1 | 改 |", self.ok(self.call(to._tool_read_document, {"path": "t2.docx"}, "read")))
        self.bad(self.call(to._tool_edit_docx, {"path": "t2.docx"}), "没有提供编辑操作")
        self.bad(self.call(to._tool_edit_docx, {
            "path": "t2.docx", "tables": [{"table": 9, "row": 1, "col": 1, "text": "x"}]}), "不存在")


class XlsxToolsTest(OfficeCase):
    def test_create_multi_sheet_formula_style_csv(self):
        out = self.ok(self.call(to._tool_create_xlsx, {"path": "book.xlsx", "sheets": [
            {"name": "数据", "header": True, "widths": [18, 10],
             "rows": [["名称", "数值"], ["苹果", 10], ["合计", "=SUM(B2:B2)"]],
             "styles": [{"range": "B2:B3", "number_format": "0.00", "fill": "FFFF00",
                         "bold": True, "align": "center"}]},
            {"name": "导入", "csv": "a,b\n1,2\n", "header": True}]}))
        self.assertIn("数据", out)
        self.assertIn("导入", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "book.xlsx"}, "read"))
        for fragment in ("XLSX: book.xlsx（2 个工作表）", "[工作表 数据]",
                         "R3: A3: 合计 | B3: =SUM(B2:B2)", "[工作表 导入]",
                         "R2: A2: 1 | B2: 2"):
            self.assertIn(fragment, text)
        filtered = self.ok(self.call(to._tool_read_document, {
            "path": "book.xlsx", "sheets": "数据", "range": "A1:B2"}, "read"))
        self.assertIn("R2: A2: 苹果 | B2: 10", filtered)
        self.assertNotIn("R3", filtered)
        parts = read_package(self.ws / "book.xlsx")
        styles = parts["xl/styles.xml"].decode("utf-8")
        for fragment in ("<b", 'rgb="FFFFFF00"', 'applyAlignment="1"', 'numFmtId="2"'):
            self.assertIn(fragment, styles)
        self.assertIn("fullCalcOnLoad", parts["xl/workbook.xml"].decode("utf-8"))
        self.assert_xml_parts(self.ws / "book.xlsx")

    def test_edit_cells_formula_rows_sheets_keep_parts(self):
        self.create_xlsx("in.xlsx", [
            {"name": "数据", "rows": [["名称", "数值"], ["苹果", 10], ["香蕉", 20],
                                     ["合计", "=SUM(B2:B3)"]]},
            {"name": "保留", "rows": [["x"]]}])
        parts = read_package(self.ws / "in.xlsx")
        parts["custom/keep.bin"] = b"keep"
        write_package(self.ws / "in.xlsx", parts)
        source_before = (self.ws / "in.xlsx").read_bytes()
        operations = [
            {"op": "set_cells", "sheet": "数据", "cell": "B2", "value": 11},
            {"op": "insert_rows", "sheet": "数据", "row": 2, "count": 1},
            {"op": "set_cells", "sheet": "数据", "cell": "A2", "value": "插入"},
            {"op": "add_sheet", "name": "新增", "header": True, "rows": [["x", "y"], [1, 2]]},
            {"op": "rename_sheet", "old": "新增", "new": "改名"},
            {"op": "set_cells", "sheet": "改名", "cell": "C1", "value": True},
            {"op": "delete_rows", "sheet": "数据", "row": 2, "count": 1},
            {"op": "insert_cols", "sheet": "数据", "col": 3, "count": 1},
            {"op": "delete_cols", "sheet": "数据", "col": 3, "count": 1},
            {"op": "delete_sheet", "sheet": "保留"}]
        out = self.ok(self.call(to._tool_edit_xlsx, {
            "path": "in.xlsx", "operations": operations, "output": "out.xlsx"}))
        self.assertIn("10 条操作", out)
        self.assertIn("公式里的单元格引用不会自动改写", out)
        self.assertEqual((self.ws / "in.xlsx").read_bytes(), source_before)
        self.assertIn("custom/keep.bin", read_package(self.ws / "out.xlsx"))
        text = self.ok(self.call(to._tool_read_document, {"path": "out.xlsx"}, "read"))
        for fragment in ("XLSX: out.xlsx（2 个工作表）", "[工作表 数据]",
                         "R2: A2: 苹果 | B2: 11", "R3: A3: 香蕉 | B3: 20",
                         "R4: A4: 合计 | B4: =SUM(B2:B3)", "[工作表 改名]",
                         "R1: A1: x | B1: y | C1: TRUE"):
            self.assertIn(fragment, text)
        self.assertNotIn("保留", text)
        self.assert_xml_parts(self.ws / "out.xlsx")

    def test_set_shorthand_and_clear(self):
        self.create_xlsx("s.xlsx", [{"name": "Sheet1", "rows": [["a", "b"], ["c", "d"]]}])
        self.ok(self.call(to._tool_edit_xlsx, {
            "path": "s.xlsx", "set": [{"sheet": "Sheet1", "cell": "A1", "value": None},
                                      {"sheet": "Sheet1", "cell": "B2", "value": "新"}]}))
        text = self.ok(self.call(to._tool_read_document, {"path": "s.xlsx"}, "read"))
        self.assertNotIn("A1: a", text)
        self.assertIn("B2: 新", text)


class PptxToolsTest(OfficeCase):
    def test_create_read_edit_and_keep_parts(self):
        self.seed("pic.png", PNG_1X1)
        slides = [
            {"title": "第一页", "bullets": ["要点一", {"text": "子要点", "level": 1}],
             "table": {"rows": [["A", "B"], ["1", "2"]]}, "image": "pic.png"},
            {"title": "第二页", "bullets": ["甲"]},
            {"title": "第三页", "bullets": ["乙"]}]
        out = self.ok(self.call(to._tool_create_pptx, {"path": "p.pptx", "slides": slides}))
        self.assertIn("3 张幻灯片", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "p.pptx"}, "read"))
        for fragment in ("PPTX: p.pptx（3 张幻灯片）", "标题: 第一页", "- 要点一",
                         "| A | B |", "[图片]", "标题: 第二页", "- 甲"):
            self.assertIn(fragment, text)
        parts = read_package(self.ws / "p.pptx")
        parts["custom/keep.bin"] = b"keep"
        write_package(self.ws / "p.pptx", parts)
        operations = [
            {"op": "set_slide", "slide": 1, "title": "改标题", "bullets": ["新要点"]},
            {"op": "replace_text", "old": "甲", "new": "丙"},
            {"op": "add_slide", "title": "新增", "bullets": ["x"], "after": 1},
            {"op": "move_slide", "slide": 4, "to": 1},
            {"op": "delete_slide", "slide": 3}]
        out = self.ok(self.call(to._tool_edit_pptx, {"path": "p.pptx", "operations": operations}))
        self.assertIn("5 条操作", out)
        self.assertIn("文本替换 1 处", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "p.pptx"}, "read"))
        for fragment in ("PPTX: p.pptx（3 张幻灯片）", "标题: 第三页", "标题: 改标题",
                         "- 新要点", "标题: 第二页", "- 丙"):
            self.assertIn(fragment, text)
        self.assertNotIn("新增", text)
        self.assertEqual(read_package(self.ws / "p.pptx").get("custom/keep.bin"), b"keep")
        self.assert_xml_parts(self.ws / "p.pptx")

    def test_slide_ranges_and_delete_last_error(self):
        self.create_pptx("r.pptx", [{"title": "一", "bullets": ["a"]},
                                    {"title": "二", "bullets": ["b"]}])
        text = self.ok(self.call(to._tool_read_document, {"path": "r.pptx", "slides": "2"}, "read"))
        self.assertIn("标题: 二", text)
        self.assertNotIn("标题: 一", text)
        self.create_pptx("one.pptx", [{"title": "唯一"}])
        self.bad(self.call(to._tool_edit_pptx, {
            "path": "one.pptx", "operations": [{"op": "delete_slide", "slide": 1}]}), "至少保留一张")
        self.bad(self.call(to._tool_edit_pptx, {
            "path": "one.pptx", "operations": [{"op": "set_slide", "slide": 2, "title": "x"}]}), "不存在")


class ReadDocumentTest(OfficeCase):
    def test_ranges_for_all_formats(self):
        self.create_docx("r.docx", "# 标题\n\n段落一\n\n| A |\n|---|\n| 1 |\n\n段落二\n")
        text = self.ok(self.call(to._tool_read_document, {
            "path": "r.docx", "paragraphs": "1-1", "tables": "1"}, "read"))
        self.assertIn("[标题 1 1] 标题", text)
        self.assertIn("| A |", text)
        self.assertNotIn("段落一", text)
        self.assertNotIn("段落二", text)
        self.create_pptx("r.pptx", [{"title": "一"}, {"title": "二"}])
        text = self.ok(self.call(to._tool_read_document, {"path": "r.pptx", "slides": "2"}, "read"))
        self.assertIn("标题: 二", text)
        self.assertNotIn("标题: 一", text)
        self.seed("m.pdf", office_pdf_write.text_to_pdf("\n".join(f"line-{i}" for i in range(120))))
        text = self.ok(self.call(to._tool_read_document, {"path": "m.pdf", "pages": "2"}, "read"))
        self.assertIn("共 3 页；已读取 1 页", text)
        self.assertIn("[第 2 页]", text)
        self.assertNotIn("line-0", text)
        self.bad(self.call(to._tool_read_document, {"path": "m.pdf", "pages": "9"}, "read"), "超出范围")

    def test_errors_and_outside_path(self):
        self.seed("old.doc", b"\xd0\xcf\x11\xe0")
        self.seed("old.xls", b"\xd0\xcf\x11\xe0")
        self.bad(self.call(to._tool_read_document, {"path": "old.doc"}, "read"), "旧版")
        self.bad(self.call(to._tool_read_document, {"path": "old.xls"}, "read"), "旧版")
        self.seed("bad.docx", b"not a zip")
        self.bad(self.call(to._tool_read_document, {"path": "bad.docx"}, "read"), "不是有效的 OOXML")
        self.seed("bad.pdf", b"%PDF-1.4\nbroken")
        self.bad(self.call(to._tool_read_document, {"path": "bad.pdf"}, "read"), "PDF")
        self.seed("empty.pptx", b"")
        self.bad(self.call(to._tool_read_document, {"path": "empty.pptx"}, "read"), "文件为空")
        self.seed("note.txt", "文本".encode("utf-8"))
        self.bad(self.call(to._tool_read_document, {"path": "note.txt"}, "read"), "只支持")
        (self.outside / "secret.docx").write_bytes(b"x")
        self.bad(self.call(to._tool_read_document, {"path": "../outside/secret.docx"}, "read"), "路径越界")
        self.bad(self.call(to._tool_read_document, {"path": "missing.docx"}, "read"), "不存在")
        self.seed("scan.pdf", office_pdf_write.text_to_pdf("", title=""))
        self.bad(self.call(to._tool_read_document, {"path": "scan.pdf"}, "read"), "没有可提取的文本")


class ExportPdfTest(OfficeCase):
    def test_fallback_and_no_edge_office_error(self):
        self.seed("doc.md", "# 标题\n\n正文\n".encode("utf-8"))
        with mock.patch.object(tp, "EDGE_FINDER", lambda: ""):
            out = self.ok(self.call(tp._tool_export_pdf, {"source": "doc.md", "path": "fb.pdf"}))
            self.assertIn("纯文本降级", out)
            self.assertTrue((self.ws / "fb.pdf").read_bytes().startswith(b"%PDF-"))
            self.assertIn("标题", self.ok(self.call(to._tool_read_document, {"path": "fb.pdf"}, "read")))
            self.create_docx("d.docx", "段落")
            before = (self.ws / "d.docx").read_bytes()
            self.bad(self.call(tp._tool_export_pdf, {"source": "d.docx", "path": "d.pdf"}),
                     "Edge/Chromium")
            self.assertFalse((self.ws / "d.pdf").exists())
            self.assertEqual((self.ws / "d.docx").read_bytes(), before)
            (self.ws / "keep.pdf").write_bytes(b"%PDF-1.4 existing")
            self.bad(self.call(tp._tool_export_pdf, {"source": "d.docx", "path": "keep.pdf"}))
            self.assertEqual((self.ws / "keep.pdf").read_bytes(), b"%PDF-1.4 existing")

    def test_unsupported_source_and_same_path(self):
        self.seed("x.txt", b"text")
        self.bad(self.call(tp._tool_export_pdf, {"source": "x.txt", "path": "x.pdf"}), "不支持")
        self.seed("a.md", b"# t\n")
        self.bad(self.call(tp._tool_export_pdf, {"source": "a.md", "path": "a.md"}), ".pdf")
        self.bad(self.call(tp._tool_export_pdf, {"source": "a.md", "path": "missing/a.txt"}), ".pdf")

    def test_pdf_cjk_compatibility_ideographs_normalized(self):
        from core import office_pdf_read
        self.assertEqual(office_pdf_read._normalize_cjk_compat("正⽂ hello 中⽂"),
                         "正文 hello 中文")

    @unittest.skipUnless(tp._find_edge(), "当前环境没有 Edge/Chromium")
    def test_edge_markdown_and_docx_export(self):
        source = self.seed("doc.md", "# 标题\n\n正文 hello 中文\n".encode("utf-8"))
        before = source.read_bytes()
        out = self.ok(self.call(tp._tool_export_pdf, {
            "source": "doc.md", "path": "doc.pdf", "timeout_sec": 60}))
        self.assertIn("Edge headless", out)
        pdf = (self.ws / "doc.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertGreater(len(pdf), 1000)
        self.assertEqual(source.read_bytes(), before)
        text = self.ok(self.call(to._tool_read_document, {"path": "doc.pdf"}, "read"))
        self.assertIn("标题", text)
        self.assertIn("正文", text)
        self.create_docx("d.docx", "# 标题\n\n第一段 hello\n\n| 名称 | 值 |\n|---|---|\n| 苹果 | 10 |\n")
        out = self.ok(self.call(tp._tool_export_pdf, {"source": "d.docx", "path": "d.pdf"}))
        self.assertIn("Edge headless", out)
        text = self.ok(self.call(to._tool_read_document, {"path": "d.pdf"}, "read"))
        self.assertIn("第一段", text)
        self.assertIn("苹果", text)


class PdfPagesTest(OfficeCase):
    def test_merge_extract_rotate_split(self):
        p1 = self.seed("one.pdf", office_pdf_write.text_to_pdf(
            "\n".join(f"one-{i}" for i in range(120))))
        p2 = self.seed("two.pdf", office_pdf_write.text_to_pdf("two page"))
        self.assertEqual(office_pdf_ops.pdf_page_count(self.ws / "one.pdf"), 3)
        before1, before2 = p1.read_bytes(), p2.read_bytes()
        out = self.ok(self.call(tp._tool_pdf_pages, {
            "action": "extract", "path": "one.pdf", "output": "one-p2.pdf", "pages": "2"}))
        self.assertIn("共 1 页", out)
        self.assertEqual(office_pdf_ops.pdf_page_count(self.ws / "one-p2.pdf"), 1)
        self.assertIn("one-", self.ok(self.call(to._tool_read_document, {"path": "one-p2.pdf"}, "read")))
        self.ok(self.call(tp._tool_pdf_pages, {
            "action": "rotate", "path": "one.pdf", "output": "rot.pdf", "pages": "1-2", "angle": 90}))
        self.assertEqual(office_pdf_ops.pdf_page_count(self.ws / "rot.pdf"), 3)
        out = self.ok(self.call(tp._tool_pdf_pages, {
            "action": "merge", "inputs": ["one.pdf", "two.pdf"], "path": "merged.pdf"}))
        self.assertIn("共 4 页", out)
        self.ok(self.call(tp._tool_pdf_pages, {
            "action": "split", "path": "one.pdf", "output_dir": "parts", "chunks": 2}))
        self.assertEqual(office_pdf_ops.pdf_page_count(self.ws / "parts" / "one-p1-2.pdf"), 2)
        self.assertEqual(office_pdf_ops.pdf_page_count(self.ws / "parts" / "one-p3.pdf"), 1)
        self.assertEqual(p1.read_bytes(), before1)
        self.assertEqual(p2.read_bytes(), before2)

    def test_error_paths(self):
        self.seed("p.pdf", office_pdf_write.text_to_pdf("x"))
        self.seed("q.pdf", office_pdf_write.text_to_pdf("y"))
        self.bad(self.call(tp._tool_pdf_pages, {
            "action": "merge", "inputs": ["p.pdf", "q.pdf"], "path": "p.pdf"}), "不能覆盖")
        self.bad(self.call(tp._tool_pdf_pages, {
            "action": "extract", "path": "p.pdf", "output": "p.pdf", "pages": "1"}), "不能与输入相同")
        self.bad(self.call(tp._tool_pdf_pages, {
            "action": "rotate", "path": "p.pdf", "angle": 45}), "90")
        self.bad(self.call(tp._tool_pdf_pages, {
            "action": "extract", "path": "p.pdf", "output": "x.pdf", "pages": "9"}), "超出范围")
        self.bad(self.call(tp._tool_pdf_pages, {
            "action": "merge", "inputs": ["missing.pdf"], "path": "m.pdf"}), "不存在")
        self.seed("bad.pdf", b"%PDF-1.4\nbroken")
        self.bad(self.call(tp._tool_pdf_pages, {"action": "rotate", "path": "bad.pdf", "angle": 90}), "PDF")
        self.bad(self.call(tp._tool_pdf_pages, {"action": "bogus"}), "action")


class DiffDocumentTest(OfficeCase):
    def diff(self, a, b, **extra):
        return self.call(to._tool_diff_document, dict({"path": a, "other": b}, **extra), "read")

    def test_diff_all_formats(self):
        self.create_docx("a.docx", "第一段\n\n- 甲")
        self.create_docx("b.docx", "第一段\n\n- 乙")
        text = self.ok(self.diff("a.docx", "b.docx"))
        self.assertIn("新增 1 行 / 删除 1 行", text)
        self.assertIn("+[列表 2] - 乙", text)
        self.assertIn("-[列表 2] - 甲", text)
        self.assertIn("结构化文本一致", self.ok(self.diff("a.docx", "a.docx")))
        self.create_xlsx("a.xlsx", [{"name": "S", "rows": [["a", 1]]}])
        self.create_xlsx("b.xlsx", [{"name": "S", "rows": [["a", 2]]}])
        text = self.ok(self.diff("a.xlsx", "b.xlsx"))
        self.assertIn("新增 1 行 / 删除 1 行", text)
        self.assertIn("B1: 1", text)
        self.assertIn("B1: 2", text)
        self.create_pptx("a.pptx", [{"title": "一"}])
        self.create_pptx("b.pptx", [{"title": "二"}])
        self.assertIn("新增 1 行 / 删除 1 行", self.ok(self.diff("a.pptx", "b.pptx")))
        self.seed("a.pdf", office_pdf_write.text_to_pdf("甲"))
        self.seed("b.pdf", office_pdf_write.text_to_pdf("乙"))
        text = self.ok(self.diff("a.pdf", "b.pdf"))
        self.assertIn("新增 1 行 / 删除 1 行", text)
        self.assertIn("-甲", text)
        self.assertIn("+乙", text)

    def test_diff_errors(self):
        self.seed("old.doc", b"x")
        self.seed("a.pdf", office_pdf_write.text_to_pdf("x"))
        self.bad(self.diff("old.doc", "a.pdf"), "旧版")
        self.bad(self.diff("a.pdf", "missing.pdf"), "不存在")
        self.bad(self.call(to._tool_diff_document, {"path": "a.pdf"}, "read"), "两份文档")


class SnapshotAndInputTest(OfficeCase):
    def test_generated_package_essentials(self):
        self.create_docx("c.docx", "x")
        self.create_xlsx("c.xlsx", [{"name": "S", "rows": [["x"]]}])
        self.create_pptx("c.pptx", [{"title": "t"}])
        for name in ("c.docx", "c.xlsx", "c.pptx"):
            core = read_package(self.ws / name)["docProps/core.xml"].decode("utf-8")
            self.assertIn("dcterms:created", core)
            self.assertNotIn("ns2:created", core)
        parts = read_package(self.ws / "c.pptx")
        self.assertIn(b"cSldViewPr", parts["ppt/viewProps.xml"])
        layout = parts["ppt/slideLayouts/slideLayout1.xml"].decode("utf-8")
        self.assertIn('type="obj"', layout)
        self.assertIn('<p:ph idx="1"', layout)
        self.assertIn(b"/theme", parts["ppt/_rels/presentation.xml.rels"])

    def test_snapshot_hook_before_overwrite(self):
        calls = []

        def hook(tool, targets, workspace, level, conv):
            calls.append((tool, list(targets), conv))
            return {"ok": True, "snapshots": [{"id": "cp-test"}]}

        with mock.patch.object(office_util, "SNAPSHOT_HOOK", hook), \
                mock.patch.object(tp, "EDGE_FINDER", lambda: ""):
            self.ok(self.call(to._tool_create_docx, {"path": "s.docx", "content": "一", "_conv": "c1"}))
            out = self.ok(self.call(to._tool_create_docx, {"path": "s.docx", "content": "二", "_conv": "c1"}))
            self.assertIn("覆盖前已快照：cp-test", out)
            self.ok(self.call(to._tool_edit_docx, {
                "path": "s.docx", "replace": {"二": "三"}, "output": "s2.docx", "_conv": "c1"}))
            self.ok(self.call(to._tool_edit_docx, {
                "path": "s2.docx", "replace": {"三": "四"}, "_conv": "c1"}))
            self.seed("m.md", b"# t\n")
            self.ok(self.call(tp._tool_export_pdf, {
                "source": "m.md", "path": "m.pdf", "_conv": "c1"}))
            self.ok(self.call(tp._tool_export_pdf, {
                "source": "m.md", "path": "m.pdf", "_conv": "c1"}))
            self.ok(self.call(tp._tool_pdf_pages, {
                "action": "rotate", "path": "m.pdf", "angle": 90, "_conv": "c1"}))
        self.assertIn(("create_docx", ["s.docx"], "c1"), calls)
        self.assertIn(("edit_docx", ["s2.docx"], "c1"), calls)
        self.assertIn(("export_pdf", ["m.pdf"], "c1"), calls)
        self.assertIn(("pdf_pages", ["m.pdf"], "c1"), calls)

    def test_invalid_inputs_and_overwrite_refusal(self):
        self.bad(self.call(to._tool_create_xlsx, {
            "path": "x.xlsx", "sheets": [{"name": "S", "rows": [[1]], "chart": {"type": "bar"}}]}),
            "不支持图表")
        self.bad(self.call(to._tool_create_pptx, {
            "path": "x.pptx", "slides": [{"title": "t", "chart": {"type": "bar"}}]}), "不支持图表")
        self.bad(self.call(to._tool_create_docx, {
            "path": "x.docx", "blocks": [{"type": "未知块"}]}), "不支持")
        self.bad(self.call(to._tool_create_xlsx, {
            "path": "x.xlsx", "sheets": [{"name": "a/b", "rows": [[1]]}]}), "工作表名")
        self.bad(self.call(to._tool_create_xlsx, {
            "path": "x.xlsx", "sheets": [{"name": "S1", "rows": [[1]]}, {"name": "S1", "rows": [[2]]}]}),
            "重复")
        self.create_docx("a.docx", "一")
        self.bad(self.call(to._tool_create_docx, {
            "path": "a.docx", "content": "二", "overwrite": False}), "overwrite=false")
        self.bad(self.call(to._tool_create_docx, {"path": "bad.txt", "content": "x"}), ".docx")
        self.bad(self.call(to._tool_edit_xlsx, {"path": "a.docx", "set": []}), "edit_xlsx")

    def test_size_and_path_guards(self):
        self.bad(self.call(to._tool_read_document, {"path": ""}, "read"), "缺少")
        self.bad(self.call(to._tool_create_docx, {"path": "../outside/a.docx", "content": "x"}),
                 "路径越界")
        big = self.ws / "big.pdf"
        with big.open("wb") as handle:
            handle.truncate(21 * 1024 * 1024)
        self.bad(self.call(to._tool_read_document, {"path": "big.pdf"}, "read"), "太大")


if __name__ == "__main__":
    unittest.main()
