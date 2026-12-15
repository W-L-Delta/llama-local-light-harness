# -*- coding: utf-8 -*-
"""前端模块化守卫：全局重名 / 加载顺序 / 模块同步。

背景（§11.2）：聊天页和控制台都是 classic script，共享全局作用域，靠 HTML 里的
<script> 顺序维系。这种结构有两个具体风险，这里都做成可回归的检查：

1. **跨文件重名**：两个文件都 `const X` → 后者静默覆盖前者（或直接报错）。
2. **不同步**：新增前端模块必须同时改 HTML 与同步/安装清单，漏一处就会出现
   「本地能跑、装完少文件」（同步走 `scripts/sync-install.ps1` 的整目录复制 +
   排除规则；旧的 `scripts/linux/26-update-ui.sh` 已随 P2 死脚本清理删除）。

只做静态分析，不需要浏览器。
"""
import fnmatch
import re
import unittest
from pathlib import Path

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
SELF_ISOLATED = {"skins.js", "i18n.js", "init.js", "theme-boot.js"}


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
    """按 HTML 里的出现顺序返回 (url, 磁盘路径)。"""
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
        """拆出来的模块必须真的被 HTML 加载 —— 只加文件不加 <script> 会静默不生效。"""
        pairs = [
            (ROOT / "web" / "assets" / "chat", ROOT / "web" / "chat.html", "/assets/chat/"),
            (ROOT / "panel" / "assets" / "ui", ROOT / "panel" / "ui.html", "/ui-assets/ui/"),
        ]
        for folder, page, prefix in pairs:
            html = page.read_text(encoding="utf-8")
            missing = []
            for path in sorted(folder.glob("*.js")):
                if path.name in SELF_ISOLATED:
                    continue
                if f"{prefix}{path.name}" not in html:
                    missing.append(path.name)
            self.assertEqual(missing, [], f"{page.name} 没有引用：{missing}")

    def test_every_module_is_wrapped(self):
        """每个模块都必须包进 IIFE 并带显式导出清单（§11.2 的命名空间化）。"""
        chat = ROOT / "web" / "assets" / "chat"
        offenders = []
        for path in sorted(chat.glob("*.js")):
            if path.name in SELF_ISOLATED:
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
            rel = "web/assets/" + url[len("/assets/"):]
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
        """§11.2 的取舍：不引入构建。出现 import/export 说明有人改成了 ES module，
        那会破坏 WebView2/browser 下「直接拷贝文件即可运行」的部署方式。"""
        offenders = []
        for path in sorted((ROOT / "web" / "assets" / "chat").glob("*.js")):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"^\s*(import\s+[\w{*]|export\s+(default|const|function|class)\b)", line):
                    offenders.append(f"{path.name}:{i}: {line.strip()[:60]}")
        self.assertEqual(offenders, [], "聊天页应保持 classic script：\n  " + "\n  ".join(offenders))


if __name__ == "__main__":
    unittest.main()
