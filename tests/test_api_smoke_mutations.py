# -*- coding: utf-8 -*-
"""API 冒烟（写接口）：会改配置的接口（payload 校验 / web 配置 / 池开关 / 头像并发 / 删卡清理）。

单独一套临时 conf/data，所有写操作都在本测试类的临时目录里。
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from _api_smoke import ROOT, PanelSmokeBase, _free_port, _spawn_panel
except ImportError:  # 从 repo 根以 tests.test_api_smoke_mutations 方式加载
    from tests._api_smoke import ROOT, PanelSmokeBase, _free_port, _spawn_panel


# 1x1 透明 PNG，头像接口用
PNG_DATA_URL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


MUTATION_CONF = """[models]
active = base

[model]
model = models/none.gguf
cards

[server]
port = server_port
threads = 4

[gpu]
n_gpu_layers = 0
ctx_size = 4096

[tools]
level = read
workspace = workspace

[web]
enabled = false
"""


class PanelMutationSmokeTest(PanelSmokeBase):
    """会改配置的接口（payload 校验 / web 配置 / 池开关 / 头像并发 / 删卡清理）。

    单独一套临时 conf/data，所有写操作都在本测试类的临时目录里。
    """

    REQUEST_TIMEOUT = 15

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-mutation-"))
        cls.data_dir = cls.tmp / "data"
        cls.data_dir.mkdir()
        cls.workspace = cls.tmp / "ws"
        cls.workspace.mkdir()
        cls.server_port = _free_port()
        cards = "\n".join(f"card{i} = models/none.gguf" for i in range(1, 9))
        cls.conf_text = (MUTATION_CONF
                         .replace("cards", cards)
                         .replace("server_port", str(cls.server_port))
                         .replace("workspace", str(cls.workspace)))
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(cls.conf_text, encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.data_dir),
            # 备份目录也注入到临时目录：否则 backup_conf() 会写进仓库真实的
            # panel/backups，清理阶段还可能删掉别人的真实备份（审计 P0-2）。
            "LLAMA_PANEL_BACKUPS": str(cls.tmp / "backups"),
            # B-19：panel.log 也写到临时目录，测试不能污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
        })
        cls.proc, cls.spawn_fh, cls.spawn_log = _spawn_panel(env, cls.port, cls.tmp)
        cls._wait_ready()

    def test_non_dict_json_body_returns_400(self):
        # [] / 字符串 / null / 数字都不能让路由 .get 抛 AttributeError→500
        for raw_body in ("[]", '"text"', "null", "42"):
            status, raw = self._request("/api/fs/mkdir", "POST", raw_body=raw_body)
            self.assertEqual(status, 400, raw_body)
            payload = json.loads(raw.decode("utf-8"))
            self.assertIn("JSON body must be object", payload.get("error", ""), raw_body)

    def test_web_config_value_with_newline_is_400(self):
        conf_before = self.conf.read_bytes()
        status, payload = self._json("/api/web/config", "POST",
                                     {"engine": "bing\nevil"})
        self.assertEqual(status, 400)
        self.assertIn("换行", payload.get("error", ""))
        # 失败不能写坏/改动配置文件
        self.assertEqual(self.conf.read_bytes(), conf_before)


    def test_thinking_api_roundtrip(self):
        """W2-04/W2-09：真面板上思考档位的合法/非法保存（不重启、不读真模型头）。"""
        # 非法值：400 且不落盘
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "xhigh"})
        self.assertEqual(status, 400, payload)
        # auto 永远合法（即使模板不支持思考）
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "auto"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload.get("thinking"), "auto")
        # 直接传 kwarg 必须被拒（W2-06）
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "auto",
                                      "chat_template_kwargs": {"enable_thinking": True}})
        self.assertEqual(status, 400, payload)
        # state 里带能力字段（W2-03）
        status, state = self._json("/api/state")
        self.assertEqual(status, 200)
        card = (state.get("models") or {}).get("base") or {}
        self.assertIn("thinking_levels", card)
        self.assertIn("thinking_ok", card)

    def test_web_search_budget_roundtrip(self):
        """审计 P1-13：search_budget 必须能被写入、下发，并真的进 WEB 字典。"""
        status, payload = self._json("/api/web/config", "POST", {"search_budget": 120})
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("search_budget"), 120)
        status, state = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["web"]["search_budget"], 120)

    def test_state_reports_no_audit_warning_normally(self):
        """S4：审计正常时 audit_warning 为空串；失效时才非空（字段必须存在）。"""
        status, payload = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("audit_warning", payload)
        self.assertEqual(payload["audit_warning"], "")

    def test_pool_enabled_string_false_stays_false(self):
        conf_before = self.conf.read_text(encoding="utf-8")
        real_backups = ROOT / "panel" / "backups"
        real_before = {p.name for p in real_backups.glob("llama.conf.*.ini")} \
            if real_backups.is_dir() else set()
        test_backups = self.tmp / "backups"
        try:
            status, payload = self._json("/api/pool", "POST", {"enabled": "false"})
            self.assertEqual(status, 200)
            self.assertFalse(payload.get("enabled"), payload)
        finally:
            self.conf.write_text(conf_before, encoding="utf-8")
        # 备份必须落在注入的临时目录里（说明注入生效、且没写仓库）
        self.assertTrue(list(test_backups.glob("llama.conf.*.ini")), "备份没有写到注入目录")
        # 仓库里真实备份一份都不能少、也不能多（旧实现会在这里删掉别人的备份）
        real_after = {p.name for p in real_backups.glob("llama.conf.*.ini")} \
            if real_backups.is_dir() else set()
        self.assertEqual(real_after, real_before, "测试动了仓库真实的 panel/backups")

    def test_concurrent_model_avatars(self):
        """8 个并发 POST /api/model-avatar：固定 .tmp 名 + 无锁会 500/写坏 JSON。"""
        results = []
        errors = []

        def worker(index):
            role = f"card{index + 1}"
            try:
                status, raw = self._request("/api/model-avatar", "POST",
                                            {"role": role, "avatar": PNG_DATA_URL})
                results.append((role, status, raw))
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        for role, status, raw in results:
            self.assertEqual(status, 200, (role, raw))
        avatar_file = self.data_dir / "model-avatars.json"
        data = json.loads(avatar_file.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 8, data.keys())
        for i in range(1, 9):
            self.assertEqual(data.get(f"card{i}"), PNG_DATA_URL)
        leftovers = [p.name for p in self.data_dir.iterdir() if "tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_model_card_remove_cleans_pool_and_sidecars(self):
        conf_original = self.conf.read_text(encoding="utf-8")
        try:
            # 造一张自建卡，并让 [pool] 引用它（等价于操作者在 UI 里建卡 + 加常驻）
            extra = ("\n[model]\ncardx = models/none.gguf\n\n"
                     "[server]\nalias_cardx = My Card\n\n"
                     "[cardx]\nctx_size = 2048\n\n"
                     "[pool]\nmodels = base,cardx\nports = base:8081,cardx:8082\n")
            self.conf.write_text(conf_original + extra, encoding="utf-8")
            files = {
                "names": self.data_dir / "model-names.json",
                "prompts": self.data_dir / "model-prompts.json",
                "vision": self.data_dir / "model-vision.json",
                "avatars": self.data_dir / "model-avatars.json",
            }
            files["vision"].write_text(json.dumps({"cardx": True}), encoding="utf-8")
            status, _ = self._json("/api/model-avatar", "POST",
                                   {"role": "cardx", "avatar": PNG_DATA_URL})
            self.assertEqual(status, 200)
            status, _ = self._json("/api/model-name", "POST",
                                   {"role": "cardx", "name": "我的卡"})
            self.assertEqual(status, 200)
            status, _ = self._json("/api/model-prompt", "POST",
                                   {"role": "cardx", "text": "你好"})
            self.assertEqual(status, 200)

            status, payload = self._json("/api/models/remove", "POST", {"key": "cardx"})
            self.assertEqual(status, 200, payload)
            self.assertEqual(payload.get("removed"), "cardx")
            self.assertEqual(set(payload.get("cleaned") or {}),
                             {"prompts", "names", "vision", "avatars"})

            # 状态里不再有这张卡；池配置没有脏项
            status, state = self._json("/api/state")
            self.assertEqual(status, 200)
            self.assertNotIn("cardx", state["models"])
            self.assertNotIn("cardx", state["pool"]["models"])
            self.assertNotIn("cardx", state["pool"]["ports"])

            # 配置文件里不能残留卡段/别名/池引用
            conf_text = self.conf.read_text(encoding="utf-8")
            self.assertNotIn("cardx", conf_text)

            # 四类 sidecar 条目都要清掉（内置卡不受影响）
            for name, path in files.items():
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                self.assertNotIn("cardx", data, name)

            # 内置卡不能删
            status, payload = self._json("/api/models/remove", "POST", {"key": "base"})
            self.assertEqual(status, 400)
            self.assertIn("内置", payload.get("error", ""))
        finally:
            self.conf.write_text(conf_original, encoding="utf-8")
            for leftover in ("model-names.json", "model-prompts.json", "model-vision.json"):
                try:
                    (self.data_dir / leftover).unlink(missing_ok=True)
                except OSError:
                    pass

    def test_promote_base_turns_it_into_an_empty_slot(self):
        """base → 普通卡：模型/参数/别名搬走，base 变成不参与启动的空槽（2026-12-13）。"""
        conf_original = self.conf.read_text(encoding="utf-8")
        model_file = self.tmp / "base-promote-test.gguf"
        model_file.write_bytes(b"GGUF")
        try:
            conf_text = conf_original.replace(
                "model = models/none.gguf",
                "model = " + str(model_file),
            ).replace(
                "port = " + str(self.server_port),
                "port = " + str(self.server_port) + "\nalias    = base-alias",
            )
            self.conf.write_text(conf_text, encoding="utf-8")

            status, payload = self._json("/api/models/promote-base", "POST", {})
            self.assertEqual(status, 200, payload)
            role = payload.get("role")
            self.assertTrue(role and role != "base")
            self.assertEqual(payload.get("alias"), "base-alias")

            status, state = self._json("/api/state")
            self.assertEqual(status, 200)
            self.assertTrue(state["models"]["base"]["empty"], "base 应该变成空槽")
            self.assertTrue(state["models"][role]["exists"])
            self.assertEqual(state["active"], role, "激活卡要跟着搬到新卡")

            conf_after = self.conf.read_text(encoding="utf-8")
            self.assertIn(role + " = ", conf_after)
            self.assertNotIn("model = models/none.gguf", conf_after)
            self.assertNotIn("alias    = base-alias", conf_after)   # 搬成 alias_<role>

            # 已经是空槽了：再转换一次给 400，不重复建卡
            status, payload = self._json("/api/models/promote-base", "POST", {})
            self.assertEqual(status, 400)
        finally:
            self.conf.write_text(conf_original, encoding="utf-8")
            try:
                model_file.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
