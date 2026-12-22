// console_dropdown_lifecycle.test.cjs —— 控制台自绘下拉的生命周期/刷新运行时测试。
//
// 覆盖：语言切换 refreshAll 重建按钮文案与已打开菜单；弹窗整体移除、innerHTML 替换
// 时的 teardown（挂 body 的菜单、监听与 observer）。交互/键盘/滚动见
// console_dropdown.test.cjs；共享 VM/DOM 夹具在 tests/_console_dropdown_dom.cjs。
"use strict";

const { createChecker, boot, addSelect, click } = require("../_console_dropdown_dom.cjs");

const { check, finish } = createChecker();

// ---- 5) 语言切换：refreshAll 重建按钮文案和已打开菜单 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["Off", "Auto"], 0);
  dom.flush();
  const st = sel._tlsel;
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.children[0].textContent === "Off", "菜单初始文案");
  sel.options[0].textContent = "关闭";
  sel.options[1].textContent = "自动";
  TLSelect.refreshAll();
  check(st.btn.querySelector(".tlsel-label").textContent === "关闭", "语言切换后按钮文案应重建");
  check(st.menu.children[0].textContent === "关闭" && st.menu.children[1].textContent === "自动",
    "已打开的菜单也要按新词条重建");
  check(st.menu.classList.contains("show"), "refreshAll 不应把打开着的菜单关掉");
  dom.flush();
}

// ---- 7) 弹窗整体移除时，挂在 body 的菜单也要被清理 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const dialog = new dom.Elem("div");
  dialog.className = "rec-mask";
  const sel = dom.makeSelect(["甲", "乙"], 0);
  dialog.appendChild(sel);
  dom.doc.body.appendChild(dialog);
  dom.flush();
  check(TLSelect.count() === 1, "弹窗里的 select 应被接管");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 1, "菜单应挂到 body");
  dialog.remove();
  dom.flush();
  check(TLSelect.count() === 0, "弹窗移除后应 teardown");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 0, "弹窗移除后挂 body 的菜单应删除");
  check(dom.observerCount() === 1, "弹窗移除后每个 select 的选项 observer 应 disconnect");
}

// ---- 8) 用 innerHTML 换掉弹窗内容（推荐弹窗的用法）也要 teardown 旧 select ----
{
  const { dom, sandbox, TLSelect } = boot();
  const host = new dom.Elem("div");
  host.id = "recBody";
  dom.doc.body.appendChild(host);
  dom.flush();
  const inner = new dom.Elem("div");
  for (let i = 0; i < 2; i++) inner.appendChild(dom.makeSelect(["甲", "乙"], 0));
  host.appendChild(inner);
  dom.flush();
  check(TLSelect.count() === 2, "innerHTML 首次内容里的 select 应被接管");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 2, "应有两个 body 菜单");

  host.innerHTML = "";     // 推荐弹窗换页 / 返回修改：整块内容被替换
  dom.flush();
  check(TLSelect.count() === 0, "innerHTML 换掉内容后旧 select 应 teardown");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 0, "innerHTML 换掉内容后旧菜单应删除");
  check(dom.observerCount() === 1, "innerHTML 换掉内容后旧选项 observer 应 disconnect");

  // 换进来的新内容还能正常接管
  const inner2 = new dom.Elem("div");
  const sel2 = dom.makeSelect(["丙", "丁"], 0);
  inner2.appendChild(sel2);
  host.appendChild(inner2);
  dom.flush();
  check(TLSelect.count() === 1, "新内容里的 select 应被接管");
  click(dom, sel2._tlsel.btn);
  check(sel2._tlsel.menu.classList.contains("show"), "新接管的下拉应能正常打开");
}

// ---------------------------------------------------------------- 结果

finish("控制台自绘下拉生命周期测试");
