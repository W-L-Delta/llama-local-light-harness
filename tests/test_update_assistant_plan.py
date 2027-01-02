# -*- coding: utf-8 -*-
"""TLH 自更新计划/脚本文本/路径拒绝/外部助手 dry-run 测试。

只使用 tmp 目录与校验函数；不执行真实替换、不启动被更新 exe、不运行真实重启。
"""
import copy
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core.update_assistant_plan import (  # noqa: E402
    UpdatePlanError, render_bash_script, render_powershell_script, sha256_file,
    validate_plan,
)
from test_update_assistant import (  # noqa: E402
    ARCH, ID, LINK_VARIANT, PLATFORM, VARIANT, TlhUpdateCase, make_index, version_entry,
    variant_spec,
)

HELPER = ROOT / "scripts" / "apply-tlh-update.py"


class PlanAndHelperTests(TlhUpdateCase):
    def setUp(self):
        super().setUp()
        self.standard_fixture()
        self.install_old()
        self.stage_result = self.assistant.stage("1.1.0", VARIANT)

    def make_plan(self, **over):
        over.setdefault("health_check", [sys.executable, "-c", "print('health-ok')"])
        over.setdefault("restart_command", [str(self.install_root / "bin" / "tlh.exe")])
        return self.assistant.apply_after_exit(self.install_root, **over)

    def valid_plan(self):
        return self.make_plan()["plan"]

    def test_plan_and_scripts_generated_not_applied(self):
        marker = self.tmp / "health-should-not-run.txt"
        health_code = f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"
        result = self.assistant.apply_after_exit(
            self.install_root,
            health_check=[sys.executable, "-c", health_code],
            restart_command=[str(self.install_root / "bin" / "tlh.exe")],
            write=True,
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["applied"])
        self.assertFalse(result["executed"])
        self.assertFalse(marker.exists())
        self.assertEqual((self.install_root / "bin" / "tlh.exe").read_bytes(), b"old-exe")
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        plan = result["plan"]
        self.assertEqual(plan["kind"], "tlh-update-plan")
        self.assertEqual(plan["schemaVersion"], 1)
        self.assertEqual(plan["component"], ID)
        self.assertEqual(plan["fromVersion"], "1.0.0")
        self.assertEqual(plan["toVersion"], "1.1.0")
        self.assertEqual(plan["variant"], VARIANT)
        self.assertEqual(plan["mode"], "files")
        self.assertEqual(plan["platform"], PLATFORM)
        self.assertTrue(plan["requiresFullExit"])
        self.assertEqual([item["relativePath"] for item in plan["files"]],
                         ["bin/tlh.exe", "panel/app.py", "web/index.html"])
        skipped = {item["path"] for item in plan["skipped"]}
        self.assertIn("panel/data", skipped)
        self.assertIn("__pycache__", skipped)
        staged = self.components / ID / "versions" / "1.1.0" / VARIANT
        for item in plan["files"]:
            self.assertFalse(item["relativePath"].startswith("panel/data"))
            self.assertNotIn("__pycache__", item["relativePath"])
            self.assertTrue(Path(item["source"]).resolve().is_relative_to(staged.resolve()))
            self.assertEqual(Path(item["target"]).resolve(),
                             (self.install_root / item["relativePath"]).resolve())
            self.assertEqual(item["sha256"], sha256_file(Path(item["source"])))
            self.assertEqual(item["size"], Path(item["source"]).stat().st_size)
        self.assertEqual(plan["healthCheck"]["command"][:2], [sys.executable, "-c"])
        self.assertEqual(Path(plan["healthCheck"]["cwd"]).resolve(), self.install_root.resolve())
        self.assertEqual(plan["restart"]["command"],
                         [str((self.install_root / "bin" / "tlh.exe").resolve())])
        self.assertEqual(Path(plan["restart"]["cwd"]).resolve(), self.install_root.resolve())
        self.assertEqual(plan["state"]["previous"], {"version": "1.0.0", "variant": VARIANT})
        self.assertTrue(plan["state"]["rollbackComponent"])
        self.assertTrue(Path(plan["backupDir"]).resolve().is_relative_to(
            (self.components / ".update-assistant" / "backups").resolve()))
        self.assertFalse(Path(plan["backupDir"]).exists())
        info = validate_plan(plan)
        self.assertEqual(len(info["files"]), 3)
        self.assertEqual(validate_plan(json.loads(result["planJson"]))["toVersion"], "1.1.0")
        self.assertTrue(result["written"])
        self.assertEqual(json.loads(Path(result["planPath"]).read_text(encoding="utf-8")), plan)
        self.assertTrue(Path(result["psScriptPath"]).read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertTrue(Path(result["shScriptPath"]).is_file())
        self.assertIn(str(Path(result["planPath"])), result["scripts"]["powershell"])
        self.assertIn("apply-tlh-update.py", result["scripts"]["bash"])
        self.assertFalse((self.components / ".update-assistant" / "backups").exists())

    def test_apply_after_exit_without_write_uses_plan_argument(self):
        result = self.make_plan(write=False, health_check=None)
        self.assertFalse(result["written"])
        self.assertIsNone(result["planPath"])
        self.assertIsNone(result["psScriptPath"])
        self.assertIsNone(result["shScriptPath"])
        self.assertIsNone(result["plan"]["healthCheck"])
        self.assertIn("param(", result["scripts"]["powershell"])
        self.assertIn("$PlanPath", result["scripts"]["powershell"])
        self.assertIn("pass the plan JSON path", result["scripts"]["bash"])
        self.assertEqual(result["scriptLanguage"],
                         "powershell" if PLATFORM == "win32" else "bash")
        self.assertFalse((self.components / ".update-assistant" / "plans").exists())
        validate_plan(result["plan"], check_sources=False)

    def test_script_rendering_escapes_special_paths(self):
        python_exe = "/tmp/py'th$(touch pwned)`x`"
        helper = "/tmp/helper's; rm -rf /"
        plan = "/tmp/plan $(id) 'quoted'.json"
        ps = render_powershell_script(python_executable=python_exe, helper_path=helper,
                                      plan_path=plan)
        bash = render_bash_script(python_executable=python_exe, helper_path=helper,
                                  plan_path=plan)
        for value in (python_exe, helper, plan):
            self.assertIn("'" + value.replace("'", "''") + "'", ps)
            self.assertIn(shlex.quote(value), bash)
        self.assertIn("''", ps)
        self.assertIn("'\"'\"'", bash)
        self.assertNotIn("`" + "\n", ps)
        self.assertEqual(len(ps.splitlines()), 5)
        self.assertEqual(len(bash.splitlines()), 5)
        with self.assertRaises(UpdatePlanError):
            render_powershell_script(python_executable="bad\npath", helper_path=helper,
                                     plan_path=plan)
        with self.assertRaises(UpdatePlanError):
            render_bash_script(python_executable="bad\npath", helper_path=helper,
                               plan_path=plan)
        no_plan = render_powershell_script(python_executable=python_exe, helper_path=helper)
        self.assertTrue(no_plan.startswith("param("))
        self.assertIn("--plan $PlanPath --apply", no_plan)
        no_plan_bash = render_bash_script(python_executable=python_exe, helper_path=helper)
        self.assertIn('"$plan"', no_plan_bash)

    def test_validate_plan_rejects_path_escape_and_protected_targets(self):
        plan = self.valid_plan()
        staged = self.components / ID / "versions" / "1.1.0" / VARIANT

        def rejected(mutator, label):
            broken = copy.deepcopy(plan)
            mutator(broken)
            with self.assertRaises(UpdatePlanError, msg=label):
                validate_plan(broken)

        rejected(lambda p: p["files"][0].update({"relativePath": "../evil.txt"}),
                 "relative escape")
        rejected(lambda p: p["files"][0].update({"target": str(self.tmp / "outside.txt")}),
                 "target outside install root")
        rejected(lambda p: p["files"][0].update({"source": str(self.install_root / "bin" / "tlh.exe")}),
                 "source outside staged dir")

        def protected_target(broken):
            relay = "panel/data/keep.json"
            source = staged / "panel" / "data" / "keep.json"
            broken["files"].append({
                "relativePath": relay, "source": str(source),
                "target": str(self.install_root / "panel" / "data" / "keep.json"),
                "sha256": sha256_file(source), "size": source.stat().st_size,
            })
        rejected(protected_target, "panel/data protected")
        rejected(lambda p: p.update({"stagedPath": str(self.tmp)}),
                 "staged path outside component versions")
        rejected(lambda p: p.update({"backupDir": str(self.tmp / "backup")}),
                 "backup outside component root")
        rejected(lambda p: p["state"].update({"statePath": str(self.tmp / "state.json")}),
                 "state path not components root/state.json")
        rejected(lambda p: p.update({
            "restart": {"command": [str(self.tmp / "evil.exe")], "cwd": str(self.install_root)}
        }), "restart outside install root")
        rejected(lambda p: p.update({"healthCheck": {"command": "python -c 1"}}),
                 "health command string")
        rejected(lambda p: p["files"][0].update({"sha256": "0" * 64}), "source hash mismatch")
        rejected(lambda p: p["files"][0].update({"relativePath": "web/index.html",
                                                  "source": str(staged / "bin" / "tlh.exe"),
                                                  "target": str(self.install_root / "web" / "index.html"),
                                                  "sha256": sha256_file(staged / "bin" / "tlh.exe"),
                                                  "size": (staged / "bin" / "tlh.exe").stat().st_size}),
                 "source not matching relative path")
        rejected(lambda p: p.update({"stagedPath": str(self.components / ID / "versions" / "1.0.0" / VARIANT)}),
                 "staged path does not match active version")

    def test_validate_plan_rejects_active_mismatch_and_previous_mismatch(self):
        plan = self.valid_plan()
        state_path = self.components / "state.json"
        original = json.loads(state_path.read_text(encoding="utf-8"))

        # active 被切回旧版本（例如健康失败已回滚）后旧计划必须失效
        changed = copy.deepcopy(original)
        changed["components"][ID]["active"] = {"version": "1.0.0", "variant": VARIANT}
        state_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(UpdatePlanError):
            validate_plan(plan)

        # previous 与计划不一致（计划过期）也必须失效
        changed = copy.deepcopy(original)
        changed["components"][ID]["previous"] = {"version": "9.9.9", "variant": VARIANT}
        state_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(UpdatePlanError):
            validate_plan(plan)

        state_path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(validate_plan(plan)["toVersion"], "1.1.0")

    def test_plan_generation_rejects_restart_outside_install_root(self):
        with self.assertRaises(UpdatePlanError):
            self.assistant.apply_after_exit(
                self.install_root,
                restart_command=[str(self.tmp / "outside.exe")])
        with self.assertRaises(UpdatePlanError):
            self.assistant.apply_after_exit(self.install_root, health_check="python -c 1")
        with self.assertRaises(UpdatePlanError):
            self.assistant.apply_after_exit(self.tmp / "not-an-install-root")

    def test_helper_validate_and_cli_dry_run_do_not_replace(self):
        plan = self.valid_plan()
        spec = importlib.util.spec_from_file_location("tlh_apply_helper", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        info = module.validate_plan(plan)
        self.assertEqual(info["toVersion"], "1.1.0")
        broken = copy.deepcopy(plan)
        broken["files"][0]["target"] = str(self.tmp / "outside.txt")
        with self.assertRaises(UpdatePlanError):
            module.validate_plan(broken)

        plan_path = self.tmp / "plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(HELPER), "--plan", str(plan_path), "--json"],
            capture_output=True, text=True, encoding="utf-8", timeout=60, env=env,
            cwd=str(ROOT), check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        dry = json.loads(proc.stdout)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dryRun"])
        self.assertFalse(dry["modified"])
        self.assertEqual(dry["fileCount"], 3)
        self.assertEqual((self.install_root / "bin" / "tlh.exe").read_bytes(), b"old-exe")
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        self.assertFalse(Path(plan["backupDir"]).exists())

        broken_path = self.tmp / "broken-plan.json"
        broken_path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
        bad = subprocess.run(
            [sys.executable, str(HELPER), "--plan", str(broken_path), "--json"],
            capture_output=True, text=True, encoding="utf-8", timeout=60, env=env,
            cwd=str(ROOT), check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(json.loads(bad.stdout)["ok"])

    def test_new_files_have_no_forbidden_identity_terms(self):
        # 用字符码构造禁用词，避免本测试文件自身包含该词。
        forbidden_cjk = chr(0x7528) + chr(0x6237)
        forbidden_en = "".join(chr(code) for code in (117, 115, 101, 114))
        paths = sorted((ROOT / "panel" / "core").glob("update_assistant*.py"))
        paths += sorted((ROOT / "tests").glob("test_update_assistant*.py"))
        paths += [ROOT / "scripts" / "apply-tlh-update.py",
                  ROOT / "scripts" / "apply-tlh-update.ps1",
                  ROOT / "scripts" / "apply-tlh-update.sh",
                  ROOT / "scripts" / "README-update-assistant.md"]
        self.assertGreaterEqual(len(paths), 8)
        for path in paths:
            text = path.read_text(encoding="utf-8-sig")
            self.assertNotIn(forbidden_cjk, text, str(path))
            self.assertNotIn(forbidden_en, text.lower(), str(path))


if __name__ == "__main__":
    unittest.main()
