# -*- coding: utf-8 -*-
"""Office 文档工具 handler：read_document / create_* / edit_* / diff_document。

签名与现有工具一致：``(args, workspace, level, web_ok=None)``；返回 str（成功输出，
由 tools.run 统一裁剪）或 ``_err(...)`` dict。本模块只新建实现，接线由门面完成。
写已有目标前调用 core.office_util.snapshot_existing（桥接 core.checkpoints.snapshot_before）。
"""
from __future__ import annotations

import difflib
from pathlib import Path

from core import office_docx, office_pdf_read, office_pptx, office_xlsx, office_util
from core.office_content import normalize_blocks, parse_markdown
from core.office_ooxml import write_package
from core.office_util import (
    MAX_IMAGE_BYTES,
    MAX_TEXT_CHARS,
    OfficeError,
    snapshot_existing,
    snapshot_note,
)
from core.paths import resolve_path
from tools_catalog import LEVELS, level_of
from tools_common import _err

READ_DOCUMENT_KINDS = ("pdf", "docx", "xlsx", "pptx")
DEFAULT_MAX_CHARS = 8000
MAX_CHARS_LIMIT = 12000


def _resolve(workspace: str, rel: str, level: str) -> Path:
    return resolve_path(workspace or ".", rel, allow_outside=level_of(level) >= LEVELS["full"])


def _raw_arg(args: dict, key: str) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()


def _input_file(args: dict, key: str, workspace: str, level: str) -> tuple[str, Path]:
    raw = _raw_arg(args, key)
    if not raw:
        raise OfficeError(f"缺少 {key} 参数", "给出工作区内的文档路径，例如 docs/report.docx")
    target = _resolve(workspace, raw, level)
    if not target.is_file():
        raise OfficeError(f"文件不存在：{target}", "先用 list_dir / glob 找文件名，或去掉路径里最后的文件名再试")
    return raw, target


def _output_file(args: dict, key: str, workspace: str, level: str, suffix: str,
                 tool: str, default_raw: str = "") -> tuple[str, Path]:
    raw = _raw_arg(args, key) or default_raw
    if not raw:
        raise OfficeError(f"缺少 {key} 参数", f"给出工作区内的输出路径，例如 out.{suffix}")
    target = _resolve(workspace, raw, level)
    if target.exists() and target.is_dir():
        raise OfficeError(f"输出路径是一个目录：{target}", f"把 {key} 改成带文件名的路径，扩展名 .{suffix}")
    if target.suffix.lower() != "." + suffix:
        raise OfficeError(f"输出路径必须以 .{suffix} 结尾：{target}", f"例如把路径改成 out.{suffix}")
    if target.exists() and args.get("overwrite") is False:
        raise OfficeError(f"目标已存在且 overwrite=false：{target}", "换一个输出路径，或显式传 overwrite=true（会先快照）")
    return raw, target


def _clamp_chars(raw, default: int = DEFAULT_MAX_CHARS) -> int:
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(200, min(MAX_CHARS_LIMIT, value))


def _conv(args: dict) -> str:
    return str(args.get("_conv") or "").strip()


def _image_loader_for(workspace: str, target: Path, level: str):
    """返回 loader(block) -> (bytes, name)：相对路径先按目标文档所在目录解析，再按工作区根。"""
    def load(block):
        raw = str(block.get("path") or "").strip()
        if not raw:
            raise OfficeError("图片块缺少 path")
        path = Path(raw)
        if path.is_absolute() or raw.startswith("~"):
            candidate = _resolve(workspace, raw, level)
        else:
            candidate = _resolve(str(target.parent), raw, level)
            if not candidate.is_file():
                alternative = _resolve(workspace, raw, level)
                if alternative.is_file():
                    candidate = alternative
        if not candidate.is_file():
            raise OfficeError(f"图片文件不存在：{raw}", "图片路径可相对输出文档所在目录或工作区根目录")
        size = candidate.stat().st_size
        if size > MAX_IMAGE_BYTES:
            raise OfficeError(f"图片太大（{size} 字节，上限 {MAX_IMAGE_BYTES}）",
                              "压缩图片，或缩小尺寸后再嵌入")
        return candidate.read_bytes(), candidate.name
    return load


def _guard(tool: str, fn):
    try:
        return fn()
    except OfficeError as exc:
        return _err(tool, str(exc), exc.hint)
    except PermissionError as exc:
        return _err(tool, str(exc), "路径越界：工作区外的路径需要 full 权限，或改用工作区内的相对路径")
    except OSError as exc:
        return _err(tool, f"文件操作失败：{type(exc).__name__}: {exc}",
                    "确认文件没有被其他程序独占打开，且磁盘空间足够")
    except Exception as exc:  # noqa: BLE001 - handler 边界统一转可读错误
        return _err(tool, f"{tool} 失败：{type(exc).__name__}: {exc}",
                    "检查参数类型与文件格式后重试；仍失败请报告错误信息")


def _format_unknown(kind: str) -> str:
    return kind or "无扩展名"


def _tool_read_document(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        _raw, target = _input_file(args, "path", workspace, level)
        kind = office_util.kind_of(target)
        if kind in ("doc", "xls", "ppt"):
            raise OfficeError(f"不支持旧版 Office 二进制格式（{target.suffix}）：{target.name}",
                              "请先用 Word/Excel/PowerPoint 另存为 .docx/.xlsx/.pptx，再调用本工具")
        if kind not in READ_DOCUMENT_KINDS:
            raise OfficeError(f"read_document 只支持 PDF/DOCX/XLSX/PPTX，当前是：{_format_unknown(kind)}",
                              "文本文件用 read_file；旧 .doc/.xls/.ppt 先另存为新格式")
        if kind == "pdf":
            header, lines = office_pdf_read.read_pdf(target, pages=args.get("pages", args.get("page")))
        elif kind == "docx":
            header, lines = office_docx.read_docx(
                target, paragraphs=args.get("paragraphs", args.get("paragraph")),
                tables=args.get("tables", args.get("table")))
        elif kind == "xlsx":
            header, lines = office_xlsx.read_xlsx(target,
                                                  sheets=args.get("sheets", args.get("sheet")),
                                                  cell_range=args.get("range") or args.get("cell_range"))
        else:
            header, lines = office_pptx.read_pptx(target, slides=args.get("slides", args.get("slide")))
        text = header + "\n" + ("\n".join(lines) if lines else "（空文档）")
        max_chars = _clamp_chars(args.get("max_chars"))
        if len(text) > max_chars:
            text = (text[:max_chars] +
                    f"\n…（已截断，共 {len(text)} 字符；用 pages/slides/sheets/paragraphs/tables/range "
                    "缩小范围，或调大 max_chars）")
        return text
    return _guard("read_document", work)


def _tool_create_docx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        raw, target = _output_file(args, "path", workspace, level, "docx", "create_docx")
        blocks = []
        content = args.get("content")
        if content is None:
            content = args.get("markdown")
        if content not in (None, ""):
            if not isinstance(content, str):
                raise OfficeError("content 必须是 Markdown 字符串", "或用 blocks 传结构化内容块")
            if len(content) > MAX_TEXT_CHARS:
                raise OfficeError(f"Markdown 内容过长（{len(content)} 字符，上限 {MAX_TEXT_CHARS}）")
            blocks.extend(parse_markdown(content))
        if args.get("blocks") is not None:
            blocks.extend(normalize_blocks(args.get("blocks")))
        loader = _image_loader_for(workspace, target, level)
        parts = office_docx.build_docx(blocks, title=str(args.get("title") or ""), image_loader=loader)
        snapshot = snapshot_existing("create_docx", [raw], workspace, level, _conv(args)) \
            if target.exists() else None
        written = write_package(target, parts)
        note = snapshot_note(snapshot)
        summary = (f"已创建 DOCX：{target}（{len(blocks)} 个内容块，{target.stat().st_size if target.exists() else 0} 字节）")
        if not written:
            summary = f"DOCX 内容未变化，未重写文件：{target}"
        return summary + (f"\n{note}" if note else "")
    return _guard("create_docx", work)


def _tool_create_xlsx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        raw, target = _output_file(args, "path", workspace, level, "xlsx", "create_xlsx")
        sheets = args.get("sheets")
        csv_text = args.get("csv")
        if csv_text is not None and not isinstance(csv_text, str):
            raise OfficeError("csv 必须是 CSV 文本字符串", "也可以把 CSV 内容放进 sheets[i].csv")
        if csv_text and sheets is not None:
            raise OfficeError("csv 与 sheets 只能提供一种", "把 CSV 内容写进 sheets[i].csv，或只传其中一种")
        if csv_text and len(csv_text) > MAX_TEXT_CHARS:
            raise OfficeError(f"CSV 内容过长（{len(csv_text)} 字符，上限 {MAX_TEXT_CHARS}）")
        if args.get("charts") or any(isinstance(item, dict) and (item.get("charts") or item.get("chart"))
                                     for item in (sheets or []) if isinstance(sheets, list)):
            raise OfficeError("当前实现不支持图表（chart）写入", "先用数据表生成，图表可在 Excel 中手动插入")
        parts = office_xlsx.build_xlsx(sheets, title=str(args.get("title") or ""),
                                       csv_text=csv_text or None, csv_name=args.get("csv_name"))
        names = [item["name"] for item in office_xlsx.workbook_sheets(parts)]
        snapshot = snapshot_existing("create_xlsx", [raw], workspace, level, _conv(args)) \
            if target.exists() else None
        written = write_package(target, parts)
        note = snapshot_note(snapshot)
        summary = (f"已创建工作簿：{target}（{len(names)} 个工作表：{'、'.join(names)}；"
                   f"{target.stat().st_size if target.exists() else 0} 字节）")
        if not written:
            summary = f"工作簿内容未变化，未重写文件：{target}"
        return summary + (f"\n{note}" if note else "")
    return _guard("create_xlsx", work)


def _tool_create_pptx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        raw, target = _output_file(args, "path", workspace, level, "pptx", "create_pptx")
        slides = args.get("slides")
        if slides is None:
            raise OfficeError("缺少 slides 参数", "slides 是幻灯片数组，每项含 title/bullets/table/image")
        if not isinstance(slides, list):
            raise OfficeError("slides 必须是数组")
        loader = _image_loader_for(workspace, target, level)
        parts = office_pptx.build_pptx(slides, title=str(args.get("title") or ""),
                                       image_loader=loader)
        snapshot = snapshot_existing("create_pptx", [raw], workspace, level, _conv(args)) \
            if target.exists() else None
        written = write_package(target, parts)
        note = snapshot_note(snapshot)
        summary = (f"已创建演示文稿：{target}（{len(slides)} 张幻灯片；"
                   f"{target.stat().st_size if target.exists() else 0} 字节）")
        if not written:
            summary = f"演示文稿内容未变化，未重写文件：{target}"
        return summary + (f"\n{note}" if note else "")
    return _guard("create_pptx", work)


def _check_office_source(target: Path, kind: str, tool: str) -> None:
    if kind in ("doc", "xls", "ppt"):
        raise OfficeError(f"{tool} 不支持旧版 Office 二进制格式（{target.suffix}）",
                          "请先用 Office 另存为 .docx/.xlsx/.pptx")
    if kind not in ("docx", "xlsx", "pptx"):
        raise OfficeError(f"{tool} 只支持 .docx/.xlsx/.pptx，当前文件是：{target.name}")


def _tool_edit_docx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        _raw, target = _input_file(args, "path", workspace, level)
        kind = office_util.kind_of(target)
        _check_office_source(target, kind, "edit_docx")
        if kind != "docx":
            raise OfficeError(f"edit_docx 需要 .docx 文件，当前是：{target.name}")
        replace_ops = args.get("replace")
        if replace_ops in (None, "", []):
            replace_ops = args.get("replacements")
        if replace_ops in (None, "", []) and args.get("placeholders") in (None, {}) \
                and args.get("tables") is None:
            raise OfficeError("没有提供编辑操作", "提供 replace/placeholders 或 tables")
        dest_raw, dest = _output_file(args, "output", workspace, level, "docx", "edit_docx",
                                      default_raw=_raw)
        snapshot = snapshot_existing("edit_docx", [dest_raw], workspace, level, _conv(args)) \
            if dest.exists() else None
        result = office_docx.edit_docx(target, dest, replace=replace_ops,
                                       placeholders=args.get("placeholders"),
                                       tables=args.get("tables"),
                                       include_headers=bool(args.get("include_headers")))
        note = snapshot_note(snapshot)
        summary = (f"已编辑 DOCX：{dest}（替换 {result['replaced']} 处；表格单元格 {result['cells']} 个）")
        if not result["written"]:
            summary += "；内容未变化，未重写文件"
        return summary + (f"\n{note}" if note else "")
    return _guard("edit_docx", work)


def _tool_edit_xlsx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        _raw, target = _input_file(args, "path", workspace, level)
        kind = office_util.kind_of(target)
        _check_office_source(target, kind, "edit_xlsx")
        if kind != "xlsx":
            raise OfficeError(f"edit_xlsx 需要 .xlsx 文件，当前是：{target.name}")
        operations = []
        raw_operations = args.get("operations") if args.get("operations") is not None else args.get("ops")
        if raw_operations is not None:
            if not isinstance(raw_operations, list):
                raise OfficeError("operations 必须是数组")
            operations.extend(raw_operations)
        raw_set_value = args.get("set")
        if raw_set_value in (None, [], {}):
            raw_set_value = args.get("updates") if args.get("updates") is not None else args.get("cells")
        if raw_set_value is not None:
            raw_set = raw_set_value
            if isinstance(raw_set, dict):
                raw_set = [raw_set]
            if not isinstance(raw_set, list):
                raise OfficeError("set 必须是单元格设置对象或数组")
            for item in raw_set:
                if isinstance(item, dict):
                    operations.append(dict(item, op=item.get("op") or "set_cells"))
                else:
                    raise OfficeError("set 的每一项必须是对象")
        if not operations:
            raise OfficeError("没有提供编辑操作", "用 operations 或 set 给出单元格/行列/工作表操作")
        dest_raw, dest = _output_file(args, "output", workspace, level, "xlsx", "edit_xlsx",
                                      default_raw=_raw)
        snapshot = snapshot_existing("edit_xlsx", [dest_raw], workspace, level, _conv(args)) \
            if dest.exists() else None
        from core.office_xlsx_edit import edit_xlsx
        result = edit_xlsx(target, dest, operations)
        note = snapshot_note(snapshot)
        summary = f"已编辑 XLSX：{dest}（{result['operations']} 条操作）"
        if not result["written"]:
            summary += "；内容未变化，未重写文件"
        warnings = result.get("warnings") or []
        if warnings:
            summary += "\n" + "\n".join(f"提示：{item}" for item in warnings)
        return summary + (f"\n{note}" if note else "")
    return _guard("edit_xlsx", work)


def _tool_edit_pptx(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        _raw, target = _input_file(args, "path", workspace, level)
        kind = office_util.kind_of(target)
        _check_office_source(target, kind, "edit_pptx")
        if kind != "pptx":
            raise OfficeError(f"edit_pptx 需要 .pptx 文件，当前是：{target.name}")
        operations = args.get("operations") if args.get("operations") is not None else args.get("ops")
        if not isinstance(operations, list) or not operations:
            raise OfficeError("没有提供编辑操作", "operations 形如 [{\"op\":\"set_slide\",\"slide\":1,\"title\":\"...\"}]")
        dest_raw, dest = _output_file(args, "output", workspace, level, "pptx", "edit_pptx",
                                      default_raw=_raw)
        snapshot = snapshot_existing("edit_pptx", [dest_raw], workspace, level, _conv(args)) \
            if dest.exists() else None
        from core.office_pptx_edit import edit_pptx
        loader = _image_loader_for(workspace, dest, level)
        result = edit_pptx(target, dest, operations, image_loader=loader)
        note = snapshot_note(snapshot)
        summary = (f"已编辑 PPTX：{dest}（{result['operations']} 条操作，"
                   f"文本替换 {result['replaced']} 处，共 {result['slides']} 张幻灯片）")
        if not result["written"]:
            summary += "；内容未变化，未重写文件"
        return summary + (f"\n{note}" if note else "")
    return _guard("edit_pptx", work)


def _structured_lines(path: Path, kind: str) -> list[str]:
    if kind == "docx":
        return office_docx.read_docx(path)[1]
    if kind == "xlsx":
        return office_xlsx.read_xlsx(path)[1]
    if kind == "pptx":
        return office_pptx.read_pptx(path)[1]
    if kind == "pdf":
        return office_pdf_read.read_pdf(path)[1]
    if kind in ("doc", "xls", "ppt"):
        raise OfficeError(f"diff_document 不支持旧版格式（{path.suffix}）", "先另存为 .docx/.xlsx/.pptx")
    raise OfficeError(f"diff_document 不支持的文件类型：{path.name}", "支持 DOCX/XLSX/PPTX/PDF")


def _tool_diff_document(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        raw_a = _raw_arg(args, "path") or _raw_arg(args, "a")
        raw_b = _raw_arg(args, "other") or _raw_arg(args, "b")
        if not raw_a or not raw_b:
            raise OfficeError("diff_document 需要两份文档：path+other（或 a+b）")
        path_a = _resolve(workspace, raw_a, level)
        path_b = _resolve(workspace, raw_b, level)
        for label, path in (("path", path_a), ("other", path_b)):
            if not path.is_file():
                raise OfficeError(f"{label} 指向的文件不存在：{path}", "先用 list_dir / glob 找文件名")
        kind_a, kind_b = office_util.kind_of(path_a), office_util.kind_of(path_b)
        lines_a = _structured_lines(path_a, kind_a)
        lines_b = _structured_lines(path_b, kind_b)
        try:
            context = int(args.get("context", 3))
        except (TypeError, ValueError):
            context = 3
        context = max(0, min(10, context))
        diff = list(difflib.unified_diff(lines_a, lines_b, fromfile=f"{path_a.name}（{kind_a}）",
                                         tofile=f"{path_b.name}（{kind_b}）", lineterm="", n=context))
        max_chars = _clamp_chars(args.get("max_chars"))
        if not diff:
            return (f"文档差异：{path_a.name} ↔ {path_b.name}（{kind_a} / {kind_b}）\n"
                    f"结构化文本一致（共 {len(lines_a)} 行）")
        added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
        removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
        header = (f"文档差异：{path_a.name} ↔ {path_b.name}（{kind_a} / {kind_b}；"
                  f"新增 {added} 行 / 删除 {removed} 行）")
        text = header + "\n" + "\n".join(diff)
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…（已截断，共 {len(text)} 字符；缩小 context 或只看部分页面）"
        return text
    return _guard("diff_document", work)


__all__ = ["_tool_read_document", "_tool_create_docx", "_tool_create_xlsx", "_tool_create_pptx",
           "_tool_edit_docx", "_tool_edit_xlsx", "_tool_edit_pptx", "_tool_diff_document",
           "_image_loader_for", "_clamp_chars", "READ_DOCUMENT_KINDS"]
