# -*- coding: utf-8 -*-
"""llama.cpp LoRA 启动参数：构建/能力探测、argv 生成、extra_args 旧式参数解析与冲突检查。

本模块只做参数层的事，不读写配置、不启动服务：

* ``parse_build`` / ``build_number``：从 ``--version`` 文本或 ``/props build_info`` 解析
  构建号；运行时缩放的安全门槛 ``RUNTIME_SCALE_MIN_BUILD`` 也在这里。
* ``probe_help``：执行 ``llama-server --help`` 探测 LoRA 能力（带路径/mtime 缓存），
  探测失败或构建不支持时抛 ``LoraArgsError``，调用方必须把它暴露出来。
* ``launch_args``：按启用集合顺序生成 ``--lora-scaled`` / ``--lora`` 参数；所有启用项
  （包括 scale=0）都进入参数；无启用项返回 ``[]``。
* ``parse_extra_loras``：识别 ``extra_args`` 里的旧式 ``--lora`` / ``--lora-scaled`` /
  ``--lora-init-without-apply``，解析路径与缩放供预算/精调使用；无法识别或格式不完整
  时返回 ``errors``（调用方应提示迁移或拒绝，不能把预算当可信）。
* ``conflict_check``：结构化 LoRA 与旧式 extra_args 同时存在时的冲突判定，纯函数，
  不改写任何文本；供保存前（ops.apply）与启动器接线。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import threading
from pathlib import Path

from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW

# llama.cpp PR #30367（修复运行时改 LoRA scale 后 slot 仍复用旧权重 KV）进入 b12410；
# 运行时缩放只在 >= 该构建上允许，旧版/未知构建一律拒绝（不能只改数值假称成功）。
RUNTIME_SCALE_MIN_BUILD = 12410

LORA_FLAGS = ("--lora", "--lora-scaled", "--lora-init-without-apply")

_HELP_TIMEOUT = 20.0
_HELP_LOCK = threading.Lock()
_HELP_CACHE: dict[tuple, dict] = {}
_VERSION_RE = re.compile(r"\bb(\d+)(?:-([0-9A-Za-z]+))?\b", re.I)
_BUILD_RE = re.compile(
    r"build\s+(\d+)(?:[^)\n]*?commit\s+([0-9a-fA-F]+))?", re.I)
_VERSION_NUM_RE = re.compile(r"version\s*:\s*(\d+)", re.I)


class LoraArgsError(ValueError):
    """LoRA 参数无法安全生成/解析；消息面向操作者并可执行。"""


def parse_build(text) -> tuple[int, str] | None:
    """把版本文本 / ``/props build_info`` 解析成 ``(build, commit)``；识别不了返回 None。

    覆盖 ``b13880-abcdef``、``build 13880 (commit abcdef)``、``version: 13880`` 等写法，
    与 ``core.llama_bin._version_build`` / ``_running_build`` 的规则一致。
    """
    raw = str(text or "")
    if not raw.strip():
        return None
    m = _VERSION_RE.search(raw)
    if m:
        return int(m.group(1)), (m.group(2) or "").lower()
    m = _BUILD_RE.search(raw)
    if m:
        return int(m.group(1)), (m.group(2) or "").lower()
    m = _VERSION_NUM_RE.search(raw)
    if m:
        return int(m.group(1)), ""
    return None


def build_number(text) -> int | None:
    parsed = parse_build(text)
    return parsed[0] if parsed else None


def runtime_scale_allowed(build_text) -> bool:
    """运行中的构建是否包含缓存修复（>= b12410）；未知构建按不允许处理。"""
    number = build_number(build_text)
    return bool(number is not None and number >= RUNTIME_SCALE_MIN_BUILD)


def help_capabilities(help_text) -> dict:
    """从 ``--help`` 文本识别 LoRA 能力；只做精确 flag 匹配（避免 --lora 前缀误判）。"""
    flags = set(re.findall(r"--[a-z0-9][a-z0-9-]*", str(help_text or "")))
    return {
        "lora": "--lora" in flags,
        "lora_scaled": "--lora-scaled" in flags,
        "lora_init_without_apply": "--lora-init-without-apply" in flags,
        "any_lora": bool(flags & {"--lora", "--lora-scaled"}),
    }


def probe_help(exe, timeout: float = _HELP_TIMEOUT) -> dict:
    """执行 ``llama-server --help`` 探测构建能力；不支持 LoRA 或探测失败时抛错。

    返回 ``{"caps": {...}, "build": int|None, "text": str}``（``text`` 截断供诊断）。
    """
    path = str(exe or "").strip()
    if not path:
        raise LoraArgsError("找不到 llama-server 可执行文件，无法探测 LoRA 支持；"
                            "请检查 [llama] server_exe / bin 目录后重试")
    try:
        st = Path(path).stat()
        key = (str(Path(path).absolute()), int(st.st_mtime_ns), int(st.st_size))
    except OSError as exc:
        raise LoraArgsError(
            "找不到 llama-server 可执行文件，无法探测 LoRA 支持：%s（%s）" % (path, exc)) from exc
    with _HELP_LOCK:
        cached = _HELP_CACHE.get(key)
    if cached is not None:
        return dict(cached)
    kwargs = {"capture_output": True, "timeout": timeout}
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        done = subprocess.run([path, "--help"], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise LoraArgsError(
            "探测 llama-server --help 超时（%ss），无法确认 LoRA 支持；请稍后重试或升级 llama.cpp"
            % timeout) from exc
    except OSError as exc:
        raise LoraArgsError(
            "无法执行 llama-server --help 探测 LoRA 支持：%s（%s）" % (path, exc)) from exc
    text = decode_bytes(done.stdout or b"") + "\n" + decode_bytes(done.stderr or b"")
    caps = help_capabilities(text)
    if not caps["any_lora"]:
        raise LoraArgsError(
            "当前 llama-server 构建不支持 LoRA（--help 未找到 --lora/--lora-scaled）：%s；"
            "请升级 llama.cpp 到支持 GGUF LoRA 的构建，或取消勾选 LoRA 后重试" % path)
    out = {"caps": caps, "build": build_number(text), "text": text[:4000]}
    with _HELP_LOCK:
        if len(_HELP_CACHE) > 32:
            _HELP_CACHE.clear()
        _HELP_CACHE[key] = dict(out)
    return out


def normalize_scale(value) -> float:
    """缩放值归一到 0..2、两位小数；非法值抛 LoraArgsError。"""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise LoraArgsError("LoRA 缩放值不是数字：%r" % (value,)) from None
    if not math.isfinite(number) or number < 0.0 or number > 2.0:
        raise LoraArgsError("LoRA 缩放值必须在 0..2 之间：%r" % (value,))
    return round(number, 2)


def scale_text(value) -> str:
    """llama.cpp 接受的缩放文本：0 / 2 / 0.5 / 0.05（不带多余尾零）。"""
    number = normalize_scale(value)
    text = ("%.2f" % number).rstrip("0").rstrip(".")
    return text or "0"


def _absolute_keep(path: str) -> str:
    expanded = os.path.expanduser(str(path))
    return os.path.abspath(expanded)


def _validate_spec_path(spec: dict) -> str:
    raw = str(spec.get("path") or "").strip()
    label = str(spec.get("name") or spec.get("id") or raw or "LoRA")
    if not raw:
        raise LoraArgsError(
            "LoRA「%s」的适配器文件缺失或未知（全局清单里找不到）；"
            "请在控制台重新上传该 LoRA，或取消勾选/从模型卡移除后再启动" % label)
    if any(ch in raw for ch in "\r\n\x00"):
        raise LoraArgsError("LoRA「%s」的文件路径含换行/控制字符，无法安全传给 llama-server：%r"
                            % (label, raw))
    path = _absolute_keep(raw)
    if not Path(path).is_file():
        raise LoraArgsError(
            "LoRA「%s」的适配器文件不存在：%s；请重新上传/恢复该文件，或取消勾选后再启动"
            % (label, path))
    if "," in path:
        raise LoraArgsError(
            "LoRA「%s」的文件路径包含逗号（,）：%s；llama.cpp 的 --lora/--lora-scaled "
            "用逗号分隔多个适配器，无法转义逗号；请把 LoRA 文件移动到不含逗号的路径后重试"
            % (label, path))
    return path


def launch_args(specs, *, help_text: str | None = None, caps: dict | None = None) -> list[str]:
    """为已启用的适配器生成 llama.cpp 参数（按启用集合顺序，含 scale=0）。

    * 优先使用 ``--lora-scaled``（逗号分隔多条 ``FNAME:SCALE``），这是能表达缩放的写法；
    * 构建只有 ``--lora`` 时，所有 scale 必须为 1，否则明确报错（不假装应用了缩放）；
    * 无启用项返回 ``[]``，不要求 help/caps。
    """
    specs = list(specs or [])
    if not specs:
        return []
    if caps is None:
        caps = help_capabilities(help_text or "")
    caps = dict(caps or {})
    paths: list[str] = []
    scales: list[float] = []
    for spec in specs:
        paths.append(_validate_spec_path(spec))
        scales.append(normalize_scale(spec.get("scale", 1.0)))
    if caps.get("lora_scaled"):
        entries = ["%s:%s" % (path, scale_text(scale))
                   for path, scale in zip(paths, scales, strict=True)]
        return ["--lora-scaled", ",".join(entries)]
    if caps.get("lora"):
        bad = [s for s in scales if abs(s - 1.0) > 1e-9]
        if bad:
            raise LoraArgsError(
                "当前 llama-server 构建只支持 --lora，不支持 --lora-scaled，无法应用缩放值"
                "（%s）；请升级 llama.cpp，或把已启用 LoRA 的 scale 都设为 1 后重试"
                % ", ".join(scale_text(s) for s in bad))
        for path in paths:
            if "," in path:
                raise LoraArgsError(
                    "LoRA 文件路径包含逗号（,）：%s；--lora 用逗号分隔多个适配器，"
                    "无法转义；请把文件移动到不含逗号的路径后重试" % path)
        return ["--lora", ",".join(paths)]
    raise LoraArgsError(
        "当前 llama-server 构建不支持 LoRA 参数（--help 未提供 --lora / --lora-scaled）；"
        "请升级 llama.cpp 或取消勾选 LoRA 后重试")


def _split_values(flag: str, value: str, scale_mode: bool,
                  out: list[dict], errors: list[str]) -> None:
    if not value:
        errors.append("extra_args 中的 %s 缺少文件路径" % flag)
        return
    for item in value.split(","):
        item = item.strip()
        if not item:
            errors.append("extra_args 中的 %s 包含空项（多余的逗号）：%r" % (flag, value))
            continue
        path, scale = item, 1.0
        if scale_mode:
            if ":" in item:
                path, _, tail = item.rpartition(":")
                if not path or not tail:
                    errors.append("extra_args 中的 %s 值无法解析路径/缩放：%r" % (flag, item))
                    continue
                try:
                    scale = float(tail)
                except ValueError:
                    errors.append("extra_args 中的 %s 缩放值不是数字：%r" % (flag, item))
                    continue
                if not math.isfinite(scale):
                    errors.append("extra_args 中的 %s 缩放值不是有限数字：%r" % (flag, item))
                    continue
            elif re.match(r"^[A-Za-z]$", item):
                errors.append("extra_args 中的 %s 值无法解析（疑似 Windows 盘符被当成缩放）：%r"
                              % (flag, item))
                continue
        out.append({"flag": flag, "path": path, "scale": scale, "source": "extra_args"})


def parse_extra_loras(extra_text) -> dict:
    """识别 extra_args 中的旧式 LoRA 参数（按空白切分，与启动器拼参数一致）。

    返回 ``{"entries": [...], "errors": [...], "flags": [...],
    "init_without_apply": bool, "has_lora": bool, "untrusted": bool}``。
    ``entries`` 的 ``path`` 保留原文，由预算/精调按启动器工作目录解析。
    """
    tokens = str(extra_text or "").split()
    entries: list[dict] = []
    errors: list[str] = []
    flags: list[str] = []
    init_without_apply = False
    i = 0
    while i < len(tokens):
        raw = tokens[i]
        low = raw.lower()
        name, eq, inline = low.partition("=")
        if name == "--lora":
            flags.append("--lora")
            if eq:
                value = raw.split("=", 1)[1]
            elif i + 1 < len(tokens):
                value = tokens[i + 1]
                i += 1
            else:
                errors.append("extra_args 中的 --lora 缺少文件路径")
                i += 1
                continue
            _split_values("--lora", value, False, entries, errors)
        elif name == "--lora-scaled":
            flags.append("--lora-scaled")
            if eq:
                value = raw.split("=", 1)[1]
            elif i + 1 < len(tokens):
                value = tokens[i + 1]
                i += 1
            else:
                errors.append("extra_args 中的 --lora-scaled 缺少 FNAME:SCALE")
                i += 1
                continue
            _split_values("--lora-scaled", value, True, entries, errors)
        elif name == "--lora-init-without-apply":
            flags.append("--lora-init-without-apply")
            init_without_apply = True
            if eq:
                errors.append("extra_args 中的 --lora-init-without-apply 不接受值：%r" % raw)
        elif low.startswith("--lora"):
            errors.append(
                "extra_args 中有无法识别的 LoRA 参数 %r；请迁移到模型卡的 LoRA 配置，"
                "或删除该参数后重试（不会自动改写 extra_args）" % raw)
        i += 1
    return {
        "entries": entries,
        "errors": errors,
        "flags": flags,
        "init_without_apply": init_without_apply,
        "has_lora": bool(entries or flags),
        "untrusted": bool(errors),
    }


def _spec_label(spec) -> str:
    if isinstance(spec, dict):
        return str(spec.get("name") or spec.get("id") or spec.get("path") or "LoRA")
    return str(spec or "LoRA")


def conflict_check(enabled_specs, extra_args) -> dict:
    """保存前/启动前的 LoRA 冲突判定（纯函数，不改写 extra_args 文本）。

    * 结构化启用集合与 extra_args 里任何 LoRA 参数同时存在 → 冲突，必须让操作者
      迁移（删掉 extra_args 里的 LoRA 参数，或取消结构化启用）；不自动改写文本。
    * extra_args 里有无法识别的 LoRA 参数 / 格式错误 → ``blocked``，提示迁移或修正。
    * 只有结构化的、或只有格式正确的旧式 LoRA → 不冲突（旧式参数仍会计入预算）。
    """
    specs = list(enabled_specs or [])
    parsed = parse_extra_loras(extra_args)
    structured = [str(s.get("id") or s.get("path") or "") if isinstance(s, dict) else str(s)
                  for s in specs]
    conflict = bool(structured and parsed["has_lora"])
    errors = list(parsed["errors"])
    message = ""
    if conflict:
        message = (
            "模型卡 LoRA 配置与额外启动参数冲突：已启用 LoRA %s，但 extra_args 里仍有 %s。"
            "两者不会静默叠加：请把 extra_args 里的 LoRA 参数删除并迁移到模型卡的 LoRA "
            "配置（或取消模型卡上已启用的 LoRA）后再保存；TLH 不会自动改写 extra_args"
            % (", ".join(structured), " / ".join(parsed["flags"])))
    elif errors:
        message = ("额外启动参数里的 LoRA 参数无法可靠识别：%s；请迁移到模型卡 LoRA 配置，"
                   "或修正/删除这些参数后重试" % "；".join(errors))
    return {
        "conflict": conflict,
        "blocked": bool(conflict or errors),
        "structured": structured,
        "extra": parsed,
        "errors": errors,
        "message": message,
    }
