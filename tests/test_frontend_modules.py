# -*- coding: utf-8 -*-
"""前端模块化守卫：全局重名 / 加载顺序 / 模块同步。

对话页只有一个 `type="module"` 入口 `web/assets/chat/main.js`（纯副作用 import 图），
叶子模块仍是 IIFE + 显式 window 导出清单；控制台仍是其 classic `<script>` 顺序。
这里把可回归的风险做成检查：

1. **跨文件重名**：两个文件都 `const X` → 后者静默覆盖前者（或直接报错）。
2. **不同步**：新增前端模块必须同时加入加载图/HTML 与同步/安装清单，漏一处就会出现
   「本地能跑、装完少文件」（同步走 `scripts/sync-install.ps1` 的整目录复制 +
   排除规则；旧的 `scripts/linux/26-update-ui.sh` 已随 P2 死脚本清理删除）。

只做静态分析，不需要浏览器。
"""
import fnmatch
import re
import unittest
from pathlib import Path

try:  # 兼容 `python -m unittest tests.xxx` 与 `discover -s tests` 两种入口
    from _chat_assets import loaded_scripts, loaded_urls, main_imports, script_tags, url_to_path
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._chat_assets import loaded_scripts, loaded_urls, main_imports, script_tags, url_to_path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT_SRC = re.compile(r'<script[^>]+src="(/assets/[^"]+)"')
DECL = re.compile(
    r"^[ \t]*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
    r"|^[ \t]*(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
)

# 去掉行注释与字符串字面量，避免把里面的花括号/关键字算进去
_STRINGS = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`\\]|\\.)*`")


def _clean(line: str) -> str:
    line = _STRINGS.sub("''", line)
    idx = line.find("//")
    return line[:idx] if idx >= 0 else line


def module_body(path: Path) -> list:
    """模块正文：剥掉 `(function () { ... })();` 包壳（没包壳就原样返回）。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) >= 2 and lines[0].strip() == "(function () {" and lines[-1].strip() == "})();":
        return lines[1:-1]
    return lines


def declared_names(path: Path) -> dict:
    """模块顶层的声明（花括号深度 0）名字 -> 行号。

    这些文件有「整块缩进 2 空格」的书写风格，所以不能靠缩进判断层级，
    必须按花括号深度判断——否则会把函数体内的声明误判成全局。
    文件包进 IIFE 之后，顶层声明在剥壳后的第 0 层。
    """
    out = {}
    depth = 0
    for i, raw in enumerate(module_body(path), 1):
        line = _clean(raw)
        if depth == 0:
            m = DECL.match(line)
            if m:
                name = m.group(1) or m.group(2)
                out.setdefault(name, i)
        depth += line.count("{") - line.count("}")
        if depth < 0:
            depth = 0
    return out


# IIFE 化的两个约定：包裹形式 + 显式导出清单
_WRAPPED_HEAD = "(function () {"
_WRAPPED_TAIL = "})();"
_EXPORT_MARK = "// ---- 显式导出"
EXPORT_ASSIGN = re.compile(r'^  window\.([A-Za-z_$][\w$]*)\s*=\s*\1;')
EXPORT_DEFINE = re.compile(r'^  Object\.defineProperty\(window,\s*"([A-Za-z_$][\w$]*)"')

# 这些文件本身就是一个完整闭包（主题引擎 / 词条表 / 启动脚本 / 首屏配色），不需要再包
# theme-boot.js 还要在 <head> 里同步跑完，也不能等别的模块，所以不套统一的 IIFE + 导出清单
SELF_ISOLATED = {"skins.js", "i18n.js", "i18n-context.js", "init.js", "theme-boot.js"}
# main.js 是唯一的 ES module 入口（只有 import 语句，见 test_chat_entry_is_explicit_es_module_graph），不套 IIFE
MODULE_ENTRIES = {"main.js"}


def is_wrapped(path: Path) -> bool:
    lines = path.read_text(encoding="utf-8").splitlines()
    return bool(lines) and lines[0].strip() == _WRAPPED_HEAD and lines[-1].strip() == _WRAPPED_TAIL


def exported_names(path: Path) -> dict:
    """显式导出清单里的名字 -> 行号（只认 IIFE 顶层的两空格缩进）。"""
    out = {}
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = EXPORT_ASSIGN.match(line) or EXPORT_DEFINE.match(line)
        if m:
            out.setdefault(m.group(1), i)
    return out


def page_scripts(html: Path) -> list:
    """按实际加载顺序返回 (url, 磁盘路径)。

    对话页：chat.html 只有 theme-boot（首屏经典脚本）与 main.js（module 入口），
    其余模块由 main.js 的静态 import 图展开；控制台仍按 ui.html 的 <script> 顺序。
    """
    if html.resolve() == (ROOT / "web" / "chat.html").resolve():
        return loaded_scripts(html)
    text = html.read_text(encoding="utf-8")
    out = []
    for url in SCRIPT_SRC.findall(text):
        if not url.startswith("/assets/") or not url.endswith(".js"):
            continue          # vendor / katex 之类不算
        rel = url[len("/assets/"):]
        out.append((url, ROOT / "web" / "assets" / rel))
    return out


class ChatGlobalsTest(unittest.TestCase):
    def test_no_duplicate_top_level_names(self):
        owners = {}
        dupes = []
        for url, path in page_scripts(ROOT / "web" / "chat.html"):
            if not url.startswith("/assets/"):
                continue          # 共享控制台脚本由 ConsoleGlobalsTest/前端引用守卫负责
            if not path.exists():
                self.fail(f"chat.html 引用了不存在的脚本：{url}")
            for name, lineno in declared_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "聊天页跨文件重名：\n  " + "\n  ".join(dupes))

    def test_every_module_is_referenced_by_html(self):
        """拆出来的模块必须真的被页面加载（对话页：HTML 标签或 main.js 的 import 图）。"""
        loaded = {path.resolve() for _url, path in page_scripts(ROOT / "web" / "chat.html")}
        ui_html = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        ui_urls = re.findall(r'<script[^>]+src="(/ui-assets/[^"]+)"', ui_html)
        loaded |= {(ROOT / "panel" / "assets" / url[len("/ui-assets/"):]).resolve()
                   for url in ui_urls}
        missing = []
        for folder in (ROOT / "web" / "assets" / "chat", ROOT / "panel" / "assets" / "ui"):
            for path in sorted(folder.glob("*.js")):
                if path.resolve() not in loaded:
                    missing.append(f"{folder.name}/{path.name}")
        self.assertEqual(missing, [], f"页面没有加载这些模块：{missing}")

    def test_every_module_is_wrapped(self):
        """每个模块都必须包进 IIFE 并带显式导出清单（§11.2 的命名空间化）。"""
        chat = ROOT / "web" / "assets" / "chat"
        offenders = []
        for path in sorted(chat.glob("*.js")):
            if path.name in SELF_ISOLATED or path.name in MODULE_ENTRIES:
                continue
            text = path.read_text(encoding="utf-8")
            if not is_wrapped(path):
                offenders.append(f"{path.name}: 没包 `(function () {{ ... }})();`")
            elif _EXPORT_MARK not in text:
                offenders.append(f"{path.name}: 缺少显式导出清单")
            elif not exported_names(path):
                offenders.append(f"{path.name}: 导出清单是空的")
        self.assertEqual(offenders, [], "模块没按约定隔离：\n  " + "\n  ".join(offenders))

    def test_exports_are_unique_across_files(self):
        """导出清单是新的「全局表面」：同名导出会互相覆盖，必须唯一。"""
        chat = ROOT / "web" / "assets" / "chat"
        owners, dupes = {}, []
        for path in sorted(chat.glob("*.js")):
            for name, lineno in exported_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "导出重名：\n  " + "\n  ".join(dupes))

    def test_policy_loads_before_tools(self):
        urls = [u for u, _ in page_scripts(ROOT / "web" / "chat.html")]
        self.assertIn("/assets/chat/tools-policy.js", urls)
        self.assertLess(urls.index("/assets/chat/tools-policy.js"),
                        urls.index("/assets/chat/tools.js"),
                        "tools-policy.js 必须在 tools.js 之前加载")

    def test_chat_entry_is_explicit_es_module_graph(self):
        """对话页只有一个 ES module 入口；依赖顺序集中在 main.js 的静态 import 里。"""
        tags = script_tags(ROOT / "web" / "chat.html")
        modules = [src for src, is_module in tags if is_module]
        self.assertEqual(modules, ["/assets/chat/main.js"],
                         "对话页应只有一个 type=module 入口")
        self.assertIn("/assets/chat/theme-boot.js", [src for src, m in tags if not m])
        entry = url_to_path("/assets/chat/main.js").read_text(encoding="utf-8")
        self.assertIn("import \"./core.js\";", entry)
        self.assertIn("import \"../../ui-assets/ui/dropdown.js\";", entry)
        self.assertIn("import \"./init.js\";", entry)
        imports = main_imports()
        self.assertEqual(len(imports), len(set(imports)), "main.js 里不应重复 import")
        for url in imports:
            self.assertTrue(url_to_path(url).is_file(), "import 目标不存在：" + url)
        order = loaded_urls(ROOT / "web" / "chat.html")
        for before, after in (
            ("/assets/i18n.js", "/assets/chat/i18n.js"),
            ("/assets/chat/i18n.js", "/assets/chat/i18n-context.js"),
            ("/assets/chat/pure.js", "/assets/chat/core.js"),
            ("/assets/chat/core.js", "/assets/chat/markdown.js"),
            ("/assets/chat/markdown.js", "/assets/chat/render-msg.js"),
            ("/assets/chat/core.js", "/assets/chat/dialogs.js"),
            ("/assets/chat/dialogs.js", "/assets/chat/state.js"),
            ("/assets/chat/render-ctx.js", "/assets/chat/render-meta.js"),
            ("/assets/chat/render-meta.js", "/assets/chat/render-msg.js"),
            ("/assets/chat/settings-markup.js", "/assets/chat/events-settings.js"),
            ("/assets/chat/dialogs.js", "/assets/chat/context-view.js"),
            ("/assets/chat/context-view.js", "/assets/chat/context-panel.js"),
            ("/assets/chat/render-ctx.js", "/assets/chat/context-panel.js"),
            ("/assets/chat/context-panel.js", "/assets/chat/init.js"),
            ("/assets/chat/render.js", "/assets/chat/init.js"),
            ("/assets/chat/init.js", "/assets/chat/skins.js"),
            ("/assets/chat/core.js", "/assets/chat/events.js"),
            ("/assets/chat/agent-status.js", "/assets/chat/agent-events-v2.js"),
            ("/assets/chat/agent-events-v2.js", "/assets/chat/agent-render.js"),
        ):
            self.assertLess(order.index(before), order.index(after),
                            f"{before} 应在 {after} 之前加载")

    def test_split_leaf_modules_keep_their_public_exports(self):
        """拆分出的叶子模块只通过显式 window 导出暴露原公开名，调用方无需改。"""
        chat = ROOT / "web" / "assets" / "chat"
        expected = {
            "markdown.js": ("unescMath", "renderMath", "stashMath", "buildThink",
                            "looksLikePath", "autoWrapBareMath", "md",
                            "MATH_ENTITIES", "LATEX_CMD"),
            "render-meta.js": ("copyText", "appendMsgMeta", "appendUserMeta",
                               "appendInterruptedMark", "failureNote", "appendFailureMark",
                               "enhanceCode", "toApiMessage"),
            "settings-markup.js": ("SETTINGS_MARKUP",),
            "context-view.js": ("ContextView",),
            "context-panel.js": ("ContextPanel",),
        }
        for fname, names in expected.items():
            text = (chat / fname).read_text(encoding="utf-8")
            for name in names:
                self.assertIn(f"  window.{name} = {name};", text, f"{fname} 缺少导出 {name}")
        # 公开名的归属：旧的 core/render-msg/events-settings 不再重复导出（跨文件导出唯一性已另测）。
        core = (chat / "core.js").read_text(encoding="utf-8")
        self.assertNotIn("  window.md = md;", core)
        self.assertNotIn("  window.unescMath = unescMath;", core)
        render_msg = (chat / "render-msg.js").read_text(encoding="utf-8")
        self.assertNotIn("  window.appendUserMeta = appendUserMeta;", render_msg)
        self.assertNotIn("  window.enhanceCode = enhanceCode;", render_msg)
        settings = (chat / "events-settings.js").read_text(encoding="utf-8")
        self.assertIn("setMask.innerHTML = SETTINGS_MARKUP;", settings)

    def test_chat_modules_are_covered_by_sync_install(self):
        """聊天页用到的每个脚本都要能被同步/安装清单覆盖。

        安装目录更新走 `scripts/sync-install.ps1`：它按 `$roots` 整目录复制（web 在内），
        再按 `$skipDirs` / `$skipFiles` 排除运行时数据。这里锁两件事：
        - chat.html 引用的脚本都真实存在；
        - sync-install.ps1 的 roots 含 web，且排除规则不会跳过任何聊天模块。
        （旧 `26-update-ui.sh` 已删除，见模块 docstring；不再依赖它。）
        """
        script = ROOT / "scripts" / "sync-install.ps1"
        text = script.read_text(encoding="utf-8")
        roots_m = re.search(r"\$roots\s*=\s*@\(([^)]*)\)", text, re.S)
        self.assertIsNotNone(roots_m, "sync-install.ps1 里找不到 $roots 清单")
        roots = re.findall(r"'([^']+)'", roots_m.group(1))
        self.assertIn("web", roots, "sync-install.ps1 的 $roots 必须包含 web")
        dirs_m = re.search(r"\$skipDirs\s*=\s*@\(([^)]*)\)", text, re.S)
        files_m = re.search(r"\$skipFiles\s*=\s*@\(([^)]*)\)", text, re.S)
        skip_dirs = set(re.findall(r"'([^']+)'", dirs_m.group(1))) if dirs_m else set()
        skip_files = re.findall(r"'([^']+)'", files_m.group(1)) if files_m else []

        problems = []
        modules = page_scripts(ROOT / "web" / "chat.html")
        self.assertGreaterEqual(len(modules), 20, "聊天页脚本清单突然变少，检查 chat.html 读对没有")
        for url, path in modules:
            if url.startswith("/assets/"):
                rel = "web/assets/" + url[len("/assets/"):]
            elif url.startswith("/ui-assets/"):
                rel = "panel/assets/" + url[len("/ui-assets/"):]
            else:
                problems.append(f"{url}: 未知脚本前缀")
                continue
            if not path.exists():
                problems.append(f"{rel}: 磁盘上不存在")
                continue
            parts = rel.split("/")
            # sync-install 的 skipDirs：单段名任意层级、带 / 的按相对路径前缀
            for d in skip_dirs:
                if "/" in d or "\\" in d:
                    prefix = d.replace("\\", "/")
                    if rel == prefix or rel.startswith(prefix + "/"):
                        problems.append(f"{rel}: 被 skipDirs 前缀 {d!r} 排除")
                elif d in parts[:-1]:
                    problems.append(f"{rel}: 被 skipDirs {d!r} 排除")
            for pat in skip_files:
                if fnmatch.fnmatch(parts[-1], pat):
                    problems.append(f"{rel}: 被 skipFiles {pat!r} 排除")
        self.assertEqual(problems, [], "sync-install.ps1 不会同步这些聊天模块：\n  " + "\n  ".join(problems))


class ConsoleGlobalsTest(unittest.TestCase):
    def test_no_duplicate_top_level_names(self):
        html = ROOT / "panel" / "ui.html"
        text = html.read_text(encoding="utf-8")
        urls = [u for u in SCRIPT_SRC.findall(text) if u.startswith("/ui-assets/")]
        owners, dupes = {}, []
        for url in urls:
            path = ROOT / "panel" / "assets" / url[len("/ui-assets/"):]
            if not path.exists():
                self.fail(f"ui.html 引用了不存在的脚本：{url}")
            for name, lineno in declared_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "控制台跨文件重名：\n  " + "\n  ".join(dupes))


class SharedInvariantsTest(unittest.TestCase):
    def test_chat_and_console_pages_have_distinct_dollar(self):
        """$ 在 chat 是 getElementById、console 是 querySelector —— 两边语义不同，不能混。"""
        chat_core = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
        ui_core = (ROOT / "panel" / "assets" / "ui" / "core.js").read_text(encoding="utf-8")
        self.assertIn("getElementById", chat_core)
        self.assertIn("querySelector", ui_core)

    def test_chat_files_stay_classic_scripts(self):
        """除唯一的 module 入口 main.js 外，叶子模块不得出现 import/export。

        无构建步骤的取舍不变：叶子 IIFE 可直接拷贝运行、也可被 Node vm 测试加载；
        页面只通过 main.js 的原生 ES module import 图决定加载顺序。"""
        offenders = []
        for path in sorted((ROOT / "web" / "assets" / "chat").glob("*.js")):
            if path.name in MODULE_ENTRIES:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"^\s*(import\s+[\w{*]|export\s+(default|const|function|class)\b)", line):
                    offenders.append(f"{path.name}:{i}: {line.strip()[:60]}")
        self.assertEqual(offenders, [], "聊天页叶子模块应保持 classic IIFE：\n  " + "\n  ".join(offenders))

    def test_chat_entry_only_contains_side_effect_imports(self):
        """main.js 只做依赖排序：不能偷偷长出逻辑。"""
        text = url_to_path("/assets/chat/main.js").read_text(encoding="utf-8")
        code = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("//"):
                continue
            code.append(s)
        self.assertTrue(code, "main.js 是空的")
        self.assertTrue(all(s.startswith("import \"") and s.endswith("\";") for s in code),
                        "main.js 只应包含副作用 import 语句")


if __name__ == "__main__":
    unittest.main()
