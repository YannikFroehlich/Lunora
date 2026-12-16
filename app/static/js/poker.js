(() => {
  document.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-poker-copy]");
    if (!btn) return;
    const url = btn.getAttribute("data-poker-copy");
    if (!url || !navigator.clipboard) return;
    navigator.clipboard.writeText(url).then(() => {
      const original = btn.innerHTML;
      btn.textContent = "Link kopiert";
      window.setTimeout(() => {
        btn.innerHTML = original;
      }, 1800);
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const tag = event.target?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || event.target?.isContentEditable) {
      return;
    }
    const idx = Number.parseInt(event.key, 10);
    if (!Number.isInteger(idx) || idx < 1 || idx > 9) return;
    const cardBtn = document.querySelector(`[data-poker-card-index="${idx}"]:not(:disabled)`);
    if (cardBtn) {
      event.preventDefault();
      cardBtn.click();
    }
  });
})();
