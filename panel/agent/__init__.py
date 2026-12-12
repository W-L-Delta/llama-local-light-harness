# -*- coding: utf-8 -*-
"""面板侧控制面（C 迁移）。

阶段 0 只有两个纯模块：

- `events.py`  事件协议（schema / 序列化 / 顺序与终止校验，不做 IO）
- `prompt.py`  消息组装（纯函数，不读文件、不读环境变量、不发请求）

后续阶段的 `transport` / `executor` / `loop` / `sessions` 会放在同一目录，
依赖方向见设计文档 §4：`api/cli → loop → {prompt, transport, executor, sessions, events}`，
`loop` 不得 import `api`，`prompt` 不得 import `sessions`。
"""
