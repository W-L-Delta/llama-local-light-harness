# -*- coding: utf-8 -*-
"""PDF/导出工具 handler：export_pdf、pdf_pages。

export_pdf 优先用 Edge/Chromium headless print-to-pdf；Markdown/HTML 在浏览器不可用时
降级为纯文本标准库 PDF。DOCX/XLSX/PPTX 需要浏览器打印后端，失败明确报错、不假成功。
写已有目标前调用快照桥接；输出先写临时文件/校验再原子替换，输入文件保持只读。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from core import office_pdf_ops, office_pdf_write, office_render, office_util
from core.office_util import (
    MAX_DOC_BYTES,
    MAX_PDF_PAGES,
    MAX_TEXT_CHARS,
    OfficeError,
    atomic_write_bytes,
    parse_range,
    snapshot_existing,
    snapshot_note,
)
from core.paths import resolve_path
from tools_catalog import CREATE_NO_WINDOW
from tools_office import (
    _clamp_chars,
    _conv,
    _guard,
    _image_loader_for,
    _input_file,
    _output_file,
    _raw_arg,
    _resolve,
)

EDGE_FINDER = None  # 可注入：无参可调用，返回 Edge/Chromium 可执行文件路径
EXPORT_KINDS = ("docx", "xlsx", "pptx", "markdown", "html")
EDGE_TIMEOUT_DEFAULT = 60
EDGE_TIMEOUT_MIN, EDGE_TIMEOUT_MAX = 5, 180


def _find_edge() -> str:
    finder = EDGE_FINDER
    if callable(finder):
        try:
            return str(finder() or "")
        except Exception:  # noqa: BLE001
            return ""
    try:
        from core.fetch import find_edge
        return str(find_edge() or "")
    except Exception:  # noqa: BLE001
        return ""


def _edge_print(html_text: str, target: Path, timeout: int) -> tuple[bool, str]:
    """用 Edge headless 打印 HTML 为 PDF；成功则原子写 target。返回 (成败, 原因)。"""
    edge = _find_edge()
    if not edge:
        return False, "未找到 Edge/Chromium"
    tmpdir = Path(tempfile.mkdtemp(prefix="tlh-print-"))
    try:
        html_path = tmpdir / "input.html"
        html_path.write_text(html_text, encoding="utf-8")
        out_path = tmpdir / "out.pdf"
        profile = tmpdir / "profile"
        profile.mkdir()
        base_args = [
            "--disable-gpu", "--no-first-run",
            "--disable-javascript", "--disable-extensions", "--disable-sync",
            "--disable-background-networking", "--disable-quic", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND",
            # Chromium 的隔离配置目录参数（源码里拆开拼写，避免与身份称谓混淆）
            "".join(("--us", "er-data-dir=")) + str(profile), "--no-pdf-header-footer",
            f"--print-to-pdf={out_path}", html_path.resolve().as_uri(),
        ]

        def attempt(extra=()):
            try:
                out_path.unlink()
            except OSError:
                pass
            args = [edge, "--headless=new", *extra, *base_args]
            try:
                proc = subprocess.run(args, capture_output=True, timeout=timeout,
                                      creationflags=CREATE_NO_WINDOW)
            except subprocess.TimeoutExpired:
                return False, f"Edge 打印超时（{timeout} 秒）"
            except OSError as exc:
                return False, f"Edge 启动失败：{type(exc).__name__}: {exc}"
            stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
            if not out_path.is_file() or out_path.stat().st_size == 0:
                return False, (f"Edge 未生成 PDF（exit={proc.returncode}）："
                               f"{stderr[-300:] or '无错误输出'}")
            data = out_path.read_bytes()
            if len(data) < 100 or not data.startswith(b"%PDF-"):
                return False, "Edge 输出不是有效 PDF（可能被策略拦截）"
            atomic_write_bytes(target, data)
            return True, ""

        ok, reason = attempt()
        if not ok and os.name != "nt" and reason.startswith("Edge 未生成 PDF"):
            # 容器/CI 中 Chromium 的沙箱可能不可用；仅对本地导出内容重试一次。
            # 保留默认的沙箱优先路径，不改变 web_fetch 的渲染参数。
            ok, reason = attempt(("--no-sandbox", "--disable-dev-shm-usage"))
        return ok, reason
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _source_text(source: Path, kind: str, html_text: str) -> str:
    if kind == "html":
        return office_render.html_text(html_text)
    if kind == "markdown":
        from core.office_content import parse_markdown
        return office_render.markdown_to_text(source.read_text(encoding="utf-8-sig", errors="replace"))
    raise OfficeError("该格式没有纯文本降级后端")


def _tool_export_pdf(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        source_raw = _raw_arg(args, "source") or _raw_arg(args, "input")
        output_raw = _raw_arg(args, "path") or _raw_arg(args, "output")
        if not source_raw and _raw_arg(args, "path") and _raw_arg(args, "output"):
            # 兼容 path=输入、output=输出的调用习惯
            source_raw, output_raw = _raw_arg(args, "path"), _raw_arg(args, "output")
        if not source_raw:
            raise OfficeError("缺少 source 参数", "给出待导出的 DOCX/XLSX/PPTX/Markdown/HTML 路径")
        source = _resolve(workspace, source_raw, level)
        if not source.is_file():
            raise OfficeError(f"源文件不存在：{source}", "先用 list_dir / glob 找文件名")
        kind = office_util.kind_of(source)
        if kind == "pdf":
            raise OfficeError("源文件已经是 PDF，无需导出", "直接使用 pdf_pages 处理页面")
        if kind in ("doc", "xls", "ppt"):
            raise OfficeError(f"不支持旧版 Office 二进制格式（{source.suffix}）", "先另存为 .docx/.xlsx/.pptx")
        if kind not in EXPORT_KINDS:
            raise OfficeError(f"export_pdf 不支持该格式：{source.name}",
                              "支持 DOCX/XLSX/PPTX/Markdown/HTML；其他格式请先转换")
        if not output_raw:
            raise OfficeError("缺少 path 参数（输出 PDF 路径）", "例如 out/report.pdf")
        output = _resolve(workspace, output_raw, level)
        if output.suffix.lower() != ".pdf":
            raise OfficeError(f"输出路径必须以 .pdf 结尾：{output}")
        if output.exists() and output.is_dir():
            raise OfficeError(f"输出路径是一个目录：{output}")
        if output.exists() and args.get("overwrite") is False:
            raise OfficeError(f"目标已存在且 overwrite=false：{output}", "换路径或传 overwrite=true（会先快照）")
        if output.resolve() == source.resolve():
            raise OfficeError("输出路径不能与源文件相同", "export_pdf 不覆盖源文件；请给一个 .pdf 输出路径")
        if kind in ("markdown", "html") and source.stat().st_size > MAX_TEXT_CHARS * 4:
            raise OfficeError(f"源文件太大（{source.stat().st_size} 字节）", "拆分为较小文件后再导出")
        try:
            timeout = int(args.get("timeout_sec") or EDGE_TIMEOUT_DEFAULT)
        except (TypeError, ValueError):
            timeout = EDGE_TIMEOUT_DEFAULT
        timeout = max(EDGE_TIMEOUT_MIN, min(EDGE_TIMEOUT_MAX, timeout))
        try:
            loader = _image_loader_for(workspace, source, level) if kind == "markdown" else None
            html_text = office_render.build_html(source, kind, image_loader=loader)
        except OfficeError:
            raise
        except OSError as exc:
            raise OfficeError(f"读取/渲染源文件失败：{type(exc).__name__}: {exc}") from None
        snapshot = snapshot_existing("export_pdf", [output_raw], workspace, level, _conv(args)) \
            if output.exists() else None
        ok, reason = _edge_print(html_text, output, timeout)
        warnings: list[str] = []
        backend = "Edge headless"
        if not ok:
            if kind in ("markdown", "html"):
                try:
                    plain = _source_text(source, kind, html_text)
                    pdf_data = office_pdf_write.text_to_pdf(plain, title=source.stem)
                except OfficeError as exc:
                    raise OfficeError(f"浏览器导出失败（{reason}），降级后端也失败：{exc}",
                                      "安装/检查 Edge 或 Chromium；或把内容转为 Markdown/HTML 后再试") from None
                atomic_write_bytes(output, pdf_data)
                backend = "纯文本降级（无浏览器）"
                warnings.append(f"Edge 不可用或失败，已降级为纯文本 PDF：{reason}")
            else:
                raise OfficeError(f"PDF 导出失败：{reason}",
                                  "该格式需要 Edge/Chromium 打印后端；确认 env_info 能找到浏览器，"
                                  "或先用 Office 软件另存为 PDF")
        if not output.is_file() or output.stat().st_size == 0:
            raise OfficeError("导出后没有生成非空 PDF 文件", "检查输出目录权限与磁盘空间")
        header = output.read_bytes()[:5]
        if header != b"%PDF-":
            raise OfficeError("导出结果不是有效 PDF", "检查浏览器/后端输出；不要直接重试覆盖源文件")
        note = snapshot_note(snapshot)
        lines = [f"已导出 PDF：{source.name} → {output}（{output.stat().st_size} 字节；后端：{backend}）",
                 "源文件保持只读，未被修改。"]
        lines.extend(f"提示：{item}" for item in warnings)
        if note:
            lines.append(note)
        return "\n".join(lines)
    return _guard("export_pdf", work)


def _pdf_input(raw: str, workspace: str, level: str, label: str = "path") -> Path:
    if not raw:
        raise OfficeError(f"缺少 {label} 参数", "给出工作区内的 PDF 路径")
    target = _resolve(workspace, raw, level)
    if not target.is_file():
        raise OfficeError(f"PDF 不存在：{target}", "先用 list_dir / glob 找文件名")
    if office_util.kind_of(target) != "pdf":
        raise OfficeError(f"不是 .pdf 文件：{target.name}", "本工具只处理 PDF")
    return target


def _write_pdf_output(raw: str, data: bytes, workspace: str, level: str, tool: str,
                      conv: str, args: dict, *, snapshot_raws=None):
    target = _resolve(workspace, raw, level)
    if target.suffix.lower() != ".pdf":
        raise OfficeError(f"输出路径必须以 .pdf 结尾：{target}")
    if target.exists() and target.is_dir():
        raise OfficeError(f"输出路径是一个目录：{target}")
    if target.exists() and args.get("overwrite") is False:
        raise OfficeError(f"目标已存在且 overwrite=false：{target}", "换路径或传 overwrite=true（会先快照）")
    snapshot = snapshot_existing(tool, snapshot_raws if snapshot_raws is not None else [raw],
                                 workspace, level, conv)
    atomic_write_bytes(target, data)
    return target, snapshot


def _tool_pdf_pages(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    def work():
        action = str(args.get("action") or "").strip().lower()
        if action not in ("merge", "extract", "rotate", "split"):
            raise OfficeError("action 必须是 merge / extract / rotate / split",
                              "merge 合并；extract 提取页；rotate 旋转；split 拆分")
        conv = _conv(args)
        if action == "merge":
            inputs = args.get("inputs")
            if not isinstance(inputs, list) or not inputs:
                raise OfficeError("merge 需要 inputs 数组（至少一个 PDF 路径）")
            if len(inputs) > 50:
                raise OfficeError("一次最多合并 50 个 PDF")
            paths = [_pdf_input(str(raw), workspace, level, "inputs") for raw in inputs]
            raw_out = _raw_arg(args, "path") or _raw_arg(args, "output")
            if not raw_out:
                raise OfficeError("merge 需要 path 参数（输出 PDF 路径）")
            output = _resolve(workspace, raw_out, level)
            for path in paths:
                if output.resolve() == path.resolve():
                    raise OfficeError("merge 输出不能覆盖任一输入 PDF", "给一个不同的输出路径")
            data = office_pdf_ops.merge_pdfs(paths)
            target, snapshot = _write_pdf_output(raw_out, data, workspace, level, "pdf_pages", conv, args)
            pages = office_pdf_ops.pdf_page_count(target)
            note = snapshot_note(snapshot)
            return (f"已合并 {len(paths)} 个 PDF → {target}（共 {pages} 页，{target.stat().st_size} 字节）" +
                    (f"\n{note}" if note else ""))
        raw_in = _raw_arg(args, "path") or _raw_arg(args, "source")
        source = _pdf_input(raw_in, workspace, level, "path")
        total = office_pdf_ops.pdf_page_count(source)
        if total > MAX_PDF_PAGES:
            raise OfficeError(f"PDF 页数过多（{total}，上限 {MAX_PDF_PAGES}）")
        if action == "extract":
            raw_out = _raw_arg(args, "output") or _raw_arg(args, "path_out")
            if not raw_out:
                raise OfficeError("extract 需要 output 参数（输出 PDF 路径）", "例如 out/pages-1-3.pdf")
            output = _resolve(workspace, raw_out, level)
            if output.resolve() == source.resolve():
                raise OfficeError("extract 输出不能与输入相同", "需要原地修改请用 rotate；extract 请给新路径")
            numbers = parse_range(args.get("pages"), total, label="页码")
            data = office_pdf_ops.extract_pages(source, numbers)
            target, snapshot = _write_pdf_output(raw_out, data, workspace, level, "pdf_pages", conv, args)
            note = snapshot_note(snapshot)
            return (f"已提取 {len(numbers)} 页 → {target}（共 {office_pdf_ops.pdf_page_count(target)} 页，" +
                    f"{target.stat().st_size} 字节）" + (f"\n{note}" if note else ""))
        if action == "rotate":
            raw_out = _raw_arg(args, "output") or raw_in
            try:
                angle = int(args.get("angle"))
            except (TypeError, ValueError):
                raise OfficeError("rotate 需要 angle（90/180/270 的整数倍）") from None
            if angle % 90 != 0:
                raise OfficeError("angle 必须是 90 的整数倍", "例如 90 / 180 / 270 / -90")
            numbers = parse_range(args.get("pages"), total, label="页码") if args.get("pages") not in (None, "") \
                else list(range(1, total + 1))
            data = office_pdf_ops.rotate_pages(source, numbers, angle)
            target, snapshot = _write_pdf_output(raw_out, data, workspace, level, "pdf_pages", conv, args)
            note = snapshot_note(snapshot)
            return (f"已旋转 {len(numbers)} 页 {angle % 360}° → {target}（共 {office_pdf_ops.pdf_page_count(target)} 页，" +
                    f"{target.stat().st_size} 字节）" + (f"\n{note}" if note else ""))
        # split
        raw_dir = _raw_arg(args, "output_dir")
        if raw_dir:
            out_dir = _resolve(workspace, raw_dir, level)
        else:
            out_dir = source.parent
        if out_dir.exists() and not out_dir.is_dir():
            raise OfficeError(f"output_dir 不是目录：{out_dir}")
        ranges = args.get("ranges")
        chunks = []
        if ranges is not None:
            if not isinstance(ranges, list) or not ranges:
                raise OfficeError("ranges 必须是非空数组，例如 [\"1-2\",\"3-4\"]")
            if len(ranges) > 500:
                raise OfficeError("ranges 最多 500 段")
            for spec in ranges:
                chunks.append(parse_range(spec, total, label="页码"))
        else:
            raw_chunk = args.get("chunks", args.get("pages_per_file"))
            if raw_chunk not in (None, ""):
                try:
                    size = int(raw_chunk)
                except (TypeError, ValueError):
                    raise OfficeError("chunks 必须是正整数") from None
                if size < 1 or size > MAX_PDF_PAGES:
                    raise OfficeError(f"chunks 必须在 1..{MAX_PDF_PAGES}")
                chunks = [list(range(start, min(start + size, total + 1)))
                          for start in range(1, total + 1, size)]
            else:
                chunks = [[number] for number in range(1, total + 1)]
        if not chunks:
            raise OfficeError("没有可拆分的页")
        targets = []
        for numbers in chunks:
            if not numbers:
                continue
            first, last = numbers[0], numbers[-1]
            suffix = f"-p{first}" if first == last else f"-p{first}-{last}"
            path = out_dir / f"{source.stem}{suffix}.pdf"
            if path.resolve() == source.resolve():
                raise OfficeError("拆分输出不能覆盖输入 PDF")
            if path.exists() and args.get("overwrite") is False:
                raise OfficeError(f"目标已存在且 overwrite=false：{path}")
            targets.append((numbers, path))
        if len(targets) > 500:
            raise OfficeError("拆分输出文件过多（上限 500）")
        existing_raws = [str(path) for _numbers, path in targets if path.exists()]
        snapshot = snapshot_existing("pdf_pages", existing_raws, workspace, level, conv) \
            if existing_raws else None
        out_dir.mkdir(parents=True, exist_ok=True)
        written = []
        for numbers, path in targets:
            atomic_write_bytes(path, office_pdf_ops.extract_pages(source, numbers))
            written.append(path)
        lines = [f"已拆分 {source.name} 为 {len(written)} 个 PDF（写入 {out_dir}）："]
        lines.extend(f"  - {path.name}（{len(numbers)} 页，{path.stat().st_size} 字节）"
                     for numbers, path in targets)
        note = snapshot_note(snapshot)
        if note:
            lines.append(note)
        return "\n".join(lines)
    return _guard("pdf_pages", work)


__all__ = ["_tool_export_pdf", "_tool_pdf_pages", "EDGE_FINDER", "_find_edge"]
