# -*- coding: utf-8 -*-
"""模型卡槽位与配置段：内置/自建槽位、可用卡筛选、按卡段名、配置段删除。

从 modelcards_build 拆出；门面 modelcards 与 modelcards_build 仍 re-export 这里的名字。
允许运行期替换的入口（build_models / card_available / available_roles / model_section 等）
统一经 `_facade()` 动态取用（门面是 modelcards），不要在模块顶部提前绑定，
否则测试用 `mock.patch("modelcards.X")` 打补丁会失效。
"""
from __future__ import annotations

import re
from pathlib import Path

import config
from config import (CONF, CONF_LOCK, HEADER_RE, KV_RE, cfg_get,
                    write_conf_bytes)
from modelnames import strip_quant

ROLES = [
    # 显示名不再写死（以前 base 固定叫 "Qwen3.5 9B"，操作者换模型后名字还不变）；
    # 实际名字由 build_models 从配置的文件名推导，自定义名走 sidecar 的 display_name
    ("base", "", "-Base"),
]
ROLE_FILE_KEY = {
    "base": "model",
}
ROLE_ALIAS_KEY = {
    "base": "alias",
}
ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
# 这些是全局段名，不能被自建卡占用（否则新建/删除会写坏或整段删掉全局配置）
RESERVED_SECTIONS = {
    "server", "models", "model", "gpu", "vision", "sampling", "chat",
    "web", "tools", "extra", "global", "mmproj",
    # 全局段：漏掉它们就能建一张同名卡，删卡时整段被 drop_sections 删掉
    # （"panel" 会清掉访问口令，"pool" 清常驻池，"shell" 清白名单）
    "panel", "pool", "shell", "llama",
}


def _facade():
    """门面模块（延迟 import：门面倒着 import 本模块，模块级反向 import 会成环）。"""
    import modelcards
    return modelcards


def conf_delete(section_keys: dict, drop_sections=()) -> None:
    """删掉配置里的若干键 / 整段。"""
    with CONF_LOCK:
        _conf_delete_locked(section_keys, drop_sections)


def _conf_delete_locked(section_keys: dict, drop_sections=()) -> None:
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    drops = {str(x).strip().lower() for x in (drop_sections or ())}
    targets = {str(k).strip().lower(): {str(x).strip().lower() for x in v}
               for k, v in (section_keys or {}).items()}
    out, cur = [], "global"
    for line in text.splitlines():
        h = HEADER_RE.match(line)
        if h:
            cur = h.group(1).strip().lower()
            if cur in drops:
                continue          # 整段删除：段头也一起删掉，别留空段
            out.append(line)
            continue
        if cur in drops:
            continue
        m = KV_RE.match(line)
        if m and cur in targets and m.group(2).strip().lower() in targets[cur]:
            continue
        out.append(line)
    body = newline.join(out)
    if not body.endswith(newline):
        body += newline
    write_conf_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))


def all_roles(values: dict) -> dict:
    """全部模型槽位：内置三个 + 配置里额外的 [model] 键（自建的模型卡）。

    返回 {role: {label, switch, file_key, alias_key, builtin}}
    """
    roles = {}
    for r, label, sw in ROLES:
        if not label:
            # 内置槽位的显示名从配置里的文件名推导；没配就留空（前端显示「空卡槽」）
            _rel = cfg_get(values, "model", ROLE_FILE_KEY.get(r, ""), "")
            if _rel:
                _stem = Path(str(_rel).replace("\\", "/").split("/")[-1]).stem
                label = strip_quant(_stem) or _stem
        roles[r] = {"label": label, "switch": sw, "file_key": ROLE_FILE_KEY[r],
                    "alias_key": ROLE_ALIAS_KEY[r], "builtin": True}
    model_sec = values.get("model") or {}
    # [model] 段里既有 base 的 model=...，也有 qwen36/deepseek/自建卡的条目，
    # 所以要把「内置键名」和「内置值名」都排除，否则会多出一个叫 model 的假槽位
    builtin_keys = set(ROLE_FILE_KEY) | set(ROLE_FILE_KEY.values())
    for key, rel in model_sec.items():
        k = str(key).strip().lower()
        if not rel or k in builtin_keys or k in RESERVED_SECTIONS or k in roles:
            continue
        if not ROLE_KEY_RE.match(k):
            continue
        alias = cfg_get(values, "server", "alias_" + k, "") or ""
        stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
        nice = strip_quant(stem) or k
        # alias 通常是模型 id（全小写带横线），不是给人看的名字；
        # 只有手工改过（含空格/大写）才当作显示名
        label = alias if (alias and ((" " in alias) or alias != alias.lower())) else nice
        roles[k] = {"label": label, "switch": k, "file_key": k,
                    "alias_key": "alias_" + k, "builtin": False}
    return roles


def card_available(info: dict | None) -> bool:
    """这张卡有没有可用的模型文件。

    空槽（`empty`）和「配了但文件不在磁盘上」（`exists is False`）都算不可用：
    base 被清空后就是一个纯占位槽，选卡/回退/聊天下拉都必须跳过它（2026-12-13）。
    注意 `exists` 缺省（老测试的假卡信息只有 path）当作「有模型」，否则单测里的
    简化 dict 全都会被判成空槽。
    """
    return (bool(info) and not info.get("empty")
            and info.get("exists", True) is not False)


def available_roles(values: dict, models: dict | None = None) -> list[str]:
    """按配置顺序列出「有模型文件」的卡；空 base 不会出现在里面。"""
    facade = _facade()
    data = models if models is not None else facade.build_models(values)
    return [role for role, info in data.items() if facade.card_available(info)]


def first_available_role(values: dict, models: dict | None = None) -> str:
    """第一张有模型的卡；一张都没有时返回空串。"""
    roles = _facade().available_roles(values, models)
    return roles[0] if roles else ""


def model_section(role: str) -> str:
    """模型卡参数所在的配置段（唯一实现见 config.model_section）。"""
    return config.model_section(role)


def effective_mmproj(values: dict, role: str) -> str:
    """这张卡实际使用的视觉投影（--mmproj）。

    规则只有一个，扫描页/模型卡/启动脚本都用它：
    * 先看这张卡自己的段（base 是 [gpu]，自建卡是 [<role>]）；
    * base 再兼容旧版单模型配置的 [model] mmproj（老配置升级过来还在用）；
    * 自建卡不回落 [model] mmproj，否则所有卡都会认领 base 的那一份投影。
    """
    rel = cfg_get(values, _facade().model_section(role), "mmproj", "")
    if not rel and role == "base":
        rel = cfg_get(values, "model", "mmproj", "")
    return str(rel or "").strip()


def as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default
