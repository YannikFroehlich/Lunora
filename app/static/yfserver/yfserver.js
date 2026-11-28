/* yfserver design system v2 – im <head> ohne defer einbinden, damit die Seite nicht im falschen Farbmodus aufblitzt.
   - Farbmodus auto → hell → dunkel über jeden <button data-yf-theme> (Icon wird eingesetzt), gespeichert unter "yf-theme".
   - .yf-field: setzt placeholder=" ", damit das Label per CSS wandern kann (Django-Widgets ohne Änderung).
   - .yf-app: Lichtfleck folgt der Maus, das Licht oben nimmt die App-Farbe (--app) an. */
(() => {
  const KEY = 'yf-theme', root = document.documentElement;
  const NEXT = { auto: 'light', light: 'dark', dark: 'auto' };
  const TITLE = { auto: 'Farbmodus: automatisch', light: 'Farbmodus: hell', dark: 'Farbmodus: dunkel' };
  const ICON = {
    auto: '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/>',
    light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    dark: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  };
  const read = () => { try { return localStorage.getItem(KEY) || 'auto'; } catch { return 'auto'; } };
  const apply = (mode) => {
    if (mode === 'auto') root.removeAttribute('data-theme'); else root.dataset.theme = mode;
    document.querySelectorAll('[data-yf-theme]').forEach((b) => {
      b.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[mode]}</svg>`;
      b.title = TITLE[mode]; b.setAttribute('aria-label', TITLE[mode]);
    });
  };
  apply(read());

  addEventListener('DOMContentLoaded', () => {
    apply(read());
    document.querySelectorAll('[data-yf-theme]').forEach((b) => b.addEventListener('click', () => {
      const mode = NEXT[read()];
      try { localStorage.setItem(KEY, mode); } catch {}
      b.classList.add('is-spin'); setTimeout(() => b.classList.remove('is-spin'), 600);
      apply(mode);
    }));

    document.querySelectorAll('.yf-field :is(input, textarea):not([placeholder])').forEach((el) => { el.placeholder = ' '; });

    const glow = (c) => c ? root.style.setProperty('--yf-glow', `color-mix(in srgb, ${c} 38%, transparent)`) : root.style.removeProperty('--yf-glow');
    document.querySelectorAll('.yf-app').forEach((card) => {
      card.addEventListener('pointermove', (e) => {
        const r = card.getBoundingClientRect();
        card.style.setProperty('--mx', `${e.clientX - r.left}px`); card.style.setProperty('--my', `${e.clientY - r.top}px`);
      });
      card.addEventListener('pointerenter', () => { if (!card.classList.contains('is-down')) glow(getComputedStyle(card).getPropertyValue('--app').trim()); });
      card.addEventListener('pointerleave', () => glow(null));
    });
  });
})();
