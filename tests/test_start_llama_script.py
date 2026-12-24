# -*- coding: utf-8 -*-
"""守卫：启动脚本的三个关键行为（L-02 / L-03）。

只做静态断言，不跑 bash（Windows 开发机上没有 bash；行为测试留给真机）。
这些点都是「改回去就会重新出问题」的地方：

* ``--restart``——面板回退路径要靠它；
* ``--force``——单元卡 activating 时的手动逃生门；
* 前台启动写 PID + 重定向日志——否则面板的 PID / uptime / 上次生成速度全空；
* 判断单元状态时**先个人级**，避免被外来的同名系统级单元挡住。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "start-llama.sh"
HELPER = ROOT / "scripts" / "start-llama-common.sh"


@unittest.skipUnless(SCRIPT.exists(), "main 分支没有 Linux 启动脚本")
class StartLlamaTest(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")
        # 2026-12-23：start-llama.sh 拆出同目录 start-llama-common.sh（配置读取/运行态/动作函数，
        # 让脚本保持 <=600 行）；静态守卫读两段合并文本，断言不变。
        if HELPER.exists():
            self.text += "\n" + HELPER.read_text(encoding="utf-8")

    def test_restart_and_force_actions(self):
        self.assertIn('--restart|-Restart|restart)', self.text)
        self.assertIn('ACTION="restart"', self.text)
        self.assertIn('--force|-Force)', self.text)
        self.assertIn("FORCE=1", self.text)

    def test_foreground_writes_pid_and_logs(self):
        start = self.text.index("do_foreground()")
        body = self.text[start:start + 900]
        self.assertRegex(body, r'printf[^\n]*\$\$[^\n]*>\s*"\$PID_FILE"',
                         "前台启动必须写 PID，否则面板 PID/uptime 一直是 0")
        self.assertIn('exec >>"$OUT_LOG" 2>>"$ERR_LOG"', body,
                      "前台启动必须把输出落到 logs/，否则测速历史和日志都空")

    def test_user_scope_checked_before_system(self):
        start = self.text.index("systemd_unit_state()")
        body = self.text[start:self.text.index("\n}", start)]
        user_at = body.find("systemctl --user is-active")
        system_at = body.find('systemctl is-active "$UNIT_NAME"')
        self.assertNotEqual(user_at, -1, "应先查 --user 级单元")
        self.assertNotEqual(system_at, -1)
        self.assertLess(user_at, system_at, "--user 级必须排在系统级前面")

    def test_activating_has_timeout(self):
        self.assertRegex(self.text, r"UNIT_START_TIMEOUT=\d+")
        self.assertIn("UNIT_STAMP", self.text)
        self.assertIn("不再静默等待", self.text,
                      "卡在 activating 超过阈值时必须报错，不能继续静默跳过")

    def test_no_plain_exec_without_redirect(self):
        # 旧写法：exec "$server" "${ARGS[@]}" —— 不带重定向、不写 PID
        self.assertNotRegex(self.text, re.compile(r'exec "\$server" "\$\{ARGS\[@\]\}"'))

    def test_stop_delegates_to_systemd(self):
        """L-06：单元 active 时先 kill 会被 systemd 重新拉起/留成残留。"""
        start = self.text.index("do_stop()")
        body = self.text[start:self.text.index("\ndo_status()", start)]
        self.assertIn("user_unit_running", body)
        sys_at = body.index('systemctl --user stop "$UNIT_NAME"')
        kill_at = body.index('kill "$pid"')
        self.assertLess(sys_at, kill_at, "单元在管时必须先 systemctl stop，不能先 kill")

    def test_switch_and_restart_use_systemd_restart(self):
        self.assertGreaterEqual(
            self.text.count('systemctl --user restart "$UNIT_NAME"'), 2,
            "do_switch 和 --restart 都要走 systemd restart",
        )
        start = self.text.index("do_switch()")
        body = self.text[start:self.text.index("\n}", start)]
        self.assertIn('systemctl --user restart "$UNIT_NAME"', body)

    def test_user_unit_running_requires_unit_file(self):
        """没装单元 / 被 mask / 连不上 user bus 时必须回退脚本路径。"""
        start = self.text.index("user_unit_running()")
        body = self.text[start:self.text.index("\n}", start)]
        self.assertIn("systemd/user/$UNIT_NAME.service", body)
        self.assertIn("command -v systemctl", body)
        self.assertIn("systemctl --user is-active", body)
        for state in ("active", "activating", "reloading", "deactivating"):
            self.assertIn(state, body)
        # mask 的单元 systemd 会拒绝 restart，必须排除（否则 mask 回退验收必挂）
        self.assertIn("UnitFileState", body)
        self.assertIn("masked|masked-runtime", body)

    def test_instance_args_use_expect_state_machine(self):
        """L-11：${2:-} 在 for 循环里取到的是错位的值，必须靠 EXPECT 消费。"""
        self.assertNotIn('${2:-}', self.text, "不能再靠位置参数取值")
        self.assertIn('role) INSTANCE_ROLE="$a"', self.text)
        self.assertIn('port) INSTANCE_PORT="$a"', self.text)
        self.assertIn('--instance-role)               ACTION="instance"; EXPECT="role"', self.text)
        self.assertIn('--instance-port)               ACTION="instance"; EXPECT="port"', self.text)
        self.assertIn('--stop-instance)               ACTION="instance-stop"; EXPECT="port"', self.text)

    def test_ensure_delegates_installed_unit_to_systemd(self):
        """SYS-01：单元装着但 is-active=inactive/failed 时，--ensure 必须 systemctl start。

        旧版把这种状态当「没人管」→ 手动 nohup 拉第二份，服务逃出 systemd 托管。
        """
        start = self.text.index("  ensure)")
        body = self.text[start:self.text.index("\n  start)", start)]
        self.assertIn("user_unit_installed", body)
        self.assertIn('systemctl --user start "$UNIT_NAME"', body)
        # --force 分支本来就有手动 do_start；这里只看非 force 的主路径：
        # user_unit_installed 分支必须排在最后兜底的 do_start 之前。
        branch = body[body.index("if user_unit_installed; then"):]
        self.assertLess(branch.index('systemctl --user start "$UNIT_NAME"'),
                        branch.index("do_start"),
                        "systemctl start 必须排在手动 do_start 之前")
        self.assertIn("exit 1", branch, "start 失败/超时必须以非零退出，不能静默继续")

    def test_user_unit_installed_ignores_active_state_but_not_mask(self):
        """新判定只看「装了没 / 被 mask 没」，不看 is-active——inactive 正是要接手的。"""
        start = self.text.index("user_unit_installed()")
        body = self.text[start:self.text.index("\n}", start)]
        self.assertIn("systemd/user/$UNIT_NAME.service", body)
        self.assertIn("UnitFileState", body)
        self.assertIn("masked|masked-runtime", body)
        self.assertNotIn("systemctl --user is-active", body,
                         "user_unit_installed 不能要求 active，否则 SYS-01 又回来了")

    def test_config_home_matches_installer_and_panel(self):
        """P2-28：三处统一 ${XDG_CONFIG_HOME:-$HOME/.config}（安装脚本/启动器/面板）。"""
        self.assertIn('CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"', self.text)
        for fn in ("user_unit_running()", "user_unit_installed()"):
            start = self.text.index(fn)
            body = self.text[start:self.text.index("\n}", start)]
            self.assertIn('$CONFIG_HOME/systemd/user/$UNIT_NAME.service', body,
                          f"{fn} 不能再硬编码 ~/.config")

    def test_wait_ready_fails_fast_when_child_exits(self):
        """P2-29：子进程秒退时立即失败并 tail 日志，不能空等满 240s。"""
        start = self.text.index("wait_ready()")
        body = self.text[start:self.text.index("\n}", start)]
        self.assertIn("child_pid", body)
        self.assertIn('kill -0 "$child_pid"', body, "每轮都要检查子进程是否已退出")
        self.assertIn("WAIT_READY_TIMEOUT", body)
        self.assertIn("-ge 1 ] || tries=1", body,
                      "LLAMA_WAIT_READY_TIMEOUT=1 时也要至少查一轮")
        # do_start 把 PID 传进去，并在「已退出」分支立即返回 + 打印日志尾部
        ds = self.text.index("do_start()")
        dbody = self.text[ds:self.text.index("\ndo_foreground()", ds)]
        self.assertIn('wait_ready "$pid"', dbody)
        self.assertIn("已退出", dbody)
        self.assertIn('tail -n 15 "$ERR_LOG"', dbody)
        # 超时提示必须用变量，别再写死 240
        self.assertNotIn("等了 240 秒", self.text)
        self.assertIn('WAIT_READY_TIMEOUT} 秒内没就绪', self.text)

    def test_stop_and_instance_actions_hold_lock(self):
        """P2-30：--stop / --instance-* 也要和 start/ensure/switch 串行化。"""
        block = self.text[self.text.index('case "$ACTION" in'):]
        cases = {
            "instance-stop)": "running_pid",
            "instance)": "do_start",
            "stop)": "do_stop",
        }
        for label, action in cases.items():
            start = block.index("\n  " + label)
            body = block[start:start + 600]
            self.assertIn("acquire_lock", body, f"{label} 动作必须走 acquire_lock")
            self.assertLess(body.index("acquire_lock"), body.index(action),
                            f"{label} 必须先拿锁再执行动作")

    def test_actions_comment_mentions_stop_lock(self):
        """锁的注释要和实现一致，别再说「只串行化 start 类动作」。"""
        self.assertIn("stop / instance-*", self.text)
        self.assertIn("短等待", self.text)


if __name__ == "__main__":
    unittest.main()
