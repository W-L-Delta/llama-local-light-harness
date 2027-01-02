# -*- coding: utf-8 -*-
"""Office / PDF 10 个工具的目录数据：schema、中英文描述、kind、标签与并发属性。

本模块只提供数据，由 ``tools_catalog.py`` / ``core/tool_parallel.py`` 合并进总目录。
权限级别与审批按设计 §4/§5：读工具 read/False，写工具 write/True；写工具一律 serial，
只有只读的 read_document / diff_document 标为 parallel-read（两者无共享可变状态）。
"""
from __future__ import annotations

from core.tool_surface import MODE_OFFICE, MODE_STANDARD

OFFICE_TOOL_KINDS = {
    "read_document": "read", "diff_document": "read",
    "create_docx": "write", "create_xlsx": "write", "create_pptx": "write",
    "edit_docx": "write", "edit_xlsx": "write", "edit_pptx": "write",
    "export_pdf": "write", "pdf_pages": "write",
}

OFFICE_TOOL_PARALLEL = {
    "read_document": "parallel-read", "diff_document": "parallel-read",
    "create_docx": "serial", "create_xlsx": "serial", "create_pptx": "serial",
    "edit_docx": "serial", "edit_xlsx": "serial", "edit_pptx": "serial",
    "export_pdf": "serial", "pdf_pages": "serial",
}

# 五维用途标签：mode → 最低能力档（1..3），对齐系统重构设计 §4/§5。
OFFICE_TOOL_TAGS = {
    "read_document": {MODE_STANDARD: 2, MODE_OFFICE: 1},
    "create_docx": {MODE_OFFICE: 2},
    "create_xlsx": {MODE_OFFICE: 2},
    "create_pptx": {MODE_OFFICE: 3},
    "export_pdf": {MODE_OFFICE: 3},
    "edit_docx": {MODE_OFFICE: 3},
    "edit_xlsx": {MODE_OFFICE: 2},
    "edit_pptx": {MODE_OFFICE: 3},
    "pdf_pages": {MODE_OFFICE: 3},
    "diff_document": {MODE_OFFICE: 3},
}

_RANGE_TYPE = ["string", "integer", "array"]
_RANGE_ITEMS = {"type": "integer"}
_WRITE_OVERWRITE = {"type": "boolean", "default": True,
                    "description": "目标已存在时是否允许覆盖：默认 true（覆盖前先快照）；false = 拒绝"}


def _range(desc):
    return {"type": _RANGE_TYPE, "items": _RANGE_ITEMS, "description": desc}


def _alias(desc):
    return {"type": "string", "description": desc}


def _str_list(desc):
    return {"type": "array", "items": {"type": "string"}, "description": desc}


OFFICE_DESC_EN = {
    "read_document": (
        "Read a PDF/DOCX/XLSX/PPTX document as structured text (read-only, no approval): path selects "
        "the file; optional pages (alias page), paragraphs/tables (aliases paragraph/table), sheets/range "
        "(aliases sheet/cell_range) and slides (alias slide) narrow the output; max_chars defaults to 8000 "
        "(200..12000). Legacy .doc/.xls/.ppt, plain text and scanned/image-only PDFs (no OCR) are rejected; "
        "charts and comments are not extracted."),
    "diff_document": (
        "Compare two documents as structured text (read-only, no approval): path+other (aliases a+b) name "
        "the two files; context defaults to 3 (0..10) and max_chars to 8000 (200..12000). Supports "
        "DOCX/XLSX/PPTX/PDF; legacy .doc/.xls/.ppt are rejected; charts and comments are not compared."),
    "create_docx": (
        "Create a DOCX inside the workspace (approval required; write level; outside paths need full and "
        "ask every time): path is the .docx target; content (alias markdown) accepts a Markdown subset and "
        "blocks accepts structured blocks (heading/paragraph/list/table/image/code/title); title sets "
        "document properties; an existing target is overwritten by default after a snapshot, overwrite=false "
        "refuses. Images must be PNG/JPEG/GIF (<=8MB) relative to the output document or workspace root; "
        "charts are not supported."),
    "create_xlsx": (
        "Create an XLSX workbook inside the workspace (approval required; write level; outside paths need "
        "full and ask every time): path is the .xlsx target; sheets (array of sheet objects or a name "
        "mapping) supports name/rows/csv/header/widths/styles/cells, or pass csv text (csv_name names the "
        "sheet); title sets document properties; an existing target is overwritten by default after a "
        "snapshot, overwrite=false refuses. Formula strings such as =SUM(B2:B3) are stored; charts are "
        "rejected; no VBA/macro support."),
    "create_pptx": (
        "Create a PPTX deck inside the workspace (approval required; write level; outside paths need full "
        "and ask every time): path is the .pptx target and slides is required; each slide is an object "
        "with title/bullets/table(s)/image(s); title sets document properties; an existing target is "
        "overwritten by default after a snapshot, overwrite=false refuses. Images must be PNG/JPEG/GIF "
        "relative to the output file or workspace root; charts, notes and animations are not supported."),
    "edit_docx": (
        "Edit an existing DOCX (approval required; write level; outside paths need full and ask every "
        "time): path is the source; output defaults to path (in-place); replace (alias replacements) "
        "accepts an {old: new} object or a [{old,new,all}] list, placeholders accepts an {placeholder: "
        "text} object, tables accepts [{table,row,col|cell,text}] entries, include_headers also edits "
        "headers/footers; an existing output is overwritten by default after a snapshot, overwrite=false "
        "refuses. Unmodified package parts are preserved; charts and fields are not recalculated."),
    "edit_xlsx": (
        "Edit an existing XLSX (approval required; write level; outside paths need full and ask every "
        "time): path is the source; output defaults to path (in-place); operations (alias ops) is a list "
        "of set_cells/insert_rows/delete_rows/insert_cols/delete_cols/add_sheet/delete_sheet/rename_sheet "
        "objects and set (aliases updates/cells) is an object or list shorthand for set_cells; an existing "
        "output is overwritten by default after a snapshot, overwrite=false refuses. Formula text is kept "
        "but cell references inside formulas are not rewritten after row/column moves; charts are not "
        "supported."),
    "edit_pptx": (
        "Edit an existing PPTX (approval required; write level; outside paths need full and ask every "
        "time): path is the source; output defaults to path (in-place); operations (alias ops, required) "
        "is a list of set_slide/replace_text/add_slide/delete_slide/move_slide objects; an existing output "
        "is overwritten by default after a snapshot, overwrite=false refuses. Unmodified parts are "
        "preserved; charts and notes are not supported."),
    "export_pdf": (
        "Export a DOCX/XLSX/PPTX/Markdown/HTML file to PDF (approval required; write level; outside paths "
        "need full and ask every time): source (alias input) is the input and path (alias output) is the "
        ".pdf target; overwrite defaults to true (existing targets are snapshotted first), overwrite=false "
        "refuses; timeout_sec defaults to 60 (5..180). DOCX/XLSX/PPTX require Edge/Chromium; Markdown/HTML "
        "fall back to a plain-text PDF when the browser is unavailable; the source is never modified and "
        "legacy .doc/.xls/.ppt are rejected."),
    "pdf_pages": (
        "Manipulate PDF pages (approval required; write level; outside paths need full and ask every "
        "time): action=merge merges inputs (list) into path/output; extract copies pages from path (alias "
        "source) to output (alias path_out); rotate rotates pages of path into output or in place with "
        "angle (multiple of 90); split writes chunks/ranges (chunks alias pages_per_file) into output_dir "
        "(default: source directory). Page ranges are 1-based (\"1-3,5\" or arrays); overwrite defaults to "
        "true (each existing target is snapshotted first), overwrite=false refuses. merge/extract outputs "
        "cannot replace an input; encrypted PDFs and annotations/forms/bookmarks are not preserved; no OCR."),
}

OFFICE_TOOLS = [
    {
        "name": "read_document",
        "level": "read",
        "approval": False,
        "desc": (
            "读取工作区内的 PDF / DOCX / XLSX / PPTX 并输出结构化文本（只读，不需要批准）：用 path "
            "指定文件；可用 pages（PDF 页码范围，如 \"1-3,5\"，别名 page）、paragraphs / tables（DOCX，"
            "别名 paragraph / table）、sheets / range（XLSX 工作表名称或序号 / 单元格区域，别名 sheet / "
            "cell_range）、slides（PPTX 幻灯片范围，别名 slide）缩小输出范围；max_chars 控制返回字符上限"
            "（默认 8000，夹在 200..12000）。不支持旧版 .doc/.xls/.ppt、文本文件与扫描/图片型 PDF（不做 "
            "OCR）；图表与批注不解析，只提取文字、表格与图片标记。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文档路径（相对工作区；如 report.docx）"},
                "pages": _range("PDF 页码范围，1 起始，如 \"1-3,5\" 或 [1,3]（别名 page）"),
                "page": _alias("可选：pages 的别名"),
                "paragraphs": _range("DOCX 段落范围，1 起始（别名 paragraph）"),
                "paragraph": _alias("可选：paragraphs 的别名"),
                "tables": _range("DOCX 表格范围，1 起始（别名 table）"),
                "table": _alias("可选：tables 的别名"),
                "sheets": {"type": ["string", "integer", "array"], "items": {"type": ["string", "integer"]},
                           "description": "XLSX 工作表名称或 1 起始序号（别名 sheet；可为数组）"},
                "sheet": _alias("可选：sheets 的别名"),
                "range": {"type": "string", "description": "XLSX 单元格区域，如 A1:C10（别名 cell_range）"},
                "cell_range": _alias("可选：range 的别名"),
                "slides": _range("PPTX 幻灯片范围，1 起始（别名 slide）"),
                "slide": _alias("可选：slides 的别名"),
                "max_chars": {"type": "integer", "default": 8000, "minimum": 200, "maximum": 12000,
                              "description": "返回文本上限，默认 8000，夹在 200..12000"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "create_docx",
        "level": "write",
        "approval": True,
        "desc": (
            "在工作区内生成 DOCX（需要批准；write 档；越界需要 full 且每次确认）：path 是 .docx 目标；"
            "content（别名 markdown）传 Markdown 子集，blocks 传结构化内容块（heading / paragraph / list / "
            "table / image / code / title）；title 写文档属性；目标已存在时默认覆盖（覆盖前先快照），"
            "overwrite=false 拒绝。图片须为 PNG/JPEG/GIF（单张 ≤8MB），路径相对输出文档或工作区根；"
            "不支持图表。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "输出 .docx 路径（相对工作区）"},
                "content": {"type": "string", "description": "Markdown 内容（别名 markdown）"},
                "markdown": _alias("可选：content 的别名"),
                "blocks": {"type": "array", "items": {"type": "object"},
                           "description": "结构化块数组，每块含 type（heading/paragraph/list/table/image/code/title）及对应字段"},
                "title": {"type": "string", "description": "文档标题（写入 core 属性）"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path"],
        },
    },
    {
        "name": "create_xlsx",
        "level": "write",
        "approval": True,
        "desc": (
            "在工作区内生成 XLSX 工作簿（需要批准；write 档；越界需要 full 且每次确认）：path 是 .xlsx "
            "目标；sheets 为工作表对象数组（name / rows 二维数组 / csv 文本 / header / widths / styles / "
            "cells）或 {表名: rows} 映射，也可只传 csv 文本（csv_name 指定表名）；title 写文档属性；目标"
            "已存在时默认覆盖（覆盖前先快照），overwrite=false 拒绝。支持公式字符串（如 \"=SUM(B2:B3)\"），"
            "不支持图表（chart）写入、宏/VBA 与外部链接。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "输出 .xlsx 路径（相对工作区）"},
                "sheets": {"type": ["array", "object"],
                           "description": "工作表数组（每项含 name/rows/csv/header/widths/styles/cells）或 {表名: rows} 映射"},
                "csv": {"type": "string", "description": "整份工作簿的 CSV 文本（与 sheets 二选一）"},
                "csv_name": {"type": "string", "description": "只传 csv 时的工作表名，默认 Sheet1"},
                "title": {"type": "string", "description": "工作簿标题（写入 core 属性）"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path"],
        },
    },
    {
        "name": "create_pptx",
        "level": "write",
        "approval": True,
        "desc": (
            "在工作区内生成 PPTX 演示文稿（需要批准；write 档；越界需要 full 且每次确认）：path 是 .pptx "
            "目标；slides 必填，为幻灯片数组，每项含 title / bullets（字符串数组或 {text,level} 对象）/ "
            "table（或 tables）/ image（或 images）；title 写文档属性；目标已存在时默认覆盖（覆盖前先"
            "快照），overwrite=false 拒绝。图片须为 PNG/JPEG/GIF，路径相对输出文件或工作区根；不支持"
            "图表（chart）、备注与动画。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "输出 .pptx 路径（相对工作区）"},
                "slides": {"type": "array", "items": {"type": "object"},
                           "description": "幻灯片数组，每项含 title/bullets/table(s)/image(s)"},
                "title": {"type": "string", "description": "演示文稿标题（写入 core 属性）"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path", "slides"],
        },
    },
    {
        "name": "edit_docx",
        "level": "write",
        "approval": True,
        "desc": (
            "编辑已有 DOCX（需要批准；write 档；越界需要 full 且每次确认）：path 是源文档；output 默认与 "
            "path 相同（原地修改）；replace（别名 replacements）为 {旧文本: 新文本} 对象或 "
            "[{old,new,all}] 数组，placeholders 为 {占位符: 文本} 对象，tables 为 "
            "[{table,row,col|cell,text}] 数组，include_headers=true 同时处理页眉页脚；目标已存在时默认"
            "覆盖（覆盖前先快照），overwrite=false 拒绝。未改动的包内部件保留；图表与字段不重算。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "源 .docx 路径（相对工作区）"},
                "output": {"type": "string", "description": "输出 .docx 路径，默认与 path 相同"},
                "replace": {"type": ["object", "array"],
                            "description": "{旧文本: 新文本} 对象或 [{old,new,all}] 数组（别名 replacements）"},
                "replacements": {"type": ["object", "array"], "description": "可选：replace 的别名"},
                "placeholders": {"type": "object", "description": "{占位符: 文本} 映射（整段替换）"},
                "tables": {"type": "array", "items": {"type": "object"},
                           "description": "[{table,row,col|cell,text}]，table/row/col 均 1 起始，或用 cell 如 B2"},
                "include_headers": {"type": "boolean", "default": False,
                                    "description": "true 时同时替换页眉/页脚里的文本"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_xlsx",
        "level": "write",
        "approval": True,
        "desc": (
            "编辑已有 XLSX（需要批准；write 档；越界需要 full 且每次确认）：path 是源工作簿；output 默认"
            "与 path 相同（原地修改）；operations（别名 ops）为操作数组（set_cells / insert_rows / "
            "delete_rows / insert_cols / delete_cols / add_sheet / delete_sheet / rename_sheet），set"
            "（别名 updates / cells）为 set_cells 的对象或数组简写；目标已存在时默认覆盖（覆盖前先快照），"
            "overwrite=false 拒绝。公式文本保留，但行列移动不会改写公式里的单元格引用；不支持图表。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "源 .xlsx 路径（相对工作区）"},
                "output": {"type": "string", "description": "输出 .xlsx 路径，默认与 path 相同"},
                "operations": {"type": "array", "items": {"type": "object"},
                               "description": "操作数组，每项含 op（set_cells/insert_rows/delete_rows/insert_cols/delete_cols/add_sheet/delete_sheet/rename_sheet）及参数（别名 ops）"},
                "ops": {"type": "array", "items": {"type": "object"}, "description": "可选：operations 的别名"},
                "set": {"type": ["object", "array"],
                        "description": "set_cells 简写：{sheet,cell,value} 或数组（别名 updates / cells）"},
                "updates": {"type": ["object", "array"], "description": "可选：set 的别名"},
                "cells": {"type": ["object", "array"], "description": "可选：set 的别名"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_pptx",
        "level": "write",
        "approval": True,
        "desc": (
            "编辑已有 PPTX（需要批准；write 档；越界需要 full 且每次确认）：path 是源演示文稿；output "
            "默认与 path 相同（原地修改）；operations（别名 ops，必填）为操作数组（set_slide / "
            "replace_text / add_slide / delete_slide / move_slide）；目标已存在时默认覆盖（覆盖前先快照），"
            "overwrite=false 拒绝。未改动的部件保留；不支持图表与备注。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "源 .pptx 路径（相对工作区）"},
                "output": {"type": "string", "description": "输出 .pptx 路径，默认与 path 相同"},
                "operations": {"type": "array", "items": {"type": "object"},
                               "description": "操作数组，每项含 op（set_slide/replace_text/add_slide/delete_slide/move_slide）及参数（别名 ops）"},
                "ops": {"type": "array", "items": {"type": "object"}, "description": "可选：operations 的别名"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["path", "operations"],
        },
    },
    {
        "name": "export_pdf",
        "level": "write",
        "approval": True,
        "desc": (
            "把 DOCX / XLSX / PPTX / Markdown / HTML 导出为 PDF（需要批准；write 档；越界需要 full 且"
            "每次确认）：source（别名 input）是源文件，path（别名 output）是 .pdf 输出目标；overwrite "
            "默认 true（已存在目标覆盖前先快照），false 拒绝；timeout_sec 默认 60（5..180）。DOCX/XLSX/"
            "PPTX 需要 Edge/Chromium 打印后端；Markdown/HTML 在浏览器不可用时降级为纯文本 PDF；源文件"
            "保持只读；旧版 .doc/.xls/.ppt 与已是 PDF 的源文件被拒绝。也兼容 path=源、output=目标。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "源文件路径（相对工作区；别名 input）"},
                "input": _alias("可选：source 的别名"),
                "path": {"type": "string", "description": "输出 .pdf 路径（相对工作区；别名 output）"},
                "output": _alias("可选：path 的别名；同时给 output 和 path 且省略 source 时按 path=源、output=目标处理"),
                "overwrite": _WRITE_OVERWRITE,
                "timeout_sec": {"type": "integer", "default": 60, "minimum": 5, "maximum": 180,
                                "description": "浏览器打印超时秒，默认 60，夹在 5..180"},
            },
            "required": ["source", "path"],
        },
    },
    {
        "name": "pdf_pages",
        "level": "write",
        "approval": True,
        "desc": (
            "PDF 页面操作（需要批准；write 档；越界需要 full 且每次确认）：action=merge 把 inputs 数组"
            "合并到 path / output；extract 从 path（别名 source）提取 pages 到 output（别名 path_out）；"
            "rotate 把 path 的 pages 旋转 angle（90 的整数倍）写回 output（省略 output 则原地）；split "
            "按 ranges 或 chunks（别名 pages_per_file）拆分到 output_dir（默认源文件目录）。pages / "
            "ranges 为 1 起始范围（\"1-3,5\" 或数组）。overwrite 默认 true（拆分时对每个已存在目标逐一"
            "快照），false 拒绝；merge 输出不能覆盖任一输入，extract 输出不能与输入相同；不支持加密 PDF、"
            "不保留注释/表单/书签标签，不做 OCR。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["merge", "extract", "rotate", "split"],
                           "description": "merge 合并 / extract 提取 / rotate 旋转 / split 拆分"},
                "inputs": _str_list("merge 的输入 PDF 路径数组（至少一个，最多 50 个）"),
                "path": {"type": "string", "description": "merge 输出路径，或 extract/rotate/split 的输入 PDF（别名 source）"},
                "source": _alias("可选：提取/旋转/拆分输入 path 的别名"),
                "output": {"type": "string", "description": "extract / rotate 的输出 PDF 路径（别名 path_out；省略则仅 rotate 原地）"},
                "path_out": _alias("可选：output 的别名"),
                "pages": _range("extract / rotate 的页码范围，1 起始"),
                "angle": {"type": "integer", "description": "rotate 角度，90 的整数倍（如 90/180/270/-90）"},
                "output_dir": {"type": "string", "description": "split 输出目录，默认源文件所在目录"},
                "ranges": _str_list("split 的页码分段数组，如 [\"1-2\",\"3-4\"]（与 chunks 二选一）"),
                "chunks": {"type": "integer", "minimum": 1,
                           "description": "split 每个文件包含的页数（别名 pages_per_file）"},
                "pages_per_file": {"type": "integer", "minimum": 1, "description": "可选：chunks 的别名"},
                "overwrite": _WRITE_OVERWRITE,
            },
            "required": ["action"],
        },
    },
    {
        "name": "diff_document",
        "level": "read",
        "approval": False,
        "desc": (
            "比较两份文档的结构化文本差异（只读，不需要批准）：path + other（别名 a + b）指定两份文件；"
            "context 默认 3（0..10），max_chars 默认 8000（夹在 200..12000）。支持 DOCX / XLSX / PPTX / "
            "PDF；旧版 .doc/.xls/.ppt 被拒绝；图表与批注不参与比较。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文档 A 路径（相对工作区；别名 a）"},
                "a": _alias("可选：path 的别名"),
                "other": {"type": "string", "description": "文档 B 路径（相对工作区；别名 b）"},
                "b": _alias("可选：other 的别名"),
                "context": {"type": "integer", "default": 3, "minimum": 0, "maximum": 10,
                            "description": "diff 上下文行数，默认 3，夹在 0..10"},
                "max_chars": {"type": "integer", "default": 8000, "minimum": 200, "maximum": 12000,
                              "description": "返回文本上限，默认 8000，夹在 200..12000"},
            },
        },
    },
]

__all__ = ["OFFICE_DESC_EN", "OFFICE_TOOL_KINDS", "OFFICE_TOOL_PARALLEL", "OFFICE_TOOL_TAGS",
           "OFFICE_TOOLS"]
