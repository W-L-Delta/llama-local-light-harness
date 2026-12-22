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

# 2026-12-16 实测：会话级并发/线程缓存/运行标记 + Markdown 行内解析/表格竖线修复后，
# web 源码 388,843 字节，聊天页 338,409 字节。上限 = 实测 + 约 3% 余量。
# 2026-12-12 基线：web 源码 362,252 字节，聊天页 317,139 字节。
# 2026-12-19：v0.3.1 P0 视觉刷新（欢迎空态/彭罗斯与磨砂背景、侧栏品牌与状态卡、会话预览、
# 消息/代码/表格/思考卡片的主题 token、输入区大卡片、窄屏抽屉与矮屏适配、文件夹选择器）后，
# 实测 web 源码 430,252 字节，聊天页 356,315 字节；上限按实测 + 约 3% 余量显式上调，本次刷新
# 的样式单独放在 assets/chat-refresh.css（20KB），chat.css 保持 <40KB，不改 MAX_SINGLE_FILE。
# 随后同一 P0 收尾：聊天输入区增加思考等级胶囊（选项来自模型能力，保存走 /api/model/thinking）、
# 控制台旧下拉移除、欢迎空态标题改成「你好，这里是 TL Harness」，并按布局反馈压缩输入区底栏、把权限移到顶栏、
# 把附件导入移到输入行右侧；再加上欢迎彭罗斯慢转/文字不可选、流式正文自己的 chunk 淡入（agent-render.js 仍 <20KB）。
# 最终实测 web 源码 447,396 B，聊天页 365,693 B；TOTAL 上限 448,000 / CHAT 368,000 仍覆盖。
# 2026-12-20：表格修复（markdown 输出增加 .table-scroll 滚动容器，让 table 宽度 100% 填满外框）
# 后实测 web 源码 448,180 B，聊天页 365,725 B；TOTAL 上限再上调 2KB 到 450,000（CHAT 368,000 不变）。
# 随后修复刷新配色闪烁：skins.js 等 state/model-look 就绪（__enableSkins）才首次套色；实测 web 448,991 B，
# 聊天页 366,536 B，仍在 450,000 / 368,000 内。
# 2026-12-20：按 TLH 渲染测试补齐 Markdown 功能（安全链接/自动链接/标题、嵌套引用、嵌套有序/无序列表、
# 任务勾选框、表格列对齐）后实测 web 453,049 B / 聊天页 370,166 B；按约 3% 余量显式上调
# 随后 2026-12-20 输入区精简（不可选中、移除代码按钮/重复提示、权限移回底栏、可编辑单轮上限胶囊、
# 紧凑浮层替代全局弹窗；控制台移除入口）实测 web 461,873 B / chat 375,875 B；按约 2% 余量显式上调为
# TOTAL_BUDGET=468,000、CHAT_BUDGET=384,000；后续新增体积仍需说明理由。
# 2026-12-20：欢迎空态修正（彭罗斯在空会话始终显示；有模型卡背景时空态把背景图 blur(20px)、有消息 0.9s 过渡回清晰）
# 实测 web 462,963 B / chat 376,037 B，仍在 TOTAL 468,000 / CHAT 384,000 内。
# 2026-12-21：自定义背景四边主题色羽化（.chat::after）+ 聊天文字按背景图平均亮度自动切深/浅字
# （skins.js 24×24 canvas 采样、主题字色副本与不透明岛复位）实测 web 469,763 B / chat 378,763 B，
# chat.css 39,444 B；TOTAL 上限显式上调 6KB 到 474,000（CHAT 384,000 / 单文件 40,000 不变）。
# 2026-12-21 晚续：删清单入口/会话区加号 + 自适应文字改为字周围轮廓（纯 text-shadow，撤掉色块 DOM）后
# 实测 web 468,875 B / chat 377,192 B，agent-render.js 19,980 B，仍在 474,000 / 384,000 / 20,000 内。
# 再加「背景图文字加淡轮廓」设置开关（#sTextOutline / state.settings.textOutline）后实测
# web 471,506 B / chat 378,172 B（含设置路径行距、拨动开关样式；chat.css 39,490 B），仍在预算内。
# 2026-12-22：工具改名/新增、工具等级四档（控制台 pill + 自定义勾选）与 ask_user
# 内嵌提问卡片后实测 web 480,436 B / chat 387,102 B；agent-render.js 20,913 B（新增 tool.ask
# 接线与卡片收尾，仍只是事件渲染），按约 1–2% 余量显式上调：
# 2026-12-22：后台回合可重连续传（agent-client attach/follow 续订、agent-runs 重连与
# 忙碌占位、soft-refresh 应用内刷新）+ 首字前阶段状态（agent-status + reduce-motion CSS）
# 2026-12-22：新增 run_in_background/read_output/view_image 的工具 trace 标签与 3 条英文词条后
# 实测 web 497,051 B / chat 402,818 B；agent-render 21,956 B 仍 <22,000。
# 2026-12-22：加入 DSH 风格回答宽度两侧拖柄（width-controls.js，指针捕获/滚轮透传/
# localStorage 记住）和轮次选择条（turn-rail.js，固定节距刻度/悬停预览/点击跳轮），
# 新增独立 chat-layout.css（不改 chat.css 的 40KB 单文件预算），随后后台 stop/list 的 trace 标签
# 与英文词条再 +358 B；再补 ask_user 卡片表面/实色控件主题色统一（chat-layout.css +1798 B，
# tools-ui.js 去掉内联样式 -145 B）；语言选项改用自称/注释 +233 B 后最终 LF 实测
# web **528,945 B** / 聊天页 **425,866 B**，仍在按约 1% 余量显式上调的
# TOTAL_BUDGET=532,000、CHAT_BUDGET=430,000 内。
# 2026-12-22 控制台两栏大改版：改面板 HTML/CSS/JS 与提示文案（另通知聊天页个性化设置/
# 沙箱的新位置），web 聊天页只动 3 处文字 +75 B；最终 LF 实测 web **529,020 B** /
# 聊天页 **425,941 B**，仍在 TOTAL_BUDGET=532,000、CHAT_BUDGET=430,000 内。
# 2026-12-23 设置弹窗四栏模块（个性化/文件选取/显示设置/harness设置）+ 全局默认聊天背景
# （core DEF_SETTINGS/skin 兜底、events-settings 背景上传/清除、chat-layout 四栏响应式 CSS、
# i18n 新词条、背景更新不覆盖草稿的 updateDefaultBackgroundUI 拆分）后最终实测
# web **537,827 B** / 聊天页 **432,404 B**；按约 1% 余量显式上调为
# TOTAL_BUDGET=542,000、CHAT_BUDGET=436,000（chat.css 39,490 B、chat-refresh.css 38,949 B、
# chat-layout.css 10,343 B、events-settings.js 33,807 B、settings.js 13,628 B，均 <40KB 单文件上限）。
# 2026-12-23 Prefill 实时进度条（prompt.progress 协议/解析/loop 接线、agent-status 进度条 DOM/CSS、
# agent-render planner 映射、chat i18n、表格列竖线）后最终实测 web **541,483 B** /
# 聊天页 **434,970 B**（chat-refresh.css 39,060 B、chat-layout.css 11,322 B、agent-render.js 22,514 B）；
# 2026-12-23 聊天页 3 个大 JS 模块按职责拆分（core→markdown.js、render-msg→render-meta.js、
# events-settings→settings-markup.js；只移函数/模板、不改行为，新叶子模块仍 IIFE + 显式导出）。
# 实测 web **542,974 B** / 聊天页 **436,461 B**（拆出 3 个叶子模块的包装与导出清单 +约 1.5KB），
# 在当次 TOTAL_BUDGET=546,000 / CHAT_BUDGET=438,500 内。
# 2026-12-23 全量审计修复（前端行为/安全）：聊天侧 FE-02 启动失败恢复输入、FE-03 后台回合低频对账、
# FE-06 代码块缓存随 showSpaces、FE-11 切会话重取审批、FE-14 动态 aria 随语言、FE-16 弹窗焦点、
# FE-17 ask 卡片移出气泡、FE-18 sReset 清 llamaDirty、FE-21 发送锁；SEC-03 审批弹窗展示服务端
# reason/risks；控制台侧 `web/assets/i18n.js` 加 aria-label 支持（+约 330 B）。这些是行为修复，
# 实测 web **553,111 B** / 聊天页 **446,195 B**；显式上调 TOTAL_BUDGET=556,000、CHAT_BUDGET=448,000
# （约 0.5% 余量）。agent-render 因启动锁/失败恢复到 22,993 B，单独阈值 23,000 → 24,000（仍只是
# 事件渲染；若再长逻辑请抽到 agent-status/agent-runs 等，而不是塞进本文件）。
TOTAL_BUDGET = 556_000
CHAT_BUDGET = 448_000
MAX_SINGLE_FILE = 40_000        # 单个文件上限（现在最大是 assets/chat.css 约 39.4KB）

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
        """阶段 2/3 新加的浏览器模块必须保持小——它们是"只渲染事件"的薄层。

        2026-12-12 上调到 16KB：agent-render 现在还要处理审批弹窗、附件上传、
        以及流结束后的整段重绘（公式/代码增强/截断提示，和旧路径收尾一致）。
        2026-12-13 再上调到 18KB：按迁移前的「一轮一个气泡」恢复渲染
        （startRound / finalizeRound 两个小工具），工具轨迹才能落在两轮之间。
        2026-12-16 上调到 20KB：会话级流注册、切换会话不中止、回答中不强制滚底、
        模型选择保存冲突处理。仍是消费事件 + 调既有渲染件，没有循环/prompt 组装。
        再往上就要警惕了：那说明有控制面逻辑被搬回了浏览器。
        """
        files = sources()
        for name in ("assets/chat/agent-client.js", "assets/chat/agent-render.js"):
            self.assertIn(name, files, f"{name} 不见了")
            # 2026-12-22：tool.ask（ask_user 内嵌提问）需要额外的非终止事件接线与卡片收尾；
            # agent-render 实测约 20.9KB，显式上调到 22KB（仍然只消费事件、不组装 prompt/循环）。
            # 2026-12-23：prompt.progress → prefill 动作的少量映射（不组装 prompt/循环），实测 22,514 B。
            # 2026-12-23 审计修复：FE-02/FE-21 的发送启动锁与首个事件前失败恢复、FE-03 失败后主动对账、
            # SEC-03 审批 reason/risks 透传，agent-render 实测 22,993 B → 单独阈值 24,000 B。
            self.assertLess(files[name], 24_000, f"{name} 变胖了，检查是不是又长出了控制面逻辑")

    def test_no_build_step_added(self):
        """零构建步骤是硬约束：web/ 下不允许出现打包产物或 package.json。"""
        self.assertFalse((WEB / "package.json").exists(), "web/ 下不该有 package.json")
        self.assertFalse((ROOT / "package.json").exists(), "仓库根不该有 package.json（无构建步骤）")


if __name__ == "__main__":
    unittest.main()
