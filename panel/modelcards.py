"""模型卡门面（从 models.py 拆出，现为薄 re-export）：保持老导入点不变。

实现按职责拆到：
* modelcards_scan —— 磁盘扫描 / GGUF 遍历 / 扫描上限（scan_models、_walk_gguf）；
* modelcards_build —— 卡构建与设置入口（build_models、card_settings），并 re-export
  槽位/字段 helper；具体实现按域在 modelcards_roles（槽位、可用卡筛选、配置段删除）与
  modelcards_fields（身份、视觉投影、草稿头（MTP / DSpark）、按卡策略、Engram、采样参数、工具档位）；
* modelcards_thinking —— 思考能力字段与 /props 兜底。

调用方（app/ctl/ops/api、agent、tests）继续 `from modelcards import ...`，名字逐个
显式导出，不再在这里放实现代码。

注意：ROOT / gguf_meta / build_models / all_roles / thinking_fields / model_section /
available_roles / card_available 允许在运行期被替换（测试用 `mock.patch("modelcards.X")`
打补丁），实现模块统一经 `_facade()` 动态取用；不要在实现模块顶部提前绑定这些名字。
"""
from __future__ import annotations

from config import ROOT
from core.gguf import gguf_meta
from modelcards_build import (ROLE_ALIAS_KEY, ROLE_FILE_KEY, ROLE_KEY_RE, ROLES,
                              RESERVED_SECTIONS, SAMPLING_KEYS, TOOL_LEVELS, all_roles,
                              as_int, available_roles, build_models, card_available,
                              card_settings, conf_delete, effective_mmproj,
                              first_available_role, model_section, thinking_fields)
from modelcards_scan import MAX_SCAN_DEPTH, MAX_SCAN_FILES, _walk_gguf, scan_models
from modelnames import mmproj_dim_ok
# DATA_DIR 定义在 modelsidecar（文件路径常量在那里生成），这里导入保持 modelcards.DATA_DIR 可导出
from modelsidecar import (DATA_DIR, load_avatars, load_names, load_prompts,  # noqa: F401
                          load_vision)

__all__ = [
    # 槽位 / 卡构建与设置
    "ROLES",
    "ROLE_FILE_KEY",
    "ROLE_ALIAS_KEY",
    "ROLE_KEY_RE",
    "RESERVED_SECTIONS",
    "SAMPLING_KEYS",
    "TOOL_LEVELS",
    "all_roles",
    "card_available",
    "available_roles",
    "first_available_role",
    "model_section",
    "effective_mmproj",
    "as_int",
    "thinking_fields",
    "build_models",
    "card_settings",
    "conf_delete",
    # 磁盘扫描
    "MAX_SCAN_DEPTH",
    "MAX_SCAN_FILES",
    "scan_models",
    # 运行期可替换的入口 / 兼容导出（拆分前在 modelcards 顶层可直接取到）
    "ROOT",
    "gguf_meta",
    "mmproj_dim_ok",
    "DATA_DIR",
    "load_avatars",
    "load_names",
    "load_prompts",
    "load_vision",
]
