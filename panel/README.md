# panel/

控制台（纯标准库 Python，只监听本机回环）。

完整说明见 `docs/USAGE.md`、`docs/INSTALL.md` 与 `docs/CONFIG.md`；这里只留排障最短路径：

| 想知道 | 看哪里 |
|---|---|
| 怎么启动 / 端口 | `docs/INSTALL.md`「快速开始（Windows）」/「Linux」；`python app.py --port 8090` |
| 配置项含义 | `docs/CONFIG.md` + `scripts/llama.conf.example.ini` 的注释 |
| 接口清单 | `panel/api/get_routes.py`；POST 按域拆在 `api/post_sys.py` / `post_models.py` / `post_pool.py`，由 `api/post_routes.py` 合并成 `ROUTES` |
| 数据落在哪 | `panel/data/`（会话、模型外观、bench）、`panel/backups/`（配置备份）、`logs/` |

> 早期版本的这份 README 描述的是 `llama-panel/` 旧布局（含 `启动面板.cmd`、`screen.png`），
> 与现在的 `panel/` 已完全不符，已删除。
