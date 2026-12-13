"""模型卡：槽位、命名、GGUF 扫描、按卡参数、显示名/提示词/视觉开关。

从 app.py 抽出，供 app 与 trust/recommend 共用；只依赖 config/core，不碰 HTTP。
按功能拆成 modelnames / modelsidecar / modelcards 三个实现模块，本文件只是 facade：
把拆分前 models 模块级暴露的名字重新导出，调用方（app/ctl/ops/api/tests）不用改。

v0.2.5 清理：拆分时顺带搬进来的 config 常量与内部 helper（ROOT / parse_conf /
_SIDECAR_LOCKS 之类）已经没人用了，一并删掉；现在对外的入口就是下面的 `__all__`。
新名字要加进来，请同时加进 `__all__`，否则 ruff 会当它没用。
"""
from __future__ import annotations

from core.gguf import gguf_meta
from modelnames import (
    base_family_of,
    family_of,
    image_size,
    mmproj_dim_ok,
    mmproj_identity,
    mmproj_matches,
    model_base_name,
    quant_of,
    split_files,
    split_of,
    strip_quant,
    strip_split,
)
from modelsidecar import (
    drop_role_data,
    load_avatars,
    load_names,
    load_prompts,
    load_vision,
    save_avatar,
    save_name,
    save_prompt,
    save_vision,
)
from modelcards import (
    RESERVED_SECTIONS,
    ROLE_KEY_RE,
    SAMPLING_KEYS,
    TOOL_LEVELS,
    all_roles,
    as_int,
    available_roles,
    build_models,
    card_available,
    card_settings,
    conf_delete,
    first_available_role,
    scan_models,
)

__all__ = [
    # modelnames
    "base_family_of",
    "family_of",
    "image_size",
    "gguf_meta",
    "mmproj_dim_ok",
    "mmproj_identity",
    "mmproj_matches",
    "split_files",
    "split_of",
    "strip_split",
    "model_base_name",
    "quant_of",
    "strip_quant",
    # modelsidecar
    "drop_role_data",
    "load_avatars",
    "load_names",
    "load_prompts",
    "load_vision",
    "save_avatar",
    "save_name",
    "save_prompt",
    "save_vision",
    # modelcards
    "RESERVED_SECTIONS",
    "ROLE_KEY_RE",
    "SAMPLING_KEYS",
    "TOOL_LEVELS",
    "all_roles",
    "as_int",
    "available_roles",
    "build_models",
    "card_available",
    "card_settings",
    "conf_delete",
    "first_available_role",
    "scan_models",
]
