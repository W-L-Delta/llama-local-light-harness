# -*- coding: utf-8 -*-
"""全局 LoRA 清单与模型卡缩放的 POST 接口。

由主代理在 ``api/post_routes.py`` 统一合并 ``ROUTES``（本模块不改路由表）。
* ``/api/loras/list``        GET 语义的只读列表（POST {}）
* ``/api/loras/import``      导入服务端已选文件路径（payload: {"paths": [...]}）
* ``/api/loras/delete``      删除全局条目；被卡启用时 HTTP 200 返回 need_confirm
* ``/api/model/lora-scale``  只写某卡某项 scale，不提交其他字段、不重启
"""
from __future__ import annotations

from core import lora_store
from core.lora_store import LoraError


def post_loras_list(h, path, payload, A):
    del path, payload, A
    try:
        items = lora_store.list_items()
    except LoraError as exc:
        return h._error(str(exc), exc.status)
    return h._json({"ok": True, "items": items})


def post_loras_import(h, path, payload, A):
    del path
    payload = payload if isinstance(payload, dict) else {}
    paths = payload.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list) or not paths:
        return h._error("缺少 paths（需要 .gguf 文件路径数组）", 400)
    # 只导入调用方给出的服务端已选路径：不枚举目录、不接受通配符
    results = lora_store.import_paths(paths)
    try:
        items = lora_store.list_items()
    except LoraError as exc:
        return h._error(str(exc), exc.status)
    imported = sum(1 for row in results if row.get("ok"))
    failed = len(results) - imported
    if A is not None and hasattr(A, "log"):
        A.log(f"loras import: {imported} ok, {failed} failed")
    return h._json({"ok": True, "all_ok": failed == 0, "imported": imported,
                    "failed": failed, "results": results, "items": items})


def post_loras_delete(h, path, payload, A):
    del path
    payload = payload if isinstance(payload, dict) else {}
    lid = str(payload.get("id") or "").strip()
    if not lid:
        return h._error("缺少 id", 400)
    confirm = bool(payload.get("confirm"))
    try:
        result = lora_store.delete_item(lid, confirm=confirm)
    except LoraError as exc:
        return h._error(str(exc), exc.status)
    # need_confirm 也是 HTTP 200：调用方看 ok:false / need_confirm:true / affected
    if A is not None and hasattr(A, "log") and result.get("ok"):
        A.log(f"lora deleted: {lid} (cards={','.join(result.get('cards_updated') or [])})")
    return h._json(result)


def post_model_lora_scale(h, path, payload, A):
    del path
    payload = payload if isinstance(payload, dict) else {}
    model = str(payload.get("model") or payload.get("role") or "").strip().lower()
    lid = str(payload.get("id") or "").strip()
    if not model:
        return h._error("缺少 model", 400)
    if not lid:
        return h._error("缺少 id", 400)
    if "scale" not in payload:
        return h._error("缺少 scale", 400)
    try:
        result = lora_store.update_scale(model, lid, payload.get("scale"))
    except LoraError as exc:
        return h._error(str(exc), exc.status)
    if A is not None and hasattr(A, "log"):
        A.log(f"lora scale saved: {model}/{lid}={result.get('scale')}")
    return h._json({"ok": True, "model": model, **result})


ROUTES = {
    "/api/loras/list": post_loras_list,
    "/api/loras/import": post_loras_import,
    "/api/loras/delete": post_loras_delete,
    "/api/model/lora-scale": post_model_lora_scale,
}
