# 服务端控制面验收清单

> **2026-12-12 起浏览器只有一条控制面**：会话的 prompt 组装、工具循环、流式解析、会话写入
> 全在面板里（`panel/agent/*`）。浏览器只剩渲染与 UI 状态，`tools.js` 的 `send()` 是一层
> 委托。旧的浏览器循环与「工具循环走面板」开关已经删除，回退只能靠 `git revert`。
>
> 阶段 3 的退出标准里，「默认走服务端 loop」已达成；「连续使用一周无回归」仍然只能靠时间。

## 五条必做（每条都对应一个曾经出过问题的地方）

前四条已自动化（`tests/test_browser_sse_smoke.py` 用无头 Edge 驱动真聊天页，18 秒跑完），
第五条由 `tests/test_api_agent_http.py` 的 6 并发真进程测试覆盖。

1. **纯文本对话**：发一句普通问题 → 流式出字、思考块正常、结束后用量条显示。
   *自动化：`test_2_chat_page_end_to_end`。*
2. **只读工具**：让它「读一下 README 并总结」→ 工具卡片、第二轮请求里有回执、回答引用文件内容。
   *自动化：`test_1_browser_consumes_the_event_stream` + CLI E2E 的 read 轮。*
3. **写操作审批**：让它写文件 → 弹审批框；拒绝则文件不存在且模型收到"用户拒绝执行"，
   允许则文件写入、回答继续，审计都有记录。
   *自动化：`test_3_approval_allow_writes_the_file` / `test_4_approval_deny_does_not_write`。*
4. **中断**：长回答中途点停止 → 半截回答保留；刷新后仍能看到带「中断」标记的这一轮。
   *自动化：`test_5_abort_keeps_partial_answer` + `test_api_agent_http` 的断线用例。*
5. **多窗口**：两个窗口同时用一个会话 → 不互相覆盖。
   *自动化：`test_api_agent_http` 的 6 并发真进程 + `test_agent_sessions` 的 8 线程用例。
   UI 上的"重新加载"提示仍建议人眼确认一次。*

## 回退路径

现在**没有**运行时开关。回退靠 git：

```powershell
cd D:\llama-local
git log --oneline | Select-String "legacy browser control plane"   # 找到删除前的提交
git revert <那个提交>
```

删除前最后可用的形态是 `9882b85`（旧循环冻结、默认已走服务端）。

## 已知差异

- **i18n 词条**仍在浏览器（`web/assets/chat/i18n.js`），只有工具描述做到了"服务端一份"。
  设计文档 §6 阶段 4 的这条尚未做完。
- 事件流里的审批交互只覆盖"需要确认"的工具；「始终允许」勾选后的长期行为没有专门验证。
- **延迟预算**（设计 §9）没有实测：需要真模型 + 真前端，本环境只能测服务端一跳。
