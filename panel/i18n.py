"""面板后端的最小 i18n。

只翻译“给用户看的错误/提示”字段，不碰模型内容、日志正文、路径和配置值。
语言来自请求头 X-Llama-Lang（前端 i18n.js 自动附带）；缺省中文。
"""
from __future__ import annotations

import re

EN = {
    "查询失败": "Query failed",
    "工作区必须是绝对路径": "Workspace must be an absolute path",
    "ui.html 缺失": "ui.html is missing",
    "web\\chat.html 缺失": "web/chat.html is missing",
    "找不到 chat-app\\tlh.exe": "chat-app\\tlh.exe was not found",
    "文件不存在或不是 .gguf：": "File does not exist or is not .gguf: ",
    "已有操作在进行中，请稍候": "Another operation is already running; please wait",
    "已有操作在进行中": "Another operation is already running",
    "-ngl 需在 0..256 之间": "-ngl must be between 0 and 256",
    "上下文需在 512..1048576 之间": "Context must be between 512 and 1048576",
    "线程数需在 1..64 之间": "Thread count must be between 1 and 64",
    "并发槽需在 1..16 之间": "Parallel slots must be between 1 and 16",
    "KV cache 类型不支持": "Unsupported KV cache type",
    "temperature 需在 0..2 之间": "temperature must be between 0 and 2",
    "top_p 需在 0..1 之间": "top_p must be between 0 and 1",
    "top_k 需在 0..256 之间": "top_k must be between 0 and 256",
    "repeat_last_n 需在 0..8192 之间": "repeat_last_n must be between 0 and 8192",
    "max_tokens 需在 16..32768 之间": "max_tokens must be between 16 and 32768",
    "启动任务失败": "Failed to start job",
    "启动任务失败（已有操作在进行中）": "Failed to start job (another operation is running)",
    "缺少 enabled 参数": "Missing enabled parameter",
    "llama-server 未运行": "llama-server is not running",
    "拿不到已加载模型": "Could not read the loaded model",
    "file 必须是 .gguf 文件": "file must be a .gguf file",
    "会话数据格式不对：需要 {workspaces: [...]}": "Invalid session data: expected {workspaces: [...]}",
    "缺少 path": "Missing path",
    "只允许打开工作区内的文件": "Only files inside the workspace can be opened",
    "内置槽位不能删除（可以把模型文件换掉）": "Built-in slots cannot be deleted (replace the model file instead)",
    "保留段名不能删除": "Reserved section names cannot be deleted",
    "缺少参数": "Missing parameter",
    "action 只能是 start / stop": "action must be start or stop",
    "启动超时（280 秒），去看 logs 里对应实例的日志": "Start timed out (280 s); check the instance log under logs",
    "请选择模型文件": "Choose a model file",
    "这是视觉投影文件，不能当主模型": "This is a vision projector file, not a main model",
    "缺少文件": "Missing file",
    "sum_threshold 必须是数字": "sum_threshold must be a number",
    "常驻集合是空的，先在控制台勾选要常驻的模型": "The resident set is empty; select models to keep resident in the console",
    "已有操作在进行中，重启任务未启动": "Another operation is running; restart was not started",
    "URL 为空": "URL is empty",
    "只允许 http / https": "Only http / https URLs are allowed",
    "URL 缺少主机名": "URL has no hostname",
    "重定向次数过多": "Too many redirects",
    "搜索词为空": "Search query is empty",
    "抓取失败": "Fetch failed",
    "没有可用的搜索引擎": "No search engine is available",
    "内网访问已拦截": "LAN access is blocked",
    "搜索引擎全部失败（网络或反爬故障，不是「网上没有」）：": "All search engines failed (network or anti-bot issue, not “nothing found”): ",
    "invalid json": "Invalid JSON",
    "JSON body must be object": "JSON body must be an object",
    "forbidden": "Forbidden",
    "not found": "Not found",
    "已取消": "Cancelled",
    "当前无桌面会话，请手填路径": "No desktop session is available; enter the path manually",
    "没有可用的文件对话框（zenity / kdialog），请手填路径": "No file dialog is available (zenity / kdialog); enter the path manually",
    "找不到 powershell.exe，无法打开文件选择框，请手填路径": "powershell.exe was not found; cannot open a file dialog. Enter the path manually",
    "文件选择超时，请手填路径": "File selection timed out; enter the path manually",
    "文件选择框没有返回路径，请手填路径": "The file dialog returned no path; enter the path manually",
    "只能选择 .gguf 文件": "Only .gguf files can be selected",
    "模型文件不能为空": "Model file cannot be empty",
    "请选择投影文件": "Choose a projector file",
    "可执行文件不能为空": "Executable path cannot be empty",
    "可执行文件无效": "Invalid executable",
    "请先选择 MTP 草稿文件": "Choose an MTP draft file first",
    "没有找到可自动探测的 llama-server": "No llama-server executable was found automatically",
    "查询版本超时": "Version query timed out",
    "没有输出版本信息": "No version information was returned",
    "请求体必须是 JSON 对象": "Request body must be a JSON object",
    "联网未开启（这张卡没开联网，[web] enabled 也是 false）": "Web access is disabled (this model card and the global [web] switch are off)",
    "请用户在控制台这张卡里打开联网，或把全局联网开关打开": "Enable web access on this model card in the console, or enable it globally",
    "点聊天顶栏的文件夹重新选一个存在的目录": "Use the folder chip at the top of the chat to pick an existing directory",
    "静态资源路径越界": "Static resource path escapes its root",
    "皮肤路径越界": "Skin path escapes its root",
    "皮肤资源只允许落在 web/skins 下": "Skin assets must stay under web/skins",
    "任务状态未按预期变化": "Task state did not change as expected",
    "level 非法": "Invalid level",
    "level 只能是 off / read / write / full": "level must be off / read / write / full",
    "信任等级只能是 conservative / standard / lenient / custom": "Trust level must be conservative / standard / lenient / custom",
    "询问策略只能是 always / kind / risk / never": "Ask policy must be always / kind / risk / never",
    "args 不是合法 JSON": "args is not valid JSON",
    "需要绝对路径": "An absolute path is required",
    "缺少路径": "Missing path",
    "没有可用工作区，拒绝移动": "No usable workspace; refusing to move",
    "源目录不在工作区内，拒绝移动": "Source is outside the workspace; refusing to move",
    "目标目录不在工作区内，拒绝移动": "Destination is outside the workspace; refusing to move",
    "搬走真实目标会留下悬空链接，请直接移动真实目录": "Moving the real target would leave a dangling link; move the real directory instead",
    "源目录是符号链接 / junction，拒绝移动：": "Source is a symlink/junction; refusing to move: ",
    "不能把目录移动到它自己或它的子目录里": "Cannot move a directory into itself or its subdirectory",
    "源目录不存在：": "Source directory does not exist: ",
    "目标已存在：": "Destination already exists: ",
    "没有权限读取: ": "Permission denied reading: ",
    "没有权限读取：": "Permission denied reading: ",
    "不是支持的图片格式（png/jpg/webp/gif/bmp）": "Unsupported image format (png/jpg/webp/gif/bmp)",
    "路径里的 ~用户 无法解析": "Cannot resolve the ~user in the path",
    "需要绝对路径：": "An absolute path is required: ",
    "不能使用文件系统根目录/盘符根：": "Cannot use a filesystem/drive root: ",
    "不能使用用户家目录或其上级目录：": "Cannot use the home directory or an ancestor: ",
    "无法创建目录": "Cannot create directory",
    "创建目录失败：": "Failed to create directory: ",
    "配置里是 Windows 路径（{raw}），当前系统不是 Windows，已回落到家目录": "Configuration contains a Windows path, but this system is not Windows; falling back to the home directory",
    "已请求浏览器打开: ": "Requested browser open: ",
    "打开浏览器失败: ": "Failed to open browser: ",
    "备份会话失败：": "Failed to back up sessions: ",
}

# 动态前缀：保留冒号后的模型名/路径，只译固定前缀。
PREFIXES = [
    ("工作区目录不存在：", "Workspace directory does not exist: "),
    ("工作区路径无法解析：", "Cannot resolve workspace path: "),
    ("无法展开用户目录：", "Cannot expand home directory: "),
    ("文件不存在：", "File does not exist: "),
    ("模型文件不存在或不是 .gguf：", "Model file does not exist or is not .gguf: "),
    ("投影文件不存在：", "Projector file does not exist: "),
    ("未知模型：", "Unknown model: "),
    ("未知文件类型：", "Unknown file type: "),
    ("文件选择框启动失败：", "Failed to start the file dialog: "),
    ("选择的文件不存在：", "Selected file does not exist: "),
    ("投影文件不存在或不是 .gguf：", "Projector file does not exist or is not .gguf: "),
    ("投影与模型名不匹配：", "Projector name does not match the model: "),
    ("找不到 llama-server 可执行文件：", "llama-server executable not found: "),
    ("可执行文件必须是 .exe：", "Executable must be a .exe file: "),
    ("文件不可执行：", "File is not executable: "),
    ("查询版本失败：", "Version query failed: "),
    ("MTP 草稿文件不存在或不是 .gguf：", "MTP draft file does not exist or is not .gguf: "),
    ("这看起来是投影/Engram 附件，不能当 MTP 草稿文件：", "This looks like a projector/Engram attachment, not an MTP draft file: "),
    ("未知模型槽位：", "Unknown model slot: "),
    ("槽位已存在：", "Slot already exists: "),
    ("没有这个槽位：", "No such slot: "),
    ("skins.json 解析失败: ", "Failed to parse skins.json: "),
    ("打开浏览器失败：", "Failed to open browser: "),
    ("打开文件管理器失败：", "Failed to open file manager: "),
    ("删除失败：", "Delete failed: "),
    ("还有 ", "There are still "),
    ("「", "“"),
]


PATTERNS = [
    (re.compile(r"^「(.+)」这张卡没有开联网$"), "Web access is disabled for model card \u201c{0}\u201d"),
    (re.compile(r"^「(.+)」这张卡的工具上限是 (.+)，不能按 (.+) 执行$"),
     "Model card \u201c{0}\u201d allows tools up to {1}; cannot run at {2}"),
    (re.compile(r"^文件不存在：(.+)$"), "File does not exist: {0}"),
    (re.compile(r"^文件不存在: (.+)$"), "File does not exist: {0}"),
    (re.compile(r"^工作区必须是绝对路径：(.+)$"), "Workspace must be an absolute path: {0}"),
    (re.compile(r"^无法展开用户目录：(.+)$"), "Cannot expand home directory: {0}"),
    (re.compile(r"^工作区目录不存在：(.+)$"), "Workspace directory does not exist: {0}"),
    (re.compile(r"^模型文件不存在或不是 \.gguf：(.+)$"), "Model file does not exist or is not .gguf: {0}"),
    (re.compile(r"^投影文件不存在：(.+)$"), "Projector file does not exist: {0}"),
    (re.compile(r"^投影维度与模型不匹配（(\d+) ≠ (\d+)）：请换与模型配套的投影$"),
     "Projector dimensions do not match the model ({0} ≠ {1}); choose a matching projector"),
    (re.compile(r"^未知模型：(.+)$"), "Unknown model: {0}"),
    (re.compile(r"^未知模型槽位：(.+)$"), "Unknown model slot: {0}"),
    (re.compile(r"^槽位已存在：(.+)$"), "Slot already exists: {0}"),
    (re.compile(r"^没有这个槽位：(.+)$"), "No such slot: {0}"),
    (re.compile(r"^还有 (.+)$"), "There are still {0}"),
    (re.compile(r"^skins\.json 解析失败: (.+)$"), "Failed to parse skins.json: {0}"),
    (re.compile(r"^删除失败：(.+)$"), "Delete failed: {0}"),
    # 这两条原来是 dict 里的「模板键」，但真实消息是 f-string 插值后的
    # 「上限 12 MB」「（write）」——永远匹配不上，英文界面一直是中文（审计 P2-4）。
    (re.compile(r"^图片太大（上限 (\d+) MB）$"), "Image too large (limit {0} MB)"),
]


def localize_tool_result(name: str, result, lang: str = "zh"):
    """只翻译写/改/删的成功回执；文件正文、shell 输出、搜索结果不动。"""
    if lang != "en" or not isinstance(result, dict):
        return result
    if name not in ("write", "edit", "delete"):
        return result
    key = "output" if isinstance(result.get("output"), str) else "result"
    value = result.get(key)
    if not isinstance(value, str):
        return result
    for prefix, repl in (
        ("已写入 ", "Wrote "),
        ("已追加 ", "Appended to "),
        ("已修改 ", "Edited "),
        ("已删除 ", "Deleted "),
    ):
        if value.startswith(prefix):
            value = repl + value[len(prefix):]
            break
    value = re.sub(r"（(\d+) 字符）", r"(\1 chars)", value)
    result[key] = value
    return result


def normalize_lang(value: str | None) -> str:
    raw = (value or "").strip().lower()
    return "en" if raw.startswith("en") else "zh"


def translate(text, lang: str = "zh"):
    """翻译一条用户可见错误；未知文案原样返回，保证不吞信息。"""
    if not isinstance(text, str) or not text or lang != "en":
        return text
    if text in EN:
        return EN[text]
    for prefix, repl in PREFIXES:
        if text.startswith(prefix):
            return repl + text[len(prefix):]
    for pattern, repl in PATTERNS:
        m = pattern.match(text)
        if m:
            return repl.format(*m.groups())
    return text
