// recommend-ctx.js —— 一键推荐的上下文档位、原生上限比较与提示同步。
// 与 recommend.js 共享页面全局；单独成文件避免 recommend.js 超过 600 行。
(function () {
  const STEPS = [8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576];

  function label(v) {
    const n = Number(v) || 0;
    if (n === 1048576) return "1M";
    const k = Math.round((n / 1024) * 10) / 10;
    return k + "K";
  }

  // GGUF 读不到原生上限时给 8K–1M 全部标准档；读到时先给不超过上限的 2 的幂，
  // 再把原生上限本身补进末尾（200K -> 8/16/32/64/128/200；512K -> 8..512）。
  function tiers(native) {
    const n = Number(native) || 0;
    if (!n) return STEPS.slice();
    const out = STEPS.filter((v) => v < n);
    out.push(n);
    return out.sort((a, b) => a - b);
  }

  function chipsHtml(native) {
    return tiers(native).map((v) =>
      '<button type="button" data-rec-ctx="' + v + '">' + label(v) + "</button>").join("");
  }

  function over(ctx, native) {
    const n = Number(native) || 0;
    return n > 0 && (Number(ctx) || 0) > n;
  }

  function syncWarning(input, warn, native, T) {
    if (!warn) return;
    const ctx = Number(input && input.value) || 0;
    const on = over(ctx, native);
    warn.style.display = on ? "" : "none";
    warn.textContent = on
      ? T("每会话上下文 {ctx} 超过模型原生上下文 {native}，可能出现质量下降、速度变慢或运行不稳定。", {
          ctx: label(ctx), native: label(native),
        })
      : "";
  }

  window.TLRecCtx = { STEPS, label, tiers, chipsHtml, over, syncWarning };
})();
