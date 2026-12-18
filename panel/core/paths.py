"""工具路径解析与越界校验（纯函数，便于单元测试）。"""
from __future__ import annotations

from pathlib import Path


def inside(root: Path, target: Path, *, resolve: bool = True) -> bool:
    """target 是否在 root 内。

    resolve=True（默认）：两边都按真实路径比较，符号链接连到外面会被识破。
    resolve=False：只做纯词法比较，调用方保证传入的已经是 resolve 过的路径。

    resolve=False 专门留给"受保护系统目录"这类检查：那里的基准目录来自环境变量，
    本身没有 resolve，词法比较才是原本的语义；强行 resolve 会改变安全边界。
    """
    try:
        if resolve:
            target.resolve().relative_to(root.resolve())
        else:
            target.relative_to(root)
        return True
    except ValueError:
        return False


def normalize_raw(rel) -> str:
    """路径文本统一归一化（去首尾空白及包裹的引号）——唯一入口。

    必须**幂等**：`resolve_path` 会先归一化一次，随后交给 `is_outside` 时可能再次
    调用；如果 ``strip().strip('"')`` 只做一轮，`" /../sub"` 第一次留下前导空格、
    第二次才露出绝对路径，两层判定就会漂移。循环到稳定即可（生成式不变量测试锁住）。
    """
    text = str(rel or "")
    while True:
        new = text.strip().strip("\"'").strip()
        if new == text:
            return new
        text = new


def is_outside(workspace: str, rel) -> bool:
    """路径是否越出工作区（审批与执行共用的唯一「越界判定」入口）。

    与 ``resolve_path`` 使用同一个 ``normalize_raw`` 和同一套 root/target 语义；
    调用方不应再自己 ``strip('"')`` 或重复拼 root/.. 判断（审计 2026-12-19 #1）。
    空路径 / 空工作区保持 approval 原有语义：不判越界（交给调用方默认处理）。
    """
    raw = normalize_raw(rel)
    if not raw or not workspace:
        return False
    try:
        root = Path(workspace).expanduser()
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = root / target
        return not inside(root, target)
    except (OSError, RuntimeError, ValueError):
        return True


def resolve_path(workspace: str, rel: str, *, allow_outside: bool = False) -> Path:
    """把工具参数里的路径解析成绝对路径；非 full 权限时禁止越界。

    - 相对路径相对于 workspace
    - 绝对路径原样使用，但非 full 权限必须仍在 workspace 内
    """
    root = Path(workspace or ".").expanduser()
    raw = normalize_raw(rel) or "."
    # 审批判定（is_outside）会对目标做 expanduser；执行解析也必须一致，
    # 否则 "~/..." 会被当成工作区内的相对目录（生成式不变量测试发现的同类漂移）。
    p = Path(raw).expanduser()
    target = p if p.is_absolute() else (root / p)
    if not allow_outside:
        # 非空 workspace 时和审批共用 is_outside；空 workspace 保留旧的 root="." 语义。
        outside = is_outside(workspace, raw) if workspace else not inside(root, target)
        if outside:
            raise PermissionError(f"路径越界：{raw} 不在工作区 {root} 内")
    return target
