# -*- coding: utf-8 -*-
"""模块引用守卫（拆分后最容易踩的坑）：

1. `from X import name` 的每个 name 在目标模块里真的存在（facade 漏导出 / 改名后漏改导入）
2. `api/*.py` 里的 `A.<name>` / `h._<name>` 真的存在（路由依赖 app / Handler 的属性）
3. 函数体里引用的全局名字能解析（拆分时漏 import —— 这类只有跑到那行才 NameError）

这三类问题在 2026-12 的大拆分里都出现过（`time` 漏 import、facade 漏导出、路由属性改名），
所以固化成测试。
"""
import ast
import builtins
import importlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
sys.path.insert(0, str(PANEL))

LOCAL_ROOTS = {
    "config", "core", "trust", "models", "api", "tools", "i18n",
    "ctl", "ops", "httpbase", "modelcards", "modelsidecar", "modelnames",
    # 2026-12-19 拆出的工具 / 模型卡实现模块：from-import 的名字也要逐个存在
    "tools_catalog", "tools_common", "tools_fs", "tools_exec",
    "modelcards_build", "modelcards_roles", "modelcards_fields",
    "modelcards_scan", "modelcards_thinking",
    # agent 包（含 loop_messages / loop_finalize / http_support 等子模块）同样要查
    "agent", "param_meta",
}
BUILTINS = set(dir(builtins)) | {
    "__name__", "__file__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__",
}


def iter_modules():
    for p in sorted(PANEL.rglob("*.py")):
        rel = p.relative_to(PANEL)
        if "__pycache__" in rel.parts:
            continue
        mod = ".".join(rel.with_suffix("").parts)
        if mod == "__init__":
            mod = ""
        yield p, mod


def import_quiet(mod):
    try:
        return importlib.import_module(mod)
    except Exception:  # noqa: BLE001 —— 导入失败由别的检查负责，这里只跳过
        return None


class ImportResolutionTest(unittest.TestCase):
    def test_from_import_names_exist(self):
        missing = []
        checked = 0
        for path, mod in iter_modules():
            if not mod:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                target = node.module or ""
                if node.level:
                    base = mod.rsplit(".", node.level)[0] if mod.count(".") >= node.level else ""
                    target = (base + "." + target).strip(".")
                if target.split(".")[0] not in LOCAL_ROOTS:
                    continue
                target_mod = import_quiet(target) if target else None
                if target_mod is None:
                    continue
                checked += 1
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    if hasattr(target_mod, alias.name):
                        continue
                    # `from core import llama_props` 这类写法会在运行期按需加载子模块；
                    # 单独跑本守卫时父包属性还没挂上，先尝试导入 target.name 再判缺失。
                    sub = f"{target}.{alias.name}"
                    if import_quiet(sub) is None:
                        # 平台专属模块（例如 Windows 的 win_api）会在其它平台导入失败，
                        # 该文件自身的 import 由对应平台 CI 检查，不能误报为名字缺失。
                        if import_quiet(mod) is None:
                            continue
                        missing.append(f"{path.relative_to(PANEL)}:{node.lineno} "
                                       f"{target}.{alias.name}")
        self.assertGreater(checked, 100, "应该检查到上百条本地 import，脚本逻辑可能失效了")
        self.assertEqual(missing, [], "这些 import 的目标名字不存在：\n  " + "\n  ".join(missing))


class ApiAttributeTest(unittest.TestCase):
    def test_api_references_exist(self):
        import app  # noqa: E402

        api_files = sorted((PANEL / "api").glob("*.py"))
        app_names, handler_names = set(), set()
        for p in api_files:
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "A"):
                    app_names.add(node.attr)
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "h"):
                    handler_names.add(node.attr)
        self.assertGreater(len(app_names), 30, "应该扫到几十个 A.xxx 引用")
        bad = [f"A.{n}" for n in sorted(app_names) if not hasattr(app, n)]
        bad += [f"h.{n}" for n in sorted(handler_names)
                if n.startswith("_") and not hasattr(app.Handler, n)]
        self.assertEqual(bad, [], "路由引用的属性不存在：\n  " + "\n  ".join(bad))


def _collect_locals(fn_node, into):
    """Python 的局部变量是静态的：函数里任何位置赋值的名字都算局部。"""
    a = fn_node.args
    for arg in list(getattr(a, "posonlyargs", [])) + a.args + a.kwonlyargs:
        into.add(arg.arg)
    if a.vararg:
        into.add(a.vararg.arg)
    if a.kwarg:
        into.add(a.kwarg.arg)

    class V(ast.NodeVisitor):
        def visit_Name(self, n):
            if isinstance(n.ctx, (ast.Store, ast.Del)):
                into.add(n.id)

        def visit_FunctionDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_AsyncFunctionDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_ClassDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_Import(self, n):
            for al in n.names:
                into.add((al.asname or al.name).split(".")[0])

        def visit_ImportFrom(self, n):
            for al in n.names:
                into.add(al.asname or al.name)

        def visit_ExceptHandler(self, n):
            if n.name:
                into.add(n.name)
            self.generic_visit(n)

        def visit_comprehension(self, n):
            self.visit(n.target)
            self.generic_visit(n)

    V().visit(fn_node)


def _check_undefined(fn_node, outer, module_names, path, modname, problems):
    local = set()
    _collect_locals(fn_node, local)
    visible = set(outer) | local | module_names | BUILTINS

    def walk(node, visible_now):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                _check_undefined(child, set(outer) | local, module_names, path, modname, problems)
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                if child.id not in visible_now:
                    problems.append(f"{path.relative_to(PANEL)}:{child.lineno} "
                                    f"{modname}(): {child.id}")
            walk(child, visible_now)

    walk(fn_node, visible)


class UndefinedGlobalTest(unittest.TestCase):
    def test_no_undefined_globals(self):
        problems = []
        functions = 0
        for path, mod in iter_modules():
            if not mod:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            module_names = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    module_names.add(node.name)
                elif isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            module_names.add(t.id)
                        elif isinstance(t, ast.Tuple):
                            module_names.update(e.id for e in t.elts if isinstance(e, ast.Name))
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    module_names.add(node.target.id)
                elif isinstance(node, ast.Import):
                    for al in node.names:
                        module_names.add((al.asname or al.name).split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for al in node.names:
                        module_names.add(al.asname or al.name)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions += 1
                    _check_undefined(node, set(), module_names, path, mod, problems)
        self.assertGreater(functions, 250, "应该检查到几百个函数")
        self.assertEqual(problems, [], "函数里引用了未定义的名字（漏 import？）：\n  "
                         + "\n  ".join(problems))


class AppNamespaceTest(unittest.TestCase):
    """app.py 的导入同时是路由的 `A` 命名空间，F401 看不见这种用法。

    v0.2.5 清理时发现这类导入堆了 91 个没人用的（app.py 自己不用、A.* 也不引用），
    所以 app.py 整体豁免 F401，改用这条守卫：每个导入名必须二选一——
    在本文件里被用到，或被 `A.<name>` / `app.<name>` 引用。
    """

    def test_app_imports_are_used(self):
        src = PANEL / "app.py"
        # utf-8-sig：有的测试文件带 BOM，utf-8 会在开头抛 SyntaxError
        tree = ast.parse(src.read_text(encoding="utf-8-sig"))

        imported = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    imported[a.asname or a.name.split(".")[0]] = node.lineno
            elif isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    continue
                for a in node.names:
                    if a.name != "*":
                        imported[a.asname or a.name] = node.lineno

        used = {n.id for n in ast.walk(tree)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}

        refs = set()
        for p in sorted((PANEL / "api").glob("*.py")):
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8-sig"))):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "A"):
                    refs.add(node.attr)
        for p in list(PANEL.rglob("*.py")) + list((ROOT / "tests").glob("*.py")):
            if p == src or "__pycache__" in p.parts:
                continue
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8-sig"))):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "app"):
                    refs.add(node.attr)

        dead = [f"{name} (L{line})" for name, line in sorted(imported.items())
                if name not in used and name not in refs]
        self.assertGreater(len(imported), 70, "app.py 的导入应该还有几十个（脚本逻辑可能失效）")
        self.assertEqual(dead, [], "app.py 里这些导入本文件没用到，A.* / app.* 也没引用：\n  "
                         + "\n  ".join(dead))


class ModuleNamespaceTest(unittest.TestCase):
    """模块对象上的属性引用：`A.<module>.<attr>` 与 `import X as alias; alias.<attr>`。

    这两种写法 F401 和 from-import 守卫都看不见，最典型的一次真实事故是
    v0.2.4 的 `A.local_tools.clear_search_cache()`——tools.py 从没导出过这个名字，
    于是 POST /api/web/config 每次都 500（配置已写入，但返回失败）。
    """

    def test_api_module_attributes_exist(self):
        import app  # noqa: E402

        bad, checked = [], 0
        for p in sorted((PANEL / "api").glob("*.py")):
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8-sig"))):
                if not (isinstance(node, ast.Attribute)
                        and isinstance(node.value, ast.Attribute)):
                    continue
                inner = node.value
                if not (isinstance(inner.value, ast.Name) and inner.value.id == "A"):
                    continue
                owner = getattr(app, inner.attr, None)
                checked += 1
                if owner is None or not hasattr(owner, node.attr):
                    bad.append(f"{p.name}: A.{inner.attr}.{node.attr}")
        self.assertGreater(checked, 0, "没扫到 A.<module>.<attr> 引用")
        self.assertEqual(bad, [], "路由引用的模块属性不存在：\n  " + "\n  ".join(bad))

    def test_aliased_module_attributes_exist(self):
        local_roots = {"tools", "i18n", "models", "config", "trust", "ctl", "ops",
                       "httpbase", "api", "core"}
        bad, checked = [], 0
        for p in sorted(PANEL.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
            aliases = {}
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.asname and a.name.split(".")[0] in local_roots:
                            aliases[a.asname] = a.name
            if not aliases:
                continue
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Attribute)
                        and isinstance(node.value, ast.Name)
                        and node.value.id in aliases):
                    continue
                target = aliases[node.value.id]
                mod = sys.modules.get(target) or import_quiet(target)
                checked += 1
                if mod is None or not hasattr(mod, node.attr):
                    bad.append(f"{p.relative_to(ROOT)}:{node.lineno} "
                               f"{node.value.id}.{node.attr} -> {target}")
        self.assertGreater(checked, 10, "别名模块引用应该扫到十几处")
        self.assertEqual(bad, [], "这些模块属性不存在（import 被删 / 拼错）：\n  "
                         + "\n  ".join(bad))


class ExecToolCallersGuardTest(unittest.TestCase):
    """工具执行入口守卫（2026-12-14）：HTTP 路由不得再直接调 ctl.exec_tool。

    允许的调用点只有：
      * panel/agent/executor.py —— 服务端执行面，payload 的 level/workspace/role 来自 SessionView
      * panel/ctl.py —— 定义本身
    任何 api/*.py 再出现 exec_tool( 调用，都意味着 HTTP 层又能伪造 level/workspace。
    """

    ALLOWED = {"panel/agent/executor.py", "panel/ctl.py"}

    def test_only_agent_executor_calls_exec_tool(self):
        bad = []
        for p in sorted(PANEL.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(ROOT).as_posix()
            for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
                code = line.split("#", 1)[0]
                if "exec_tool(" in code and rel not in self.ALLOWED:
                    bad.append(f"{rel}:{i}: {line.strip()}")
        self.assertEqual(bad, [], "exec_tool 只能由 agent 执行面调用（HTTP 路由不得直连）：\n  "
                         + "\n  ".join(bad))

    def test_post_sys_has_no_exec_route_or_dead_handler(self):
        from api import post_sys
        self.assertNotIn("/api/tools/exec", post_sys.ROUTES)
        self.assertFalse(hasattr(post_sys, "post_15_tools_exec"),
                         "未挂路由的 post_15_tools_exec 死代码应保持删除")

    def test_b22_dead_routes_and_handlers_stay_deleted(self):
        """B-22/DC-05：`/api/tools/check`、`/api/tools/confirm/request`、`/api/open-app`
        生产零调用，已删除；不得挂回路由或复活 handler。"""
        from api import post_routes, post_sys
        dead = {
            "/api/tools/check": "post_15_tools_check",
            "/api/tools/confirm/request": "post_15b_tools_confirm_request",
            "/api/open-app": "post_0_open_app",
        }
        for route, handler in dead.items():
            self.assertNotIn(route, post_sys.ROUTES, route)
            self.assertNotIn(route, post_routes.ROUTES, route)
            self.assertFalse(hasattr(post_sys, handler), handler)
        # 保留的在用审批端点
        for route in ("/api/tools/confirm/decide", "/api/tools/confirm/grant",
                      "/api/tools/confirm/revoke"):
            self.assertIn(route, post_routes.ROUTES, route)


if __name__ == "__main__":
    unittest.main()
