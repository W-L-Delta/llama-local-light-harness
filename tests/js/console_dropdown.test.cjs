// console_dropdown.test.cjs —— 控制台自绘下拉（panel/assets/ui/dropdown.js）运行时测试。
//
// 覆盖交互与资源管理：
//   1. 基础接管 + ARIA 属性；键盘导航（方向键/Home/End/Enter/Space/Esc/Tab）；
//   2. 鼠标开关 / 点选 / 点外面关闭；
//   3. document 级监听只注册一份，反复插删弹窗不累积 DOM / 监听 / observer；
//   4. 滚动：内部容器滚动不关菜单，按钮真移动才重定位，滚出视口才关闭。
//
// 语言刷新与弹窗 teardown 见 console_dropdown_lifecycle.test.cjs；共享 VM/DOM 夹具在
// tests/_console_dropdown_dom.cjs。
"use strict";

const { createChecker, boot, addSelect, click, evInput } = require("../_console_dropdown_dom.cjs");

const { check, finish } = createChecker();

// ---- 1) 基础接管 + ARIA 属性 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙", "丙"], 1);
  dom.flush();
  const st = sel._tlsel;
  check(!!st, "select 没有被 TLSelect 接管");
  if (st) {
    check(dom.doc.body.children.includes(st.wrap), "包装 span 应该插到 select 原位置");
    check(st.wrap.children.includes(sel), "原生 select 应该保留在包装 span 里");
    check(dom.doc.body.children.includes(st.menu), "menu 应挂在 body 上");
    check(st.btn.getAttribute("aria-haspopup") === "listbox", "按钮缺 aria-haspopup=listbox");
    check(st.btn.getAttribute("aria-expanded") === "false", "初始 aria-expanded 应为 false");
    check(st.btn.getAttribute("aria-controls") === st.menu.id, "aria-controls 应指向菜单 id");
    check(st.menu.getAttribute("role") === "listbox", "菜单缺 role=listbox");
    check(st.menu.children.length === 3, "菜单项数量应等于 options 数量");
    check(st.menu.children.every((it) => it.getAttribute("role") === "option"), "菜单项缺 role=option");
    check(st.menu.children[1].getAttribute("aria-selected") === "true", "选中项的 aria-selected 应为 true");
    check(st.btn.querySelector(".tlsel-label").textContent === "乙", "按钮文案应初始化成选中项");
    check(sel.tabIndex === -1, "原生 select 应从 Tab 顺序里移除");
  }
}

// ---- 2) 键盘：Enter/Space/ArrowDown 打开，高亮移动，Enter 选择，Esc/Tab 关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙", "丙"], 0, [1]);   // 中间项 disabled
  dom.flush();
  const st = sel._tlsel;

  const down = dom.key("ArrowDown");
  st.btn.dispatchEvent(down);
  check(down.defaultPrevented, "按钮上按 ArrowDown 应 preventDefault（避免滚动页面）");
  check(st.menu.classList.contains("show"), "按钮上按 ArrowDown 应打开菜单");
  check(st.btn.getAttribute("aria-expanded") === "true", "打开后 aria-expanded 应为 true");
  check(dom.activeElement === st.menu.children[0], "打开后焦点应在选中项上");
  check(st.menu.getAttribute("aria-activedescendant") === st.menu.children[0].id,
    "aria-activedescendant 应指向激活项");
  check(st.menu.children[0].tabIndex === 0 && st.menu.children[2].tabIndex === -1,
    "roving tabindex：只有激活项 tabIndex=0");

  // 跳过 disabled 的乙
  const ev1 = dom.key("ArrowDown");
  dom.activeElement.dispatchEvent(ev1);
  check(st.menu.children[2].classList.contains("active"), "ArrowDown 应跳过 disabled 项");
  check(dom.activeElement === st.menu.children[2], "移动高亮后焦点跟着走");
  check(st.menu.getAttribute("aria-activedescendant") === st.menu.children[2].id,
    "aria-activedescendant 应跟着高亮更新");
  check(st.menu.children[2].tabIndex === 0 && st.menu.children[0].tabIndex === -1,
    "roving tabindex 应跟着高亮移动");

  const home = dom.key("Home");
  dom.activeElement.dispatchEvent(home);
  check(st.menu.children[0].classList.contains("active"), "Home 应回到第一项");
  const end = dom.key("End");
  dom.activeElement.dispatchEvent(end);
  check(st.menu.children[2].classList.contains("active"), "End 应到最后一项");

  // 回车选择
  const seen = evInput(dom, sel);
  const enter = dom.key("Enter");
  dom.activeElement.dispatchEvent(enter);
  check(enter.defaultPrevented, "选项上按 Enter 应 preventDefault");
  check(sel.selectedIndex === 2, "Enter 应选中当前高亮项");
  check(seen.join(",") === "input,change", "选项选择应依次派发 input、change，实际：" + seen.join(","));
  check(!st.menu.classList.contains("show"), "选择后菜单应关闭");
  check(st.btn.getAttribute("aria-expanded") === "false", "选择后 aria-expanded 应回到 false");
  check(dom.activeElement === st.btn, "选择后焦点应回到按钮");

  // Space 打开、Escape 关闭
  const space = dom.key(" ");
  st.btn.dispatchEvent(space);
  check(st.menu.classList.contains("show"), "按钮上按 Space 应打开菜单");
  const esc = dom.key("Escape");
  dom.activeElement.dispatchEvent(esc);
  check(!st.menu.classList.contains("show"), "Escape 应关闭菜单");
  check(dom.activeElement === st.btn, "Escape 后焦点应回到按钮");
  check(st.menu.getAttribute("aria-activedescendant") === null, "关闭后应清掉 aria-activedescendant");

  // ArrowUp 打开时从末项开始
  const up = dom.key("ArrowUp");
  st.btn.dispatchEvent(up);
  check(st.menu.classList.contains("show"), "ArrowUp 也应能打开菜单");
  check(st.menu.children[2].classList.contains("active"), "ArrowUp 打开时应高亮最后一项");
  const esc2 = dom.key("Escape");
  dom.activeElement.dispatchEvent(esc2);

  // Tab 关闭菜单，焦点回按钮，且不吞掉 Tab 的默认行为
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.classList.contains("show"), "重新打开菜单");
  const tab = dom.key("Tab");
  dom.activeElement.dispatchEvent(tab);
  check(!st.menu.classList.contains("show"), "Tab 应关闭菜单");
  check(dom.activeElement === st.btn, "Tab 后焦点应回到按钮（默认 Tab 从按钮继续）");
  check(!tab.defaultPrevented, "Tab 不能 preventDefault，否则用户要按两次");
}

// ---- 3) 鼠标：按钮开关、选项点击、点外面关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙"], 0);
  dom.flush();
  const st = sel._tlsel;
  click(dom, st.btn);
  check(st.menu.classList.contains("show"), "鼠标点按钮应打开菜单");
  click(dom, st.btn);
  check(!st.menu.classList.contains("show"), "再点按钮应关闭菜单");
  click(dom, st.btn);
  const seen = evInput(dom, sel);
  click(dom, st.menu.children[1]);
  check(sel.selectedIndex === 1, "鼠标点选项应选中");
  check(seen.join(",") === "input,change", "鼠标选择也要派发 input + change");
  check(!st.menu.classList.contains("show"), "鼠标选择后菜单应关闭");
  click(dom, st.btn);
  dom.doc.body.dispatchEvent(new dom.Event("click", { bubbles: true }));
  check(!st.menu.classList.contains("show"), "点菜单外面应关闭菜单");
}

// ---- 4) document 级监听只注册一份；反复插删弹窗不累积 DOM / 监听 / observer ----
{
  const { dom, sandbox, TLSelect } = boot();
  const baseClick = dom.doc.listenerCount("click");
  const baseKey = dom.doc.listenerCount("keydown");
  const baseScroll = dom.doc.listenerCount("scroll");
  const baseResize = dom.win._listeners.filter((l) => l.type === "resize").length;
  check(baseClick === 1 && baseKey === 1 && baseScroll === 1,
    "document 级 click/keydown/scroll 应各只有一份共享监听，实际 click=" + baseClick
    + " keydown=" + baseKey + " scroll=" + baseScroll);
  check(baseResize === 1, "window resize 应只有一份共享监听");
  const baseMenu = dom.doc.querySelectorAll(".tlsel-menu").length;

  const wrapper = new dom.Elem("div");
  dom.doc.body.appendChild(wrapper);
  for (let round = 0; round < 12; round++) {
    const dialog = new dom.Elem("div");
    dialog.className = "mcard-mask";
    for (let i = 0; i < 3; i++) dialog.appendChild(dom.makeSelect(["a", "b"], 0));
    wrapper.appendChild(dialog);
    dom.flush();
    check(dom.doc.querySelectorAll(".tlsel").length === 3,
      "第 " + round + " 轮：当前弹窗里的 3 个 select 应被接管，实际 "
      + dom.doc.querySelectorAll(".tlsel").length);
    dialog.remove();
    dom.flush();
    check(dom.doc.querySelectorAll(".tlsel").length === 0,
      "第 " + round + " 轮：弹窗移除后包装 span 应全部消失");
    check(dom.doc.querySelectorAll(".tlsel-menu").length === baseMenu,
      "第 " + round + " 轮：挂在 body 上的菜单没有 teardown，DOM 持续增长");
  }
  check(dom.observerCount() === 1, "teardown 后应只剩 document 级 observer，实际 " + dom.observerCount());
  check(dom.doc.listenerCount("click") === baseClick
    && dom.doc.listenerCount("keydown") === baseKey
    && dom.doc.listenerCount("scroll") === baseScroll,
    "反复开关弹窗不应增加 document 级监听");
  check(dom.win._listeners.filter((l) => l.type === "resize").length === baseResize,
    "反复开关弹窗不应增加 window resize 监听");

  // 反复扫描/开关后仍能正常工作（不是把别的东西一起清掉了）
  const sel = dom.makeSelect(["x", "y"], 0);
  dom.doc.body.appendChild(sel);
  dom.flush();
  click(dom, sel._tlsel.btn);
  check(sel._tlsel.menu.classList.contains("show"), "反复开关弹窗后下拉仍应可用");
  sel._tlsel.btn.dispatchEvent(dom.key("Escape"));
  sel._tlsel.btn.dispatchEvent(dom.key("Escape"));
}

// ---- 6) 滚动：内部容器滚动不关菜单，按钮真移动才重定位，滚出视口才关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  // 页面里放一个像 #logPre 那样的滚动容器
  const logBox = new dom.Elem("pre");
  logBox.id = "logPre";
  dom.doc.body.appendChild(logBox);
  const sel = addSelect(dom, ["甲", "乙"], 0);
  dom.flush();
  const st = sel._tlsel;
  const topBefore = () => st.menu.style.top;
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.classList.contains("show"), "菜单应打开");
  const pos0 = topBefore();

  // 日志自动滚动：scroll 事件发在 #logPre 上，按钮没动 → 菜单必须留着
  for (let i = 0; i < 3; i++) {
    logBox.scrollTop = 100 * (i + 1);
    logBox.dispatchEvent(new dom.Event("scroll"));
  }
  check(st.menu.classList.contains("show"), "#logPre 自身滚动不应关闭下拉菜单");
  check(topBefore() === pos0, "#logPre 自身滚动不应移动菜单");

  // 页面滚动：按钮位置变了 → 菜单跟着重定位
  st.btn._rect = { left: 20, top: 140, width: 140, height: 26 };
  dom.doc.dispatchEvent(new dom.Event("scroll"));
  check(st.menu.classList.contains("show"), "页面滚动（按钮移动）后菜单应保持打开并重定位");
  const pos1 = topBefore();
  check(pos1 !== pos0, "按钮位置变化后菜单 top 应更新，实际仍是 " + pos1);

  // 窗口缩放：重新量位置，菜单仍开
  st.btn._rect = { left: 400, top: 200, width: 160, height: 26 };
  dom.fireWindow("resize");
  check(st.menu.classList.contains("show"), "resize 后菜单应保持打开并重定位");
  check(topBefore() !== pos1, "resize 后菜单位置应更新");

  // 按钮滚出视口：菜单不能悬空
  st.btn._rect = { left: 20, top: -500, width: 140, height: 26 };
  dom.doc.dispatchEvent(new dom.Event("scroll"));
  check(!st.menu.classList.contains("show"), "按钮滚出视口后菜单应关闭");
}

// ---------------------------------------------------------------- 结果

finish("控制台自绘下拉测试");
