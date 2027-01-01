# -*- coding: utf-8 -*-
"""工具参数的静态预检（用于免询问配额结算前判断，不做执行器语义校验）。

只检查 JSON Schema 里的顶层 ``required`` 与 ``enum``：必填键缺失/为 null、或显式
enum 取值不在允许集合时返回错误文本；其余（类型转换、路径/URL/语义校验）仍由各
工具 handler 负责。这样不会误杀 handler 可容忍的输入，也能避免把明显非法的调用
计入免询问次数。
"""
from __future__ import annotations

from typing import Any, Mapping


def static_arg_error(params: Any, args: Any) -> str:
    if not isinstance(params, Mapping):
        return ""
    if not isinstance(args, Mapping):
        return "参数必须是对象"
    required = params.get("required") or ()
    if isinstance(required, (list, tuple)):
        for key in required:
            key = str(key)
            if key not in args or args.get(key) is None:
                return "缺少必填参数：" + key
    props = params.get("properties") or {}
    if isinstance(props, Mapping):
        for key, spec in props.items():
            if key not in args or args.get(key) is None or not isinstance(spec, Mapping):
                continue
            enum = spec.get("enum")
            if isinstance(enum, (list, tuple)) and enum and args.get(key) not in enum:
                return f"参数 {key} 取值不在允许范围"
    return ""
