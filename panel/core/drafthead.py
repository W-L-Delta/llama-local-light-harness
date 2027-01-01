# -*- coding: utf-8 -*-
"""草稿头（投机解码）公共口径：MTP / DSpark / Eagle3 合并成一套开关 + 类型 + 共享文件。

历史键继续沿用：``mtp`` 是草稿头开关、``mtp_model`` 是共享草稿头文件路径；
新增 ``draft_type``（``mtp`` 默认 / ``dspark`` / ``eagle3``）决定传给 llama.cpp 的
``--spec-type``（``draft-mtp`` / ``draft-dspark`` / ``draft-eagle3``）。

- MTP 可以留空草稿文件 = 使用模型内置 MTP 头；DSpark / Eagle3 必须显式提供
  ``.gguf`` 草稿头（Eagle3 的 GGUF 是独立一层模型，通常约 1.7 GB BF16）。
- DSpark 的 ``--spec-draft-n-max`` 默认跟草稿头训练时的 block size 对齐，写在 GGUF
  元数据 ``dflash.block_size``（兼容 ``dspark.block_size``）；读不到用 7。MTP 保持 2。
  Eagle3 没有 block size 元数据，llama.cpp 默认 ``--spec-draft-n-max`` 为 3。

本模块只放纯函数，不读写配置、不碰文件；扫描/构建/保存/启动器共用同一口径。
"""
from __future__ import annotations

DRAFT_TYPES = ("mtp", "dspark", "eagle3")
DEFAULT_DSPARK_N_MAX = 7
DEFAULT_MTP_N_MAX = "2"
DEFAULT_EAGLE3_N_MAX = "3"


def _basename(name) -> str:
    """取文件名部分（兼容 Windows / POSIX 分隔符），并转小写。"""
    return str(name or "").replace("\\", "/").split("/")[-1].lower()


def normalize_draft_type(raw) -> str:
    """归一化草稿头类型：显式 dspark/eagle3 保留，缺省或非法按 mtp。"""
    value = str(raw or "").strip().lower()
    return value if value in DRAFT_TYPES else "mtp"


def default_draft_n_max(draft_type, block_size=0) -> str:
    """草稿头 ``--spec-draft-n-max`` 默认：MTP 2、Eagle3 3、DSpark block size/7。"""
    kind = normalize_draft_type(draft_type)
    if kind == "eagle3":
        return DEFAULT_EAGLE3_N_MAX
    if kind != "dspark":
        return DEFAULT_MTP_N_MAX
    try:
        block = int(block_size or 0)
    except (TypeError, ValueError):
        block = 0
    return str(block) if block > 0 else str(DEFAULT_DSPARK_N_MAX)


def is_dspark_filename(name) -> bool:
    """文件名（或路径的最后一段）是否含 ``dspark`` 标记（不区分大小写）。"""
    return "dspark" in _basename(name)


def is_eagle3_filename(name) -> bool:
    """文件名是否含 ``eagle3`` / ``eagle-3`` / ``eagle_3``（不区分大小写）。"""
    compact = _basename(name).replace("-", "").replace("_", "").replace(" ", "")
    return "eagle3" in compact


def looks_like_draft_head_name(name) -> bool:
    """文件名是否像草稿头附件：含 dspark / eagle3，或沿用旧 MTP 规则（开头 mtp / mtp-）。

    旧规则保持与保存校验一致（``mtp`` 出现在文件名开头或 ``mtp-``），比扫描侧历史
    ``"mtp" in name`` 更严格；扫描仍沿用旧的宽松 MTP 判断以兼容既有模型名。
    """
    low = _basename(name)
    if is_dspark_filename(low) or is_eagle3_filename(low):
        return True
    return "mtp" in low and ("mtp-" in low or low.startswith("mtp"))
