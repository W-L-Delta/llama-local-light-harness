"""模型卡类接口的门面与路由表。

实现按职责拆在同目录子模块；本模块只做显式 re-export 和 ``ROUTES`` 组装，
调用方与测试继续从 ``api.post_models``（或 ``post_routes``）取名字。
"""
from __future__ import annotations

from .post_models_cards import (
    _mmproj_warnings,
    inspect_mmproj,
    post_4_models_remove,
    post_6_models_promote_base,
    post_7_models_new,
    post_model_file,
    validate_mmproj,
)
from .post_models_meta import (
    post_9_model_auto_mmproj,
    post_12_model_name,
    post_13_model_prompt,
    post_model_avatar,
    post_model_background,
    post_model_theme,
)
from .post_models_params import (
    post_22_model_request_params,
    post_24_model_thinking,
    post_25_model_engram,
)

ROUTES = {
    "/api/models/remove": post_4_models_remove,
    "/api/models/promote-base": post_6_models_promote_base,
    "/api/models/new": post_7_models_new,
    "/api/model/file": post_model_file,
    "/api/model-auto-mmproj": post_9_model_auto_mmproj,
    "/api/model-name": post_12_model_name,
    "/api/model-avatar": post_model_avatar,
    "/api/model-theme": post_model_theme,
    "/api/model-background": post_model_background,
    "/api/model-prompt": post_13_model_prompt,
    "/api/model/request-params": post_22_model_request_params,
    "/api/model/thinking": post_24_model_thinking,
    "/api/model/engram": post_25_model_engram,
}
