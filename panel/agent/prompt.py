# -*- coding: utf-8 -*-
"""C 迁移 · 消息组装（纯函数）。

把浏览器控制面里"决定模型看到什么"的三段逻辑搬到这里，**逐字节复现**现有行为：

1. `build_system()`      ← `web/assets/chat/send.js:26` `buildSystem()`
2. `to_api_message()`    ← `web/assets/chat/render-msg.js:324` `toApiMessage()`
3. `assemble()`          ← `web/assets/chat/tools.js:429-445` 的 system/摘要/提醒拼装
4. `permission_signature()` / `permission_notice()`
                        ← `web/assets/chat/tools.js:22` 与 `pure.js:180-213`
5. `ctx_cut()`           ← `web/assets/chat/pure.js:128`

**纯函数**：不读文件、不读环境变量、不发请求、不 import 面板其它模块。
目录清单是**输入**（`dir_listing`），由调用方先取好——JS 里的 `buildSystem()` 是 async
就是因为它在内部 `GET /api/fs`；迁移后取数据留在 IO 层（阶段 1 的 sessions/api）。

几个刻意保留的"反直觉"行为（改动会让 `tests/test_agent_prompt.py` 的 golden 变红）：

- `perm == "off"` 时目录段与分章段全部跳过；
- `workspace_folder` 非空但 `include_listing` 为假时，**不会**回落到 `workspace_note`
  （JS 里是 `if (w.folder) … else if (workspace_note)`）；
- `user_system` 不 trim（纯空白串也会产生一段，从而多一个分隔符），`model_prompt` 才 trim；
- `sys_override` 是**整体替换**，且结果可能是空串（空 system 是合法状态）；
- 历史里的 `assistant.interrupted` / `failed` 会被改写成一段说明文字，`meta` 等字段不进请求。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------- 文案常量
# 这些字符串与前端逐字一致；改一个字都必须重新录制 golden（scripts/dev/record_prompt_fixtures.cjs）。

SEP = "\n\n"
SUMMARY_PREFIX = "【较早对话的摘要】\n"
DIRECTORY_HEADER = "目录内容（顶层，最多 80 项；仅供定位文件，不要主动罗列）：\n"
WORKSPACE_NOTE_PREFIX = "注意："
CHAPTER_HINT = (
    "写长文（小说、报告等）请分章：先用 write 写第一章，"
    "之后用 write 的 append=true 追加后续章节，不要一次写完整篇。\n"
    "已写入文件的内容不会保留在对话上下文里；需要引用前面章节时，用 read 读回相关部分。"
)
INTERRUPTED_NOTE = "（用户中断了这一轮，上面的回答没有写完）"
FAILED_NOTE_PREFIX = "（上一次生成请求失败："
FAILED_NOTE_SUFFIX = "）"
FAILURE_KEEP = 200  # 失败原因只留前 200 字（toApiMessage）

PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}
PERM_LABEL = {"off": "关闭", "read": "只读", "write": "可写", "full": "完全"}

NOTICE_SUFFIX = "请只使用当前可用的工具；此前不可用的工具现在可能可用，反之亦然。）"

MAX_REASONING = 20000                                  # pure.js:9
REASONING_TRUNCATE_NOTE = "\n…（思考过长，已截断）"      # pure.js:26


# ---------------------------------------------------------------- 文本清理


def cap_reasoning(text: str) -> str:
    """思考过长就截断并加固定尾注（`pure.js:24` 的等价实现）。"""
    value = str(text or "")
    if len(value) > MAX_REASONING:
        return value[:MAX_REASONING] + REASONING_TRUNCATE_NOTE
    return value


def _strip_think_prefix(text: str) -> str | None:
    """剥掉开头的 `</?think>`（允许前后空白）；没有就返回 None。

    对应 `pure.js:16` 的 `/^\\s*<\\/?think>\\s*/i`（大小写不敏感）。
    """
    lower = text.lower()
    index = 0
    total = len(lower)
    while index < total and lower[index].isspace():
        index += 1
    if lower.startswith("</think>", index):
        index += len("</think>")
    elif lower.startswith("<think>", index):
        index += len("<think>")
    else:
        return None
    while index < total and lower[index].isspace():
        index += 1
    return text[index:]


def sanitize_answer(text: str) -> str:
    """去掉漏进正文的 think 残片与前导空白（`pure.js:11` 的等价实现）。"""
    value = str(text or "")
    for _ in range(4):
        stripped = _strip_think_prefix(value)
        if stripped is None:
            break
        value = stripped
    return value.lstrip()


# ---------------------------------------------------------------- system


@dataclass(frozen=True)
class PromptInput:
    """`build_system()` 的全部输入。

    字段名与 `tests/fixtures/agent/prompt/*.json` 的 `input` 一一对应，
    因此用例可以直接 `PromptInput(**case["input"])`。
    """

    model_prompt: str = ""        # 模型卡上的 system_prompt（会 trim）
    user_system: str = ""         # settings.system（不 trim）
    perm: str = "off"             # convPerm()：**原始**档位，不是 effectivePerm()
    workspace_folder: str = ""    # ws().folder
    include_listing: bool = False  # ws().includeListing
    dir_listing: str = ""         # 已取好的目录清单文本（空 = 不注入）
    workspace_note: str = ""      # toolCfg.workspace_note（仅在没有 folder 时生效）
    sys_override: bool = False    # settings.sysOverride
    sys_override_text: str = ""   # settings.sysOverrideText

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "PromptInput":
        """从会话/配置文件形状的 mapping 构造；缺键用默认值，未知键忽略。"""
        return cls(
            model_prompt=str(data.get("model_prompt") or ""),
            user_system=str(data.get("user_system") or ""),
            perm=str(data.get("perm") or "off"),
            workspace_folder=str(data.get("workspace_folder") or ""),
            include_listing=bool(data.get("include_listing")),
            dir_listing=str(data.get("dir_listing") or ""),
            workspace_note=str(data.get("workspace_note") or ""),
            sys_override=bool(data.get("sys_override")),
            sys_override_text=str(data.get("sys_override_text") or ""),
        )


def build_system(inp: PromptInput, *, ignore_override: bool = False) -> str:
    """组装 system 提示词。

    `ignore_override=True` 对应设置页的"填入当前 buildSystem 输出"预览：
    即使开了接管也走内置组装，避免把接管文本喂回自己。
    """
    if not ignore_override and inp.sys_override:
        return str(inp.sys_override_text or "").strip()

    parts: list[str] = []
    model_prompt = str(inp.model_prompt or "").strip()
    if model_prompt:
        parts.append(model_prompt)
    if inp.user_system:
        parts.append(inp.user_system)

    perm = str(inp.perm or "off")
    if perm != "off":
        if inp.workspace_folder:
            if inp.include_listing and inp.dir_listing:
                parts.append(DIRECTORY_HEADER + inp.dir_listing)
        elif inp.workspace_note:
            parts.append(WORKSPACE_NOTE_PREFIX + inp.workspace_note)

    if perm in ("write", "full"):
        parts.append(CHAPTER_HINT)

    return SEP.join(parts)


# ---------------------------------------------------------------- 历史消息


def to_api_message(message: Mapping[str, Any],
                   image_resolver: Any = None) -> dict[str, Any]:
    """会话里的一条消息 → 聊天 API 的形状。

    与 `render-msg.js:324` 等价，包含两种历史占位（中断 / 失败）的改写：
    模型必须知道"这一轮没说完"或"上一次请求挂了"，否则历史里会出现莫名的半截回答。

    `image_resolver` 是可选注入（`attachment_id -> data URL`），由调用方提供，保持本模块
    不碰 IO；新会话存 `attachment_ids` + 页面 URL，旧会话仍可能存 data URL。
    """
    role = str(message.get("role") or "")
    content = message.get("content")
    if content is None:
        content = ""
    elif not isinstance(content, str):
        # 会话里的 content 恒为字符串；真出现别的类型（历史脏数据）也只当文本用
        content = str(content)

    if role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.get("tool_call_id", ""),
            "content": content,
        }

    if role == "assistant" and message.get("interrupted"):
        base = content.strip()
        return {"role": "assistant", "content": base + SEP + INTERRUPTED_NOTE if base else INTERRUPTED_NOTE}

    if role == "assistant" and message.get("failed"):
        failure = str(message.get("failure") or "")[:FAILURE_KEEP]
        base = content.strip()
        note = FAILED_NOTE_PREFIX + failure + FAILED_NOTE_SUFFIX
        return {"role": "assistant", "content": base + SEP + note if base else note}

    if role == "assistant" and message.get("tool_calls"):
        return {
            "role": "assistant",
            "content": content,
            "tool_calls": list(message.get("tool_calls") or ()),
        }

    attachment_ids = message.get("attachment_ids") or ()
    if attachment_ids and image_resolver is not None:
        # 新格式：会话里只存附件 id，真正发给模型前才编码。
        images: list[str] = []
        for ident in attachment_ids:
            try:
                url = image_resolver(ident)
            except Exception:  # noqa: BLE001 - 坏附件不能拖垮整轮
                url = None
            if url:
                images.append(str(url))
    else:
        # 旧格式（data URL）或调用方没给 resolver 时保持原样。
        images = message.get("images") or ()
    if not images:
        return {"role": role, "content": content}

    parts: list[dict[str, Any]] = []
    if content:
        parts.append({"type": "text", "text": content})
    for url in images:
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return {"role": role, "content": parts}


def ctx_cut(messages: Sequence[Any], summary_up_to: int) -> int:
    """裁剪点：把会话里记的 `summaryUpTo` 夹回 `[0, len]`（坏数据不会让请求变成空历史）。"""
    total = len(messages)
    try:
        cut = int(summary_up_to or 0)
    except (TypeError, ValueError):
        cut = 0
    return max(0, min(cut, total))


def assemble(
    *,
    system: str = "",
    summary: str = "",
    perm_note: str = "",
    history: Sequence[Mapping[str, Any]] = (),
    summary_up_to: int = 0,
    turn_msgs: Sequence[Mapping[str, Any]] = (),
    image_resolver: Any = None,
) -> list[dict[str, Any]]:
    """拼出最终请求的 `messages`。

    顺序固定：system（0 或 1 条）→ 摘要之后的真实历史 → 本轮临时消息。
    `turn_msgs` 是"【系统提醒】"这类只在本次请求里出现的 user 消息，不写进会话。

    注意 system 只能在第 0 条（Qwen 模板会直接报 `System message must be at the beginning`），
    所以摘要与权限提醒都并进这唯一一条，绝不新增第二条 system。
    """
    summary_part = (SUMMARY_PREFIX + summary) if summary else ""
    sys_text = SEP.join(x for x in (system, summary_part) if x)
    sys_content = SEP.join(x for x in (sys_text, perm_note) if x)

    out: list[dict[str, Any]] = []
    if sys_content:
        out.append({"role": "system", "content": sys_content})
    cut = ctx_cut(history, summary_up_to)
    out.extend(to_api_message(m, image_resolver) for m in history[cut:])
    out.extend(dict(m) for m in turn_msgs)
    return out


# ---------------------------------------------------------------- 权限提醒


# 文本附件：与 `events-input.js:6-14` 的 CODE_LANG / fence() 逐字等价。
# 迁移时这里是**内容拼装**，必须和浏览器拼出一样的字符串，否则模型看到的东西就变了。
CODE_LANG = {
    "py": "python", "js": "js", "ts": "ts", "json": "json", "c": "c", "h": "c",
    "cpp": "cpp", "hpp": "cpp", "cs": "csharp", "java": "java", "go": "go", "rs": "rust",
    "sql": "sql", "html": "html", "css": "css", "ps1": "powershell", "sh": "bash",
    "bat": "bat", "yml": "yaml", "yaml": "yaml", "ini": "ini", "toml": "toml",
    "md": "markdown",
}
FENCE_REPLACEMENT = "ʼʼʼ"      # U+02BC × 3：正文里的 ``` 换成它，避免提前闭合围栏
ATTACH_TEMPLATE = "\n\n【附件：{name}】\n{fenced}"
MAX_FILE_BYTES = 400 * 1024     # 与前端 `f.size > 400 * 1024` 同口径（UTF-8 字节）
MAX_FILES = 8


def fence(text: str, lang: str = "") -> str:
    """把文本包进代码围栏；正文里已有的 ``` 先替换掉（`events-input.js:11`）。

    旧 JS 是 `body.replace(/\n$/, "")`：**只去掉一个**末尾换行，不是 `rstrip("\n")`。
    """
    body = str(text or "").replace("```", FENCE_REPLACEMENT)
    if body.endswith("\n"):
        body = body[:-1]
    return "```" + str(lang or "") + "\n" + body + "\n```"


def attach_files(content: str, files: Sequence[Mapping[str, Any]]) -> str:
    """把文本附件拼进用户消息，格式与旧路径逐字一致：

        {内容}\\n\\n【附件：名字】\\n```lang\\n正文\\n```

    超过 `MAX_FILES` 的忽略，单文件超限抛 ValueError（由调用方转 400）。
    """
    out = str(content or "")
    for item in list(files or ())[:MAX_FILES]:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip() or "附件"
        body = item.get("text")
        body = body if isinstance(body, str) else ""
        if len(body.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError(f"附件 {name} 太大（上限 {MAX_FILE_BYTES // 1024} KB）")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        out += ATTACH_TEMPLATE.format(name=name, fenced=fence(body, CODE_LANG.get(ext, "")))
    return out


def permission_signature(perm: str, tool_names: Sequence[str], *,
                         trust: str = "", ask: str = "", limits: Mapping[str, Any] | None = None) -> str:
    """「权限 + 工具名单」的会话签名（工具名排序，键序固定）。

    只传 `perm` / `tool_names` 时输出与迁移前（`tools.js:22`）逐字一致，`notices.json`
    的冻结基线因此不变。服务端运行时额外传入信任等级 / 询问模式 / 每工具限额——
    它们不影响「要不要提醒模型」（`permission_notice` 仍只比 perm 与 tools），但会让
    `conv.toolsSig` 在信任策略变化时也失效，从而重置「已问过」。
    """
    payload: dict[str, Any] = {"perm": str(perm or ""), "tools": sorted(tool_names or ())}
    if trust:
        payload["trust"] = str(trust)
    if ask:
        payload["ask"] = str(ask)
    if limits:
        normalized: dict[str, Any] = {}
        for key in sorted(limits, key=str):
            try:
                normalized[str(key)] = int(limits[key])
            except (TypeError, ValueError):
                normalized[str(key)] = str(limits[key])
        payload["limits"] = normalized
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def permission_notice(prev_sig: str, next_sig: str) -> str:
    """两个签名 → 一句给模型看的权限变更提醒；没有变化或签名坏了返回空串。

    与 `pure.js:206` `permissionNoticeFromSignatures()` 等价，兼容历史上的数组形状
    `[perm, tools]`（老版本把数组直接塞进来，导致 `prev.perm` 全是 undefined，模型永远收不到提醒）。
    """
    prev = _parse_signature(prev_sig)
    nxt = _parse_signature(next_sig)
    if prev is None or nxt is None:
        return ""
    return _notice(
        perm=str(prev.get("perm") or ""),
        prev_tools=_names(prev.get("tools")),
        next_perm=str(nxt.get("perm") or ""),
        next_tools=_names(nxt.get("tools")),
    )


def _parse_signature(raw: Any) -> dict[str, Any] | None:
    """签名 JSON → {perm, tools}；坏 JSON / 非对象返回 None。"""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if isinstance(value, list):
        # 兼容老形状 [perm, tools]
        value = {"perm": value[0] if len(value) > 0 else None,
                 "tools": value[1] if len(value) > 1 else None}
    if isinstance(value, dict):
        return value
    return None


def _names(raw: Any) -> list[str]:
    """工具名单归一化成字符串列表（保持原顺序，顺序本身参与"有没有变化"的比较）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(x) for x in raw]


def _notice(*, perm: str, prev_tools: list[str], next_perm: str, next_tools: list[str]) -> str:
    perm_changed = perm != next_perm
    tools_changed = prev_tools != next_tools
    if not perm_changed and not tools_changed:
        return ""

    up = PERM_RANK.get(next_perm, 0) > PERM_RANK.get(perm, 0)
    if tools_changed and not perm_changed:
        direction = "已更新"
    else:
        direction = "已提升" if up else "已降低"
    label = PERM_LABEL.get(next_perm) or (next_perm or "未知")

    text = "（系统提示：本会话工具权限" + direction + "为「" + label + "」。"
    if next_tools:
        text += "当前可用工具：" + "、".join(next_tools) + "。"
    else:
        text += "当前没有可用工具。"
    removed = [t for t in prev_tools if t not in next_tools]
    added = [t for t in next_tools if t not in prev_tools]
    if removed:
        text += "以下工具已不可用：" + "、".join(removed) + "。"
    if added:
        text += "新增可用工具：" + "、".join(added) + "。"
    return text + NOTICE_SUFFIX
