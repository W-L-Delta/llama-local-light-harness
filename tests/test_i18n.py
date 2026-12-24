import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import i18n  # noqa: E402

# 每条 PATTERN 的代表性真实消息（顺序与 i18n.PATTERNS 一一对应；加规则必须同时加样本）。
PATTERN_SAMPLES = [
    ("「qwen」这张卡的工具上限是 read，不能按 full 执行",
     "Model card \u201cqwen\u201d allows tools up to read; cannot run at full"),
    ("「base」是保留段名，不能当槽位名",
     "\u201cbase\u201d is a reserved section name and cannot be used as a slot name"),
    ("文件不存在: C:\\a.txt", "File does not exist: C:\\a.txt"),
    ("工作区必须是绝对路径：foo", "Workspace must be an absolute path: foo"),
    ("投影维度与模型不匹配（100 ≠ 200）：请换与模型配套的投影",
     "Projector dimensions do not match the model (100 ≠ 200); choose a matching projector"),
    ("图片太大（上限 12 MB）", "Image too large (limit 12 MB)"),
]


class I18nTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(i18n.normalize_lang("en-US"), "en")
        self.assertEqual(i18n.normalize_lang("zh-CN"), "zh")
        self.assertEqual(i18n.normalize_lang(None), "zh")

    def test_static_error(self):
        self.assertEqual(i18n.translate("缺少 path", "en"), "Missing path")
        self.assertEqual(i18n.translate("缺少 path", "zh"), "缺少 path")

    def test_dynamic_errors(self):
        self.assertEqual(i18n.translate("文件不存在：C:\\a.txt", "en"),
                         "File does not exist: C:\\a.txt")
        self.assertEqual(i18n.translate("工作区必须是绝对路径：foo", "en"),
                         "Workspace must be an absolute path: foo")
        self.assertEqual(i18n.translate("未知模型：qwen", "en"),
                         "Unknown model: qwen")

    def test_no_duplicate_en_keys(self):
        """EN 词表不得有重复键（后者会静默覆盖前者）。"""
        import ast

        src = (ROOT / "panel" / "i18n.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        en_node = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "EN" for t in node.targets):
                en_node = node.value
                break
        self.assertIsNotNone(en_node, "找不到 EN 词表")
        keys = [k.value for k in en_node.keys if isinstance(k, ast.Constant)]
        self.assertGreater(len(keys), 80)
        self.assertEqual(len(keys), len(set(keys)), "EN 词表有重复键")
        # 删除 /api/open-app（DC-05）后，这条旧词条也随之删除
        self.assertNotIn("找不到 chat-app\\tlh.exe", i18n.EN)

    def test_interpolated_messages_use_patterns(self):
        # 真实消息是 f-string 插值后的（审计 P2-4），dict 里的「模板键」永远匹配不上
        self.assertEqual(i18n.translate("图片太大（上限 12 MB）", "en"),
                         "Image too large (limit 12 MB)")

    def test_bracket_model_card_messages_are_fully_translated(self):
        """B-21/DC-10：`「` 前缀曾把整句英文翻译截成只剩左引号。"""
        self.assertEqual(
            i18n.translate("「qwen」这张卡的工具上限是 read，不能按 full 执行", "en"),
            "Model card \u201cqwen\u201d allows tools up to read; cannot run at full")
        self.assertEqual(i18n.translate("「base」是保留段名，不能当槽位名", "en"),
                         "\u201cbase\u201d is a reserved section name and cannot be used as a slot name")

    def test_permission_denied_colon_variants(self):
        """B-21 冒号漂移：源码 panelfs 用半角冒号，全角也兼容。"""
        self.assertEqual(i18n.translate("没有权限读取: D:\\x", "en"),
                         "Permission denied reading: D:\\x")
        self.assertEqual(i18n.translate("没有权限读取：D:\\x", "en"),
                         "Permission denied reading: D:\\x")

    def test_b08_projector_metadata_errors(self):
        """B-08：p2-models 新增的两条 GGUF 读取失败文案要有英文（其余投影错误沿用既有词条）。"""
        self.assertEqual(
            i18n.translate("读取 GGUF 元数据失败，无法校验投影维度：a.gguf", "en"),
            "Failed to read GGUF metadata; cannot validate projector dimensions: a.gguf")
        self.assertEqual(
            i18n.translate("读取 GGUF 元数据失败（缺少维度信息），无法校验投影维度：a.gguf", "en"),
            "Failed to read GGUF metadata (missing dimension info); "
            "cannot validate projector dimensions: a.gguf")
        self.assertEqual(
            i18n.translate("llama-server 必须是常规文件（不能是目录）：/x/llama-server", "en"),
            "llama-server must be a regular file (not a directory): /x/llama-server")
        # 名字不匹配 / 维度不一致 / 不存在 / 非 gguf：B-08 共用校验的其它分支
        self.assertEqual(
            i18n.translate("投影与模型名不匹配：mmproj-other.gguf", "en"),
            "Projector name does not match the model: mmproj-other.gguf")
        self.assertEqual(
            i18n.translate("投影维度与模型不匹配（100 ≠ 200）：请换与模型配套的投影", "en"),
            "Projector dimensions do not match the model (100 ≠ 200); choose a matching projector")
        self.assertEqual(
            i18n.translate("投影文件不存在：mmproj-x.gguf", "en"),
            "Projector file does not exist: mmproj-x.gguf")
        self.assertEqual(
            i18n.translate("投影文件不存在或不是 .gguf：mmproj-x.txt", "en"),
            "Projector file does not exist or is not .gguf: mmproj-x.txt")

    def test_no_pattern_is_shadowed_by_a_prefix(self):
        """B-21 结构守卫：PATTERNS 的固定前缀不得被任何 PREFIXES 抢先命中。"""
        def literal_prefix(pattern):
            raw = pattern.pattern
            raw = raw[1:] if raw.startswith("^") else raw
            m = re.match(r"([^()\[\]{}\\.*+?|$]+)", raw)
            return m.group(1) if m else ""

        for pattern, _repl in i18n.PATTERNS:
            lit = literal_prefix(pattern)
            self.assertTrue(lit, f"PATTERN 没有可检查的字面前缀：{pattern.pattern}")
            for prefix, _ in i18n.PREFIXES:
                self.assertFalse(
                    lit.startswith(prefix),
                    f"PATTERN 被 PREFIX 遮蔽：{pattern.pattern!r} 以 {prefix!r} 开头")

    def test_every_pattern_has_a_reachable_sample(self):
        """每条 PATTERN 都用真实消息验证可命中且输出英文（新增规则必须补样本）。"""
        self.assertEqual(len(i18n.PATTERNS), len(PATTERN_SAMPLES),
                         "PATTERNS 与样本数不一致：新增/删除规则时同步 PATTERN_SAMPLES")
        for (pattern, _repl), (source, expected) in zip(i18n.PATTERNS, PATTERN_SAMPLES, strict=True):
            self.assertRegex(source, pattern.pattern)
            self.assertEqual(i18n.translate(source, "en"), expected, source)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", i18n.translate(source, "en")),
                             "英文翻译里仍残留中文：" + source)

    def test_unused_en_keys_are_gone(self):
        """DC-10/B-21：清理无源 EN 键与冒号漂移键（动态消息由 PREFIXES 处理）。"""
        for key in (
            "启动超时（280 秒），去看 logs 里对应实例的日志",
            "缺少文件",
            "没有可用的搜索引擎",
            "内网访问已拦截",
            "任务状态未按预期变化",
            "无法创建目录",
            "备份会话失败：",
            "没有权限读取: ",
            "没有权限读取：",
            # 联网开关移除后，这两条消息已无生产者
            "联网未开启（这张卡没开联网，[web] enabled 也是 false）",
            "请操作者在控制台这张卡里打开联网，或把全局联网开关打开",
        ):
            self.assertNotIn(key, i18n.EN, "无用/不可达 EN 键应删除：" + key)
        # 联网开关移除后，「这张卡没有开联网」PATTERN 已无生产者：
        # 不再命中，也不再作为「不完整翻译」被前缀单独替换。
        stale = "「qwen」这张卡没有开联网"
        self.assertEqual(i18n.translate(stale, "en"), stale)
        self.assertFalse(any(p.search(stale) for p, _ in i18n.PATTERNS))
        # 14 条被 PREFIXES 遮蔽的 PATTERNS：保留 `「…」` 一条（工具上限，改由 PATTERN
        # 整句翻译），其余 12 条与 PREFIXES 等价已删除；另补保留段名规则 → 共 6 条。
        self.assertEqual(len(i18n.PATTERNS), len(PATTERN_SAMPLES))

    def test_tool_result(self):
        result = {"ok": True, "result": "已写入 C:\\a.txt（3 字符）"}
        out = i18n.localize_tool_result("write_file", result, "en")
        self.assertTrue(out["result"].startswith("Wrote "))
        self.assertIn("C:\\a.txt", out["result"])
        # 读文件内容不翻译
        content = {"ok": True, "result": "已写入 只是文件内容"}
        self.assertEqual(i18n.localize_tool_result("read_file", content, "en")["result"],
                         "已写入 只是文件内容")
        moved = {"ok": True, "output": "已写入 C:\\a.txt（2 行，10 字节）"}
        self.assertEqual(i18n.localize_tool_result("write_file", moved, "en")["output"],
                         "Wrote C:\\a.txt(2 lines, 10 bytes)")


if __name__ == "__main__":
    unittest.main()
