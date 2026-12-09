"""联网配置（[web] 段）的唯一持有者。

tools / core.net / core.search 共享同一个可变的 WEB 字典；
set_web_config() 只做就地 update，不重新绑定，所以各处 import 到的都是同一对象。
"""
from __future__ import annotations

# 联网配置由 ctl.py 在调用工具前从 [web] 段注入
WEB = {
    "enabled": False,
    "engine": "bing",
    "fallback": "360",   # Bing 搜不到时用哪个兜底引擎（360 / none）
    "max_results": 5,      # 最终交给模型几条
    "scan_pages": 3,       # 扫描几页结果（每页 10 条）
    "fetch_pages": 2,      # 抓取前几条的正文
    "fetch_chars": 1600,   # 每条正文摘录上限
    "max_chars": 8000,
    "search_budget": 90,   # 单次搜索的总预算（秒）；以前没登记，ini 里写了也被丢弃（审计 P1-13）
    "timeout": 15,
    # 每个引擎可以单独配超时：timeout_<engine> > timeout。空串 = 回落到全局 timeout。
    # 键必须在这里登记，set_web_config() 只接受已知键，否则 ini 里写了也传不进来。
    "timeout_searxng": "",
    "timeout_custom": "",
    "timeout_wiki": "",
    "timeout_github": "",
    "timeout_arxiv": "",
    "timeout_hn": "",
    "block_private": True,
    "render": "auto",          # 浏览器渲染：off / auto（直连失败才渲染）/ always
    "render_timeout": 45,
    "render_max_kb": 4096,
    "site_api": True,          # 优先走站点接口（B 站 / GitHub / 知乎）
    "search_fallback": True,   # 抓不到时退回搜索摘要
    "use_system_proxy": False, # 走系统代理（Clash/加速器）；默认直连
    "engine_fail_limit": 2,    # 连续失败几次就熔断该引擎
    "engine_cooldown": 300,    # 熔断冷却秒数
    "jina": True,              # 直连失败时用 Jina Reader 兜底（JS 重页面 / PDF）
    "jina_base": "https://r.jina.ai/",
    # 搜索 provider：自建 SearXNG（零 key，本地优先）
    "searxng": "",              # 例如 http://127.0.0.1:8888；空=不用
    # 自定义 JSON 搜索接口：{q} / {n} 会被替换成查询词和条数
    "custom_api": "",
    "custom_api_headers": "",   # 形如 "X-API-Key: xxx; Accept: application/json"
}


def set_web_config(cfg: dict) -> None:
    """就地更新联网配置。只接受已登记的键（含 per-engine 的 timeout_<engine>）。"""
    WEB.update({k: v for k, v in (cfg or {}).items() if k in WEB})
