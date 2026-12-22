"""工具执行公共辅助：结果结构、输出裁剪，以及门面模块的延迟引用。

工具实现按域拆在 tools_fs（工作区文件类）与 tools_exec（命令/系统/网络类）；
它们与门面 tools.py 共用这里的 ``_clip`` / ``_err``，并通过 ``_facade()`` 读取
门面上运行期可替换的名字（测试用 ``mock.patch("tools.X")`` 打补丁）。
"""
from __future__ import annotations

from tools_catalog import MAX_OUTPUT


def _facade():
    """门面模块（延迟 import：门面倒着 import 实现模块，模块级反向 import 会成环）。"""
    import tools
    return tools


def _clip(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


def _err(name: str, message: str, hint: str = "") -> dict:
    """工具失败统一结构：tool / error / hint。有 hint 模型才知道下一步怎么改。"""
    out = {"ok": False, "tool": name, "error": message}
    if hint:
        out["hint"] = hint
    return out
