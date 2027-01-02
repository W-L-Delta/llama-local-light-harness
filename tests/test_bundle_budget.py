# -*- coding: utf-8 -*-
"""包体预算（设计文档 §9 / §11）：体积要有自动检查，别等到发版才发现胖了一圈。

设计文档定的目标是「净增 ≤ +60KB 源码」。这里把当前实测值写成**上限**：

- 新增文件让总量超过上限 → 测试红，逼着改动者显式决定"这 10KB 值不值"，
  而不是悄悄长胖；
- 真正需要扩容时改这里的常量，并在提交信息里写清为什么。

统计口径：`web/` 下 `.js` / `.css` / `.html` 的**源码字节**，跳过 `web/vendor/`
（第三方库不算我们的预算）。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

# 当前预算及依据（实测值随改动变化，改完代码/注释后重新核对）：
# 统计口径：`web/` 下 `.js` / `.css` / `.html` 的**源码字节**，跳过 `web/vendor/`；
# 聊天页 = `assets/chat/` 前缀。上限 = 当前实测 + 小余量：超了要么瘦身，要么显式上调并
# 说明理由；逐次调整记录留在提交历史与交接里，这里只记当前值。
#
# 当前实测：web **641,663 B** / 聊天页 **522,620 B**（上限 TOTAL_BUDGET=650,000 /
# CHAT_BUDGET=530,000，余量约 8,337 B / 7,380 B，约 1.3% / 1.4%）。
# v0.3.2 批次合规上调：显示名/聊天设置保存竞态/侧栏交互修复、移除多余模型提示并新增
# 历史思考模型归属模块（model-attribution.js 1,278 B）；测试守卫要求公开文本不使用
# 身份化称呼，相关注释同步改为「操作者」。本次 GPT-OSS/Eagle3 改动不涉及 web/ 源码。
# 本次增量来自：notify 工具的应用内 toast（init.js 每 4s 拉 /api/notifications 并 toast，约 +1KB）；
# 之前：选等待状态延迟（agent-status +2.2KB）、拖放文字/图片/文本文件（events-input +3.4KB）、
# refreshBusyUI 不抢焦点（send.js +0.5KB）、选区延迟定稿/重绘 +4.4KB。更早：引用围栏/裸 URL、
# 草稿保留、空代码块头。
# 最初基线是 web 362,252 B / 聊天页 317,139 B；之后随视觉刷新、Markdown 补齐、
# 后台回合续传、工具等级、宽度拖柄/轮次条、设置四栏、prefill 进度条与聊天页拆分等
# 功能增长逐步上调，每次只留约 1% 余量，避免悄悄长胖。
#
# 当前版本的预算依据：
# - 行为/安全修复：聊天侧启动失败恢复输入、后台回合低频对账、代码块缓存随 showSpaces、
#   切会话重取审批、动态 aria 随语言、弹窗焦点、ask 卡片移出气泡、sReset 清 llamaDirty、
#   发送锁；审批弹窗展示服务端 reason/risks；控制台侧 `web/assets/i18n.js` 增加 aria-label
#   支持（+约 330 B）。
# - 外观即时预览层：core.syncSkinCfg 合并 window.__appearancePreview；skins.tick 用预览
#   data URL 铺图；settings 新增 setAppearancePreview / resetAppearancePreview /
#   updateDefaultBackgroundUI 预览分支与重译；events 选色只写预览；events-settings 上传/清除
#   只写预览、保存时 POST sidecar（失败保留预览）、关闭/打开/恢复默认丢弃预览；chat i18n
#   新增 2 条预览提示与 2 条灯箱词条。
# - 后台队列暂停：queue.js 后台回合结束时把目标会话队列标 paused 并 save()（整份 state 含
#   非当前会话元数据）。
# - §6 低风险项：删 s.skin 无效赋值、宽度拖柄 aria-valuemin/max（640..列宽-176 随刷新）、
#   聊天抽屉关闭时 inert/aria-hidden、lightbox dialog 语义+键盘打开/焦点还原、控制台
#   rerenderDynamic 补沙箱/trustAuto、newModelCard dialog 语义+Esc 关闭（panel/assets/ui 下
#   2 个文件）。
# - 上下文压缩 UI：聊天页新增「上下文」面板（context-panel.js 24,282 B、context-view.js 6,133 B、
#   chat-context.css 11,109 B、i18n-context.js 2,996 B，加上 chat.html/main.js 入口接线约 0.8 KB，
#   合计约 45.3 KB）：摘要历史/回滚、归档原文分页阅读、加载/空/错误态与键盘可达入口。i18n.js 实测
#   38,043 B 已接近单文件上限，上下文词条单放 i18n-context.js 并同步词表守卫覆盖两份。
# - 拆分与单文件：当前最大单文件 chat.css 39,371 B、chat-refresh.css 39,060 B、i18n.js 38,043 B，
#   均低于 MAX_SINGLE_FILE=40,000；拆出的聊天模块 events-settings.js 26,291 B、context-panel.js
#   24,282 B、agent-render.js 22,993 B 也都低于上限。
# 后续新增体积仍需说明理由；优先拆模块/复用，不要堆进单个文件。
# v2 事件映射拆到 agent-events-v2.js，并从大模块删除整行冗余注释后，实测仍在原预算内：
# web 约 646,260 B / 聊天页约 524,745 B（上限不变 650,000 / 530,000）。
TOTAL_BUDGET = 650_000
CHAT_BUDGET = 530_000
MAX_SINGLE_FILE = 40_000        # 单个文件上限（现在最大是 assets/chat/i18n.js 约 39.8KB）

SOURCE_SUFFIXES = {".js", ".css", ".html"}


def sources():
    out = {}
    for path in WEB.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        rel = path.relative_to(WEB).as_posix()
        if rel.startswith("vendor/"):
            continue
        out[rel] = path.stat().st_size
    return out


class BundleBudgetCase(unittest.TestCase):
    def test_total_source_budget(self):
        files = sources()
        total = sum(files.values())
        self.assertLessEqual(
            total, TOTAL_BUDGET,
            f"web 源码包体 {total} 字节超过预算 {TOTAL_BUDGET}；"
            "要么瘦身，要么在 tests/test_bundle_budget.py 里显式上调并说明理由。")

    def test_chat_page_budget(self):
        files = sources()
        chat = sum(size for name, size in files.items() if name.startswith("assets/chat/"))
        self.assertLessEqual(chat, CHAT_BUDGET,
                             f"聊天页包体 {chat} 字节超过预算 {CHAT_BUDGET}")

    def test_no_single_giant_file(self):
        files = sources()
        oversized = {name: size for name, size in files.items() if size > MAX_SINGLE_FILE}
        self.assertEqual(oversized, {},
                         f"这些文件 {MAX_SINGLE_FILE} 字节以上了，考虑拆模块：{oversized}")

    def test_agent_modules_are_small(self):
        """浏览器侧 agent 薄层模块必须保持小——它们只消费事件/管理流，不组装 prompt、不写工具循环。

        agent-render 负责审批弹窗与 reason/risks 展示、附件上传、流结束后的整段重绘
        （公式/代码增强/截断提示，和旧路径收尾一致）、「一轮一个气泡」的 startRound /
        finalizeRound、tool.ask 卡片、prompt.progress → prefill 动作映射、发送启动锁与
        首个事件前失败恢复、失败后主动对账；agent-client 负责会话级流注册/续订，切换会话
        不中止、回答中不强制滚底、模型选择保存冲突处理。再往上就要警惕了：那说明有控制面
        逻辑被搬回了浏览器，应抽到 agent-status / agent-runs 等模块。
        两个模块阈值保持 24,000 B（agent-render 实测 23,263 B；v2 扩展映射已拆到 agent-events-v2.js）。
        """
        files = sources()
        for name in ("assets/chat/agent-client.js", "assets/chat/agent-render.js"):
            self.assertIn(name, files, f"{name} 不见了")
            self.assertLess(files[name], 24_000, f"{name} 变胖了，检查是不是又长出了控制面逻辑")

    def test_no_build_step_added(self):
        """零构建步骤是硬约束：web/ 下不允许出现打包产物或 package.json。"""
        self.assertFalse((WEB / "package.json").exists(), "web/ 下不该有 package.json")
        self.assertFalse((ROOT / "package.json").exists(), "仓库根不该有 package.json（无构建步骤）")


if __name__ == "__main__":
    unittest.main()
