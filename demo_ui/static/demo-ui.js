/* Shared behaviour of the demo apps: one way to show notifications. See demo_ui/README.md. */
(() => {
  const KINDS = ["info", "success", "warning", "error", "busy"];
  const check = (kind) => { if (!KINDS.includes(kind)) throw new Error(`unknown notice kind ${kind}`); };
  const text = (message) => String(message?.message ?? message ?? "");
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

  // Show `message` (text or an Error) in `target` (element or selector); an empty message clears it.
  function notify(target, message, kind = "info") {
    check(kind);
    const el = typeof target === "string" ? document.querySelector(target) : target;
    el.classList.remove(...KINDS);
    el.classList.toggle("notice", !!message);
    if (message) el.classList.add(kind);
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    el.textContent = text(message);
  }

  // The same notification as HTML, for pages that build their markup as a string.
  function notice(message, kind = "info") {
    check(kind);
    return `<div class="notice ${kind}">${esc(text(message))}</div>`;
  }

  const icons = {
    trash: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 10v6M14 10v6"/></svg>',
  };

  // A bin button, as HTML, for an entry of a list; `what` says what it deletes ("run 12ab").
  const trashButton = (what) =>
    `<button class="icon danger del" type="button" title="Delete" aria-label="Delete ${esc(what)}">${icons.trash}</button>`;

  window.DemoUI = { notify, notice, esc, icons, trashButton };
})();
