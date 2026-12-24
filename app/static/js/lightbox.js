// Image lightbox of tickets and documentation pages (LUNORA-74, LUNORA-184): modal
// <dialog> with keyboard/swipe navigation.
// Zoom (LUNORA-81): the image keeps its fitted layout size and is scaled and moved with a
// transform. Scale 1 is "fitted"; the level shown is relative to the image's own pixels. Buttons,
// +/−/0/1 keys, Ctrl+wheel (also a trackpad pinch), a two-finger pinch and a double-click zoom
// around a point; dragging and the plain wheel (with Shift sideways) pan (LUNORA-193). Every image
// change resets it.
(() => {
  let items = [];
  let current = 0;
  let opener = null;
  let touchStartX = null;
  let gestureUsed = false;

  const MAX_SCALE = 8;
  const STEP = 1.25;
  const view = { scale: 1, x: 0, y: 0 };
  const pointers = new Map();
  let pan = null;
  let pinch = null;

  const dialog = () => document.getElementById("lightbox");
  const image = () => dialog()?.querySelector("[data-lightbox-image]");
  const stage = () => dialog()?.querySelector("[data-lightbox-stage]");

  // How much the fitted image is enlarged at 100 % (its own pixels); at least 1.
  const actualScale = () => {
    const img = image();
    if (!img?.naturalWidth || !img.offsetWidth) return 1;
    return Math.max(1, img.naturalWidth / img.offsetWidth);
  };
  const maxScale = () => Math.max(MAX_SCALE, actualScale() * 2);

  // Keeps the image covering the stage once it is bigger than it, and centered while it isn't.
  const clamp = () => {
    const img = image();
    const box = stage();
    if (!img || !box) return;
    const limitX = Math.max(0, (img.offsetWidth * view.scale - box.clientWidth) / 2);
    const limitY = Math.max(0, (img.offsetHeight * view.scale - box.clientHeight) / 2);
    view.x = Math.min(limitX, Math.max(-limitX, view.x));
    view.y = Math.min(limitY, Math.max(-limitY, view.y));
  };

  const apply = ({ animate = false } = {}) => {
    const img = image();
    const dlg = dialog();
    if (!img || !dlg) return;
    clamp();
    img.classList.toggle("is-animated", animate);
    img.style.transform =
      view.scale === 1 && !view.x && !view.y ? "" : `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
    img.classList.toggle("is-zoomed", view.scale > 1);
    const level = dlg.querySelector("[data-lightbox-zoom-level]");
    if (level && img.offsetWidth && img.naturalWidth) {
      level.textContent = `${Math.round(((view.scale * img.offsetWidth) / img.naturalWidth) * 100)} %`;
    }
    const zoomOut = dlg.querySelector('[data-lightbox-zoom="out"]');
    const zoomIn = dlg.querySelector('[data-lightbox-zoom="in"]');
    if (zoomOut) zoomOut.disabled = view.scale <= 1;
    if (zoomIn) zoomIn.disabled = view.scale >= maxScale();
  };

  // Zooms to `scale`, keeping the screen point (clientX, clientY) over the same image pixel;
  // without a point, around the stage's center.
  const zoomTo = (scale, point, options) => {
    const img = image();
    const box = stage();
    if (!img || !box) return;
    const next = Math.min(maxScale(), Math.max(1, scale));
    const rect = box.getBoundingClientRect();
    // The image's untransformed center: the stage centers it.
    const cx = rect.left + box.clientLeft + box.clientWidth / 2;
    const cy = rect.top + box.clientTop + box.clientHeight / 2;
    const px = point ? point.x : cx;
    const py = point ? point.y : cy;
    const ratio = next / view.scale;
    view.x = px - cx - (px - cx - view.x) * ratio;
    view.y = py - cy - (py - cy - view.y) * ratio;
    view.scale = next;
    if (next === 1) {
      view.x = 0;
      view.y = 0;
    }
    apply(options);
  };

  const resetZoom = () => {
    view.scale = 1;
    view.x = 0;
    view.y = 0;
    pointers.clear();
    pan = null;
    pinch = null;
    image()?.classList.remove("is-panning");
    apply();
  };

  const render = () => {
    const dlg = dialog();
    if (!dlg || !items.length) return;
    const item = items[current];
    const img = dlg.querySelector("[data-lightbox-image]");
    const title = dlg.querySelector("[data-lightbox-title]");
    const meta = dlg.querySelector("[data-lightbox-meta-label]");
    const counter = dlg.querySelector("[data-lightbox-counter]");
    const dl = dlg.querySelector("[data-lightbox-download-link]");
    const tab = dlg.querySelector("[data-lightbox-tab-link]");
    const prev = dlg.querySelector("[data-lightbox-prev]");
    const next = dlg.querySelector("[data-lightbox-next]");
    resetZoom();
    if (img) {
      img.src = item.src;
      img.alt = item.name;
    }
    if (title) title.textContent = item.name;
    if (meta) meta.textContent = item.meta;
    if (dl) dl.href = item.download;
    if (tab) tab.href = item.src;
    const multiple = items.length > 1;
    if (counter) {
      counter.hidden = !multiple;
      counter.textContent = multiple ? `${current + 1} / ${items.length}` : "";
    }
    if (prev) prev.hidden = !multiple;
    if (next) next.hidden = !multiple;
  };

  const step = (delta) => {
    if (items.length < 2) return;
    current = (current + delta + items.length) % items.length;
    render();
  };

  const close = () => {
    const dlg = dialog();
    if (dlg?.open) dlg.close();
  };

  const zoomAction = (action) => {
    if (action === "in") zoomTo(view.scale * STEP, null, { animate: true });
    else if (action === "out") zoomTo(view.scale / STEP, null, { animate: true });
    else if (action === "fit") zoomTo(1, null, { animate: true });
    else if (action === "actual") zoomTo(actualScale(), null, { animate: true });
  };

  document.addEventListener("click", (event) => {
    const trigger = event.target.closest?.("[data-lightbox-trigger]");
    if (trigger && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
      const dlg = dialog();
      if (!dlg || typeof dlg.showModal !== "function") return;
      event.preventDefault();
      const scope = trigger.closest("[data-ticket-drawer]") || document;
      const triggers = [...scope.querySelectorAll("[data-lightbox-trigger]")];
      items = triggers.map((el) => ({
        src: el.dataset.lightboxSrc || el.href,
        download: el.dataset.lightboxDownload || el.href,
        name: el.dataset.lightboxName || "",
        meta: el.dataset.lightboxMeta || "",
      }));
      current = Math.max(0, triggers.indexOf(trigger));
      opener = trigger;
      render();
      dlg.showModal();
      return;
    }
    const zoomButton = event.target.closest?.("[data-lightbox-zoom]");
    if (zoomButton) {
      zoomAction(zoomButton.dataset.lightboxZoom);
      return;
    }
    if (event.target.closest?.("[data-lightbox-close]")) {
      close();
      return;
    }
    if (event.target.closest?.("[data-lightbox-prev]")) {
      step(-1);
      return;
    }
    if (event.target.closest?.("[data-lightbox-next]")) {
      step(1);
      return;
    }
    const dlg = dialog();
    // A drag that ended over the stage is no click on the backdrop.
    if (gestureUsed) {
      gestureUsed = false;
      return;
    }
    if (dlg?.open && (event.target === dlg || event.target.matches?.("[data-lightbox-stage]"))) {
      close();
    }
  });

  document.addEventListener("dblclick", (event) => {
    if (!event.target.matches?.("[data-lightbox-image]")) return;
    event.preventDefault();
    const point = { x: event.clientX, y: event.clientY };
    if (view.scale > 1) zoomTo(1, point, { animate: true });
    else zoomTo(Math.max(2.5, actualScale()), point, { animate: true });
  });

  document.addEventListener(
    "wheel",
    (event) => {
      const box = stage();
      if (!dialog()?.open || !box?.contains(event.target)) return;
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : 1;
      let dx = event.deltaX * unit;
      let dy = event.deltaY * unit;
      if (event.ctrlKey) {
        // A trackpad pinch sends the same in much smaller steps than a wheel, hence the limit.
        const factor = Math.exp(-Math.min(25, Math.max(-25, dy)) * 0.01);
        zoomTo(view.scale * factor, { x: event.clientX, y: event.clientY });
        return;
      }
      // Chrome swaps the axes for Shift itself, Firefox does not.
      if (event.shiftKey && !dx) [dx, dy] = [dy, 0];
      view.x -= dx;
      view.y -= dy;
      apply();
    },
    { passive: false },
  );

  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const middle = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

  document.addEventListener("pointerdown", (event) => {
    const box = stage();
    if (!dialog()?.open || !box?.contains(event.target) || event.target.closest("button")) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinch = { distance: distance(a, b), scale: view.scale, center: middle(a, b) };
      pan = null;
      gestureUsed = true;
    } else if (pointers.size === 1 && view.scale > 1 && event.target.matches("[data-lightbox-image]")) {
      pan = { x: event.clientX, y: event.clientY, startX: view.x, startY: view.y, moved: false };
      event.target.setPointerCapture?.(event.pointerId);
      image()?.classList.add("is-panning");
    }
  });

  document.addEventListener("pointermove", (event) => {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pinch && pointers.size >= 2) {
      const [a, b] = [...pointers.values()];
      const center = middle(a, b);
      // Follow the fingers' midpoint, then scale around it.
      view.x += center.x - pinch.center.x;
      view.y += center.y - pinch.center.y;
      pinch.center = center;
      zoomTo(pinch.scale * (distance(a, b) / pinch.distance), center);
    } else if (pan) {
      const dx = event.clientX - pan.x;
      const dy = event.clientY - pan.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) {
        pan.moved = true;
        gestureUsed = true;
      }
      view.x = pan.startX + dx;
      view.y = pan.startY + dy;
      apply();
    }
  });

  const endPointer = (event) => {
    if (!pointers.delete(event.pointerId)) return;
    if (pointers.size < 2) pinch = null;
    if (!pointers.size) {
      pan = null;
      image()?.classList.remove("is-panning");
      // Only a real drag or pinch swallows the following click.
      setTimeout(() => {
        gestureUsed = false;
      }, 0);
    }
  };
  document.addEventListener("pointerup", endPointer);
  document.addEventListener("pointercancel", endPointer);

  document.addEventListener("keydown", (event) => {
    const dlg = dialog();
    if (!dlg?.open || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      step(-1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      step(1);
    } else if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoomAction("in");
    } else if (event.key === "-") {
      event.preventDefault();
      zoomAction("out");
    } else if (event.key === "0") {
      event.preventDefault();
      zoomAction("fit");
    } else if (event.key === "1") {
      event.preventDefault();
      zoomAction("actual");
    }
  });

  // Swipe to the next or previous image, only while the image is fitted and with one finger.
  document.addEventListener("touchstart", (event) => {
    const dlg = dialog();
    if (!dlg?.open) return;
    touchStartX = event.touches.length === 1 && view.scale === 1 ? event.touches[0].clientX : null;
  });

  document.addEventListener("touchend", (event) => {
    const dlg = dialog();
    if (!dlg?.open || touchStartX === null || !event.changedTouches.length) return;
    const dx = event.changedTouches[0].clientX - touchStartX;
    touchStartX = null;
    if (view.scale === 1 && Math.abs(dx) > 48) step(dx < 0 ? 1 : -1);
  });

  // The level label needs the loaded image's size; a resize changes the fitted size.
  document.addEventListener(
    "load",
    (event) => {
      if (event.target?.matches?.("[data-lightbox-image]")) apply();
    },
    true,
  );
  window.addEventListener("resize", () => {
    if (dialog()?.open) apply();
  });

  document.addEventListener(
    "close",
    (event) => {
      if (event.target?.id !== "lightbox") return;
      resetZoom();
      if (opener?.isConnected) opener.focus();
    },
    true,
  );
})();
