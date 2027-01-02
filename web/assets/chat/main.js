// main.js —— 对话页唯一的模块入口。
//
// 用浏览器原生 ES module 的静态 import 表达依赖顺序：叶子模块仍是带显式 window 导出清单的
// IIFE（同一份源码可直接被 Node vm 测试加载），这里只负责按顺序求值。新增/调整模块顺序
// 只改本文件；chat.html 只保留 theme-boot（首屏同步经典脚本）、katex（第三方经典脚本）和本入口。
import "../i18n.js";
import "./i18n.js";
import "./i18n-context.js";
import "./pure.js";
import "./syntax.js";
import "./core.js";
import "./markdown.js";
import "./dialogs.js";
import "../../ui-assets/ui/pick-file.js";
import "./tooltip.js";
import "../../ui-assets/ui/dropdown.js";
import "../../ui-assets/ui/i18n-en-update.js";
import "./state.js";
import "./sidebar-dnd.js";
import "./render-sidebar.js";
import "./render-ctx.js";
import "./render-meta.js";
import "./model-attribution.js";
import "./render-msg.js";
import "./render.js";
import "./width-controls.js";
import "./turn-rail.js";
import "./settings.js";
import "./workspaces.js";
import "./send.js";
import "./summarize.js";
import "./tools-policy.js";
import "./tools-ui.js";
import "./tools.js";
import "./agent-client.js";
import "./agent-status.js";
import "./agent-events-v2.js";
import "./agent-render.js";
import "./agent-runs.js";
import "./soft-refresh.js";
import "./queue.js";
import "./events-input.js";
import "./events-model.js";
import "./settings-markup.js";
import "../../ui-assets/ui/settings-tabs.js";
import "./components-download.js";
import "./events-settings.js";
import "../../ui-assets/ui/update-assistant.js";
import "./events.js";
import "./context-view.js";
import "./context-panel.js";
import "./init.js";
import "./skins.js";
