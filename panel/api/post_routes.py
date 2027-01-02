"""HTTP 路由（由 app.py 的 do_GET/do_POST 自动切分）。

按域拆在 post_sys / post_models / post_pool / agent 里，这里只负责合成一张表。
"""
from __future__ import annotations

from .agent import ROUTES as AGENT_ROUTES
from .post_models import ROUTES as MODELS_ROUTES
from .post_pool import ROUTES as POOL_ROUTES
from .post_secrets import ROUTES as SECRET_ROUTES
from .post_sys import ROUTES as SYS_ROUTES
from .post_p0_assets import ROUTES as P0_ASSETS_ROUTES
from .post_component_tasks import ROUTES as COMPONENT_TASK_ROUTES
from .post_component_mirrors import ROUTES as COMPONENT_MIRROR_ROUTES
from .post_component_runtime import ROUTES as COMPONENT_RUNTIME_ROUTES
from .post_loras import ROUTES as LORA_ROUTES
from .post_skills import ROUTES as SKILLS_ROUTES
from .post_mcp import ROUTES as MCP_ROUTES
from .orchestration import ROUTES as ORCHESTRATION_ROUTES
from .post_update_assistant import ROUTES as UPDATE_ASSISTANT_ROUTES

# 兼容：历史上（测试/脚本）有直接引用具体路由函数的写法，保留同名别名
from .agent import *  # noqa: F401,F403
from .post_models import *  # noqa: F401,F403
from .post_pool import *  # noqa: F401,F403
from .post_sys import *  # noqa: F401,F403

ROUTES = {}
for _part in (SYS_ROUTES, MODELS_ROUTES, POOL_ROUTES, AGENT_ROUTES, SECRET_ROUTES,
               P0_ASSETS_ROUTES, COMPONENT_TASK_ROUTES, COMPONENT_MIRROR_ROUTES,
               COMPONENT_RUNTIME_ROUTES,
               LORA_ROUTES, SKILLS_ROUTES,
               MCP_ROUTES, ORCHESTRATION_ROUTES,
              UPDATE_ASSISTANT_ROUTES):
    ROUTES.update(_part)

PREFIXES = []
