(function () {
// components-download.js —— 设置里的组件与下载卡片。
  const ComponentsDownload = (function () {
    let busy = false;
    let bound = false;
    let poll = 0;
    const CATEGORY_TEXT = { runtime: "推理运行时", mcp: "MCP 服务器", "app-update": "TLH 更新", extension: "扩展" };

    function el(id) { return document.getElementById(id); }

    function setError(message) {
      const box = el("componentsError");
      if (!box) return;
      box.textContent = message || "";
      box.hidden = !message;
    }

    function setHint(text) {
      const box = el("componentsHint");
      if (box) box.textContent = text || "—";
    }

    async function mirror(body) {
      const info = (await call("/api/components/mirror-order", body || {})).mirrorOrder;
      el("componentsMirrorOrder").value = info.env || (info.configured && info.configured.length ? info.configured : info.effective || []).join(", ");
    }

    function saveMirror() {
      mirror({ order: el("componentsMirrorOrder").value }).catch((err) => {
        setError(String(err && err.message || err));
      });
    }

    function activeText(ref) {
      if (!ref || !ref.version) return I18N.t("未安装");
      return String(ref.version) + (ref.variant ? " / " + String(ref.variant) : "");
    }

    function escAttr(text) {
      return esc(String(text == null ? "" : text));
    }

    function render(data) {
      const box = el("componentsList");
      if (!box) return;
      const snapshot = (data && data.snapshot && data.snapshot.components) || {};
      const index = Array.isArray(data && data.index) ? data.index : [];
      const tasks = Array.isArray(data && data.tasks) ? data.tasks : [];
      const ids = [];
      index.forEach((spec) => {
        const cid = String((spec && spec.id) || "");
        if (cid && ids.indexOf(cid) < 0) ids.push(cid);
      });
      Object.keys(snapshot).forEach((cid) => { if (ids.indexOf(cid) < 0) ids.push(cid); });
      if (!ids.length) {
        box.innerHTML = '<div class="hintx">' + esc(I18N.t("组件列表为空")) + "</div>";
        setHint(I18N.t("组件列表为空"));
        return;
      }
      setHint(I18N.t("安装 / 回滚可能需要一些时间"));
      box.innerHTML = ids.map((cid) => {
        const spec = index.find((item) => item && item.id === cid) || null;
        const state = snapshot[cid] || null;
        const active = state && state.active ? state.active : null;
        const previous = state && state.previous ? state.previous : null;
        const pinned = !!(state && state.pinned);
        const running = tasks.some((t) => t && t.component === cid);
        const name = spec && spec.name ? String(spec.name) : cid;
        const category = spec && spec.category ? String(spec.category) : "";
        const categoryText = category ? I18N.t(CATEGORY_TEXT[category] || category) : "";
        const versions = (spec && Array.isArray(spec.versions)) ? spec.versions : [];
        const versionOpts = versions.map((version) => {
          const value = escAttr(version && version.version);
          return '<option value="' + value + '">' + esc(String((version && version.version) || "")) + "</option>";
        }).join("");
        const seen = {};
        let variantOpts = "";
        versions.forEach((version) => {
          (Array.isArray(version && version.variants) ? version.variants : []).forEach((variant) => {
            const key = String((variant && variant.name) || "");
            if (!key || seen[key]) return;
            seen[key] = true;
            const label = key + " · " + String((variant && variant.platform) || "") + "-"
              + String((variant && variant.arch) || "") + " · " + String((variant && variant.installType) || "");
            variantOpts += '<option value="' + escAttr(key) + '" data-install="'
              + escAttr((variant && variant.installType) || "") + '">' + esc(label) + "</option>";
          });
        });
        const summary = I18N.t("当前：{active} · 上一版：{previous}", {
          active: activeText(active),
          previous: activeText(previous),
        });
        const picks = versions.length
          ? '<div class="rowline comp-pick">'
            + '<select class="comp-version" aria-label="' + escAttr(I18N.t("版本")) + '">' + versionOpts + "</select>"
            + '<select class="comp-variant" aria-label="' + escAttr(I18N.t("变体")) + '">' + variantOpts + "</select>"
            + "</div>"
            + '<div class="rowline">'
            + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="' + (running ? "cancel" : "install") + '">'
            + esc(I18N.t(running ? "取消" : "安装 / 更新")) + "</button>"
            + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="link">'
            + esc(I18N.t("绑定本地路径…")) + "</button>"
            + "</div>"
          : "";
        return '<div class="comp-item" data-comp-row="' + escAttr(cid) + '" data-pinned="'
          + (pinned ? "1" : "0") + '">'
          + '<div class="comp-head">'
          + (categoryText ? '<span class="comp-badge comp-cat">' + esc(categoryText) + "</span>" : "")
          + '<b>' + esc(name) + "</b> "
          + '<span class="hintx">' + esc(cid) + "</span>"
          + (pinned ? '<span class="comp-badge">' + esc(I18N.t("已固定")) + "</span>" : "")
          + "</div>"
          + '<div class="hintx">' + esc(summary) + "</div>"
          + picks
          + '<div class="rowline">'
          + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="rollback"'
          + (previous ? "" : " disabled") + ">" + esc(I18N.t("回滚")) + "</button>"
          + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="cleanup">'
          + esc(I18N.t("清理")) + "</button>"
          + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="pin">'
          + esc(pinned ? I18N.t("取消固定") : I18N.t("固定")) + "</button>"
          + '<button type="button" data-comp="' + escAttr(cid) + '" data-act="uninstall">'
          + esc(I18N.t("卸载")) + "</button>"
          + "</div></div>";
      }).join("");
    }

    async function call(path, body) {
      const res = await window.apiPost(path, body);
      if (res && res.ok === false) throw new Error(res.error || I18N.t("操作失败"));
      return res;
    }

    async function run(act, cid, row) {
      if (busy) return;
      const versionEl = row ? row.querySelector(".comp-version") : null;
      const variantEl = row ? row.querySelector(".comp-variant") : null;
      const version = versionEl ? versionEl.value : "";
      const variant = variantEl ? variantEl.value : "";
      let path = "";
      const body = { id: cid };
      if (act === "install") {
        path = "/api/components/tasks/start";
        body.version = version;
        body.variant = variant;
      } else if (act === "cancel") {
        path = "/api/components/tasks/cancel";
      } else if (act === "link") {
        path = "/api/components/link";
        body.version = version;
        body.variant = variant;
        const target = window.prompt(I18N.t("绑定路径（本地文件或目录）"));
        if (!target) return;
        body.path = target;
      } else if (act === "rollback") {
        path = "/api/components/rollback";
      } else if (act === "cleanup") {
        path = "/api/components/cleanup";
      } else if (act === "pin") {
        path = "/api/components/pin";
        body.pinned = !row || row.getAttribute("data-pinned") !== "1";
      } else if (act === "uninstall") {
        if (!window.confirm(I18N.t("确定卸载组件 {id}？", { id: cid }))) return;
        path = "/api/components/uninstall";
      } else {
        return;
      }
      busy = true;
      setError("");
      setHint(I18N.t("正在处理…"));
      try {
        await call(path, body);
        busy = false;
        await refresh();
        if (act === "install") watch(cid);
      } catch (err) {
        busy = false;
        setHint("—");
        setError(I18N.t("组件操作失败：{msg}", { msg: String((err && err.message) || err) }));
      }
    }

    async function watch(cid) {
      try {
        const t = (await call("/api/components/tasks/status", { id: cid })).task;
        if (t && t.active) {
          setHint(I18N.t("正在处理…") + " " + (t.progress || ""));
          poll = setTimeout(() => watch(cid), 600);
          return;
        }
        poll = 0;
        await refresh();
        if (t && t.status === "failed") setError(String(t.error || ""));
      } catch (err) {
        poll = 0;
        setError(String(err));
      }
    }

    function bind() {
      if (bound) return;
      if (!el("componentsDownload")) return;
      const box = el("componentsList");
      const reload = el("componentsReload");
      if (!box || !reload) return;
      bound = true;
      box.addEventListener("click", (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest("[data-act]") : null;
        if (!btn) return;
        const cid = btn.getAttribute("data-comp") || "";
        const act = btn.getAttribute("data-act") || "";
        const row = btn.closest("[data-comp-row]");
        if (!cid || !act) return;
        run(act, cid, row);
      });
      reload.addEventListener("click", () => { refresh(); });
      const save = el("componentsMirrorSave");
      if (save) save.addEventListener("click", saveMirror);
    }

    async function refresh() {
      bind();
      if (busy) return;
      const box = el("componentsList");
      if (!box) return;
      busy = true;
      setHint(I18N.t("正在处理…"));
      try {
        const data = await call("/api/components/list", {});
        setError("");
        render(data);
        await mirror({}).catch(() => {});
      } catch (err) {
        setHint("—");
        setError(I18N.t("组件操作失败：{msg}", { msg: String((err && err.message) || err) }));
      } finally {
        busy = false;
      }
    }

    return { refresh: refresh };
  })();

  // ---- 显式导出 ----
  window.ComponentsDownload = ComponentsDownload;
})();
