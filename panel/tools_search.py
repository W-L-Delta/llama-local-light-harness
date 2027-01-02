# -*- coding: utf-8 -*-
"""合并后的文本检索工具 `search_text`。

它统一旧 `grep` 的正则检索与旧 `search_codebase` 的多词同线、上下文、
相关度排序和文件过滤；旧名称仅作为读侧兼容别名，不再进入新目录。
"""
from __future__ import annotations

from tools_devread import _tool_search_codebase


def _tool_search_text(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    args = dict(args or {})
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        query = args.get("pattern")
    if not isinstance(query, str) or not query.strip():
        return {
            "ok": False, "tool": "search_text",
            "error": "query 不能为空",
            "hint": "给出关键词（普通模式空格拆词、同一行都要命中）或正则；正则请传 regex=true",
        }
    payload = {
        "query": query.strip(),
        "regex": bool(args.get("regex")) if "regex" in args else "pattern" in args and "query" not in args,
        "case_sensitive": args.get("case_sensitive", False),
        "include": args.get("include", ""),
        "path": args.get("path", "."),
        "context": args.get("context", 1),
        "max_results": args.get("max_results", 30),
    }
    result = _tool_search_codebase(payload, workspace, level, web_ok)
    if isinstance(result, dict) and result.get("tool") == "search_codebase":
        result = dict(result)
        result["tool"] = "search_text"
    return result
