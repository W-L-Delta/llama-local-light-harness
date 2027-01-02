# -*- coding: utf-8 -*-
"""凭据管理路由：只返回名称/后端/时间，不回显任何明文或密文。"""
from __future__ import annotations

from core import panelpaths
from core.secrets_store import SecretError, SecretStore


def _store() -> SecretStore:
    return SecretStore(panelpaths.DATA_DIR / "secrets.json")


def post_secret_list(h, path, payload, A):
    del path, payload, A
    try:
        return h._json({"ok": True, **_store().describe()})
    except SecretError as exc:
        return h._error(str(exc), 400)


def post_secret_set(h, path, payload, A):
    del path, A
    payload = payload if isinstance(payload, dict) else {}
    try:
        store = _store()
        store.set(str(payload.get("name") or ""), payload.get("value"))
        return h._json({"ok": True, "name": str(payload.get("name") or ""),
                        "backend": store.describe()["backend"]})
    except SecretError as exc:
        return h._error(str(exc), 400)


def post_secret_delete(h, path, payload, A):
    del path, A
    payload = payload if isinstance(payload, dict) else {}
    try:
        deleted = _store().delete(str(payload.get("name") or ""))
        return h._json({"ok": True, "deleted": deleted})
    except SecretError as exc:
        return h._error(str(exc), 400)


ROUTES = {
    "/api/secrets/list": post_secret_list,
    "/api/secrets/set": post_secret_set,
    "/api/secrets/delete": post_secret_delete,
}
