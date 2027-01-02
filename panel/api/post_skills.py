# -*- coding: utf-8 -*-
"""全局 Skill 管理接口：清单 / 详情 / 导入 / 删除。

路径由服务端文件选择器给出；这里不信任客户端拼出的目录。路由由主表合成，
本模块只导出 ``ROUTES``。错误统一 ``{"error": "..."}`` + 400/404。
"""
from __future__ import annotations

from core import skill_store


def _payload_dict(payload) -> dict | None:
    return payload if isinstance(payload, dict) else None


def _truthy(value) -> bool:
    """布尔/数字/字符串的确认开关；字符串 "false" 不能当成已确认删除。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def post_skills_list(h, path, payload, A):  # noqa: N802
    """全局清单（不含正文，只有字数/来源/预览/错误标记）。"""
    try:
        items = skill_store.list_items(include_body=False)
    except skill_store.SkillError as exc:
        return h._error(str(exc), exc.status or 400)
    return h._json({"ok": True, "skills": items})


def post_skills_get(h, path, payload, A):  # noqa: N802
    """单个技能详情（完整正文与预览）。"""
    data = _payload_dict(payload)
    if data is None:
        return h._error("请求体必须是 JSON 对象", 400)
    ident = str(data.get("id") or "").strip()
    if not ident:
        return h._error("缺少技能 id", 400)
    try:
        item = skill_store.get_item(ident)
    except skill_store.SkillError as exc:
        return h._error(str(exc), exc.status or 400)
    return h._json({"ok": True, "skill": item})


def post_skills_import(h, path, payload, A):  # noqa: N802
    """逐项导入 .md；坏文件给逐项错误，不影响同批有效项。"""
    data = _payload_dict(payload)
    if data is None:
        return h._error("请求体必须是 JSON 对象", 400)
    paths = data.get("paths")
    if not isinstance(paths, list):
        return h._error("paths 必须是服务端已选路径的数组", 400)
    results = skill_store.import_paths(paths)
    try:
        items = skill_store.list_items(include_body=False)
    except skill_store.SkillError as exc:
        return h._error(str(exc), exc.status or 400)
    failed = sum(1 for item in results if not item.get("ok"))
    imported = sum(1 for item in results if item.get("ok") and not item.get("duplicate"))
    return h._json({"ok": failed == 0, "results": results, "items": items,
                    "imported": imported, "failed": failed})


def post_skills_delete(h, path, payload, A):  # noqa: N802
    """删除上传的技能；被卡引用且未确认时 HTTP 200 + need_confirm/affected。"""
    data = _payload_dict(payload)
    if data is None:
        return h._error("请求体必须是 JSON 对象", 400)
    ident = str(data.get("id") or "").strip()
    if not ident:
        return h._error("缺少技能 id", 400)
    confirm = _truthy(data.get("confirm"))
    try:
        result = skill_store.delete_item(ident, confirm=confirm)
    except skill_store.SkillError as exc:
        return h._error(str(exc), exc.status or 400)
    if result.get("need_confirm"):
        return h._json({"ok": False, "need_confirm": True, "id": result["id"],
                        "affected": result.get("affected") or []})
    return h._json(result)


ROUTES = {
    "/api/skills/list": post_skills_list,
    "/api/skills/get": post_skills_get,
    "/api/skills/import": post_skills_import,
    "/api/skills/delete": post_skills_delete,
}
