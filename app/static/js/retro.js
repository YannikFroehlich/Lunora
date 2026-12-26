// Retro board: live polling, drag-to-group, the presented-card popup, the timer and the
// owner's settings dialog. Forms post normally (soft submit); this only adds the extras.
(function () {
  const POLL_INTERVAL_MS = 3000;
  const CANVAS_SYNC_MS = 1200;
  const CURSOR_SEND_MS = 250;
  const region = () => document.querySelector("[data-retro-board]");
  let dragged = null;
  let polling = false;

  function submitForm(form, values) {
    for (const [name, value] of Object.entries(values)) {
      form.querySelector(`[name="${name}"]`).value = value;
    }
    form.requestSubmit();
  }

  // ---- presented card: a modal for everyone; the owner closes it by clicking beside the card.
  function syncPresent() {
    const dialog = document.querySelector("[data-retro-present]");
    if (dialog && !dialog.open) dialog.showModal();
  }

  document.addEventListener("cancel", (event) => {
    const dialog = event.target.closest?.("[data-retro-present]");
    if (!dialog) return;
    event.preventDefault();
    dialog.querySelector("[data-retro-present-close]")?.requestSubmit();
  });

  document.addEventListener("click", (event) => {
    const present = event.target.closest("[data-retro-present]");
    if (present && event.target === present) {
      present.querySelector("[data-retro-present-close]")?.requestSubmit();
      return;
    }
    if (event.target.closest("[data-retro-settings-open]")) {
      document.getElementById("retro-settings-dialog")?.showModal();
    } else if (event.target.closest("[data-retro-settings-close]")) {
      event.target.closest("dialog")?.close();
    } else if (event.target.closest("[data-retro-copy]")) {
      copyInvite(event.target.closest("[data-retro-copy]"));
    }
  });

  document.getElementById("retro-settings-dialog")?.addEventListener("click", (event) => {
    if (event.target === event.currentTarget) event.currentTarget.close();
  });

  async function copyInvite(button) {
    const input = document.querySelector("[data-retro-invite-url]");
    const label = button.querySelector("[data-retro-copy-label]");
    try {
      await navigator.clipboard.writeText(input.value);
    } catch {
      input.select();
      return;
    }
    label.textContent = "Kopiert";
    setTimeout(() => (label.textContent = "Kopieren"), 2000);
  }

  // ---- new cards: Ctrl/Cmd+Enter submits.
  document.addEventListener("keydown", (event) => {
    const field = event.target.closest?.("[data-retro-add] textarea, .retro-edit-form textarea");
    if (field && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      field.form.requestSubmit();
    }
  });

  // ---- grouping: drop a card onto another card.
  document.addEventListener("dragstart", (event) => {
    const card = event.target.closest?.("[data-retro-card][draggable]");
    if (!card) return;
    dragged = card;
    card.classList.add("is-dragging");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", card.dataset.retroCard);
  });

  document.addEventListener("dragend", () => {
    dragged?.classList.remove("is-dragging");
    document.querySelectorAll(".retro-card.is-drop-target").forEach((card) => card.classList.remove("is-drop-target"));
    dragged = null;
  });

  document.addEventListener("dragover", (event) => {
    const target = event.target.closest?.("[data-retro-card]");
    if (!dragged || !target || target === dragged) return;
    event.preventDefault();
    document
      .querySelectorAll(".retro-card.is-drop-target")
      .forEach((card) => card !== target && card.classList.remove("is-drop-target"));
    target.classList.add("is-drop-target");
  });

  document.addEventListener("drop", (event) => {
    const target = event.target.closest?.("[data-retro-card]");
    if (!dragged || !target || target === dragged) return;
    event.preventDefault();
    const form = dragged.querySelector(".retro-group-form");
    if (form) submitForm(form, { target_id: target.dataset.retroCard });
  });

  // ---- timer
  // The end the tone is still due for: set while a timer is seen running, so a page opened after
  // it ran out stays quiet, and "+1" (a new end) arms it again.
  let armedFor = null;
  let audio = null;

  // Browsers only let a page play sound after the viewer interacted with it, so the audio context
  // is created on the first click or key press; without one the timer just stays silent.
  function unlockAudio() {
    if (audio || !window.AudioContext) return;
    audio = new AudioContext();
  }
  document.addEventListener("pointerdown", unlockAudio, { once: true });
  document.addEventListener("keydown", unlockAudio, { once: true });

  // Three short rising beeps.
  function playTone() {
    if (!audio) return;
    audio.resume();
    [660, 880, 1100].forEach((frequency, index) => {
      const start = audio.currentTime + index * 0.22;
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      oscillator.frequency.value = frequency;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.2, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.18);
      oscillator.connect(gain).connect(audio.destination);
      oscillator.start(start);
      oscillator.stop(start + 0.2);
    });
  }

  function tickTimer() {
    const timer = document.querySelector("[data-retro-timer]");
    if (!timer) {
      armedFor = null;
      return;
    }
    const endsAt = timer.dataset.endsAt;
    const left = Math.max(0, Math.round((new Date(endsAt) - Date.now()) / 1000));
    const minutes = Math.floor(left / 60);
    const seconds = String(left % 60).padStart(2, "0");
    timer.querySelector("[data-retro-timer-text]").textContent = `${minutes}:${seconds}`;
    timer.classList.toggle("is-over", left === 0);
    if (left > 0) {
      armedFor = endsAt;
    } else if (armedFor === endsAt) {
      armedFor = null;
      playTone();
    }
  }

  // ---- live updates: reload the board when its version changed, unless someone is mid-way.
  function isBusy(board) {
    const active = document.activeElement;
    return (
      dragged ||
      canvasState.draggingSticky ||
      document.visibilityState !== "visible" ||
      document.getElementById("retro-settings-dialog")?.open ||
      document.getElementById("retro-canvas-add-dialog")?.open ||
      document.getElementById("retro-canvas-design-dialog")?.open ||
      board.querySelector("details[open]") ||
      (active &&
        board.contains(active) &&
        active.matches("textarea, input[type=text], select") &&
        (active.value || active.tagName === "SELECT"))
    );
  }

  async function poll() {
    const board = region();
    if (polling || !board?.dataset.pollUrl || isBusy(board)) return;
    polling = true;
    try {
      const answer = await fetch(board.dataset.pollUrl, { credentials: "same-origin", cache: "no-store" });
      if (!answer.ok || (await answer.json()).version === board.dataset.version) return;
      const page = await fetch(window.location.href, { credentials: "same-origin", cache: "no-store" });
      if (page.ok && !page.redirected && !isBusy(board)) {
        window.lunoraSwapSoftRegions(new DOMParser().parseFromString(await page.text(), "text/html"));
      }
    } catch {
      // Offline or a hiccup; the next round tries again.
    } finally {
      polling = false;
    }
  }

  // ---- create form: switch between column and canvas template pickers (LUNORA-106).
  function syncCreateMode() {
    const form = document.querySelector("[data-retro-create-form]");
    if (!form) return;
    const mode = form.querySelector('input[name="mode"]:checked')?.value || "columns";
    form.querySelectorAll("[data-retro-mode-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.retroModePanel !== mode;
    });
  }

  document.addEventListener("change", (event) => {
    if (event.target.matches?.('[data-retro-create-form] input[name="mode"]')) {
      syncCreateMode();
    }
  });

  // ---- free-canvas zoom/pan, sticky-note drag, double-click add and keyboard move (LUNORA-107).
  const TONE_CLASSES = ["tone-green", "tone-red", "tone-sand", "tone-blue", "tone-violet"];
  const PENDING_GRACE_MS = 2200;
  const canvasState = {
    scale: 1,
    tx: 0,
    ty: 0,
    initialized: false,
    draggingSticky: null,
    keyMoveTimer: null,
    pendingCards: new Map(),
  };

  function markCardPending(cardId) {
    canvasState.pendingCards.set(String(cardId), Date.now() + PENDING_GRACE_MS);
  }

  function isCardPending(cardId) {
    const until = canvasState.pendingCards.get(String(cardId));
    if (!until) return false;
    if (Date.now() > until) {
      canvasState.pendingCards.delete(String(cardId));
      return false;
    }
    return true;
  }

  function syncStickyZoneSelect(stickyEl, columnId) {
    if (!stickyEl || !columnId) return;
    const select = stickyEl.querySelector('.retro-sticky-zone-form select[name="column_id"]');
    if (!select) return;
    const nextVal = String(columnId);
    if (select.value !== nextVal) {
      select.value = nextVal;
    }
    const selected = select.selectedOptions[0];
    const triggerText = select.nextElementSibling?.querySelector?.(".yf-select-text");
    if (triggerText && selected) {
      triggerText.textContent = selected.textContent.trim();
    }
  }

  function syncStickyTone(stickyEl, tone) {
    if (!stickyEl || !tone) return;
    TONE_CLASSES.forEach((cls) => stickyEl.classList.remove(cls));
    stickyEl.classList.add(`tone-${tone}`);
    stickyEl.querySelectorAll(".retro-tone-dot").forEach((dot) => {
      const formTone = dot.form?.querySelector('input[name="tone"]')?.value;
      dot.classList.toggle("is-active", formTone === tone);
    });
  }

  function zoneIdForPosition(posX, posY) {
    const cx = posX + 110;
    const cy = posY + 70;
    for (const zone of document.querySelectorAll("[data-canvas-zone]")) {
      const zx = parseFloat(zone.style.left) || 0;
      const zy = parseFloat(zone.style.top) || 0;
      const zw = parseFloat(zone.style.width) || 0;
      const zh = parseFloat(zone.style.height) || 0;
      if (cx >= zx && cx <= zx + zw && cy >= zy && cy <= zy + zh) {
        return zone.dataset.canvasZone;
      }
    }
    return null;
  }

  function getCanvasEls() {
    const wrap = document.querySelector("[data-retro-canvas-wrap]");
    if (!wrap) return null;
    const viewport = wrap.querySelector("[data-retro-canvas-viewport]");
    const stage = wrap.querySelector("[data-retro-canvas-stage]");
    if (!viewport || !stage) return null;
    return {
      wrap,
      viewport,
      stage,
      width: Number(wrap.dataset.canvasWidth) || 1600,
      height: Number(wrap.dataset.canvasHeight) || 1000,
    };
  }

  function applyCanvasTransform() {
    const els = getCanvasEls();
    if (!els) return;
    els.stage.style.transform = `translate(${canvasState.tx}px, ${canvasState.ty}px) scale(${canvasState.scale})`;
    const label = els.wrap.querySelector("[data-canvas-zoom-label]");
    if (label) label.textContent = `${Math.round(canvasState.scale * 100)} %`;
  }

  function fitCanvas() {
    const els = getCanvasEls();
    if (!els) return;
    const rect = els.viewport.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const pad = 16;
    const scale = Math.min(
      1.2,
      Math.max(0.25, Math.min((rect.width - pad * 2) / els.width, (rect.height - pad * 2) / els.height)),
    );
    canvasState.scale = scale;
    canvasState.tx = Math.round((rect.width - els.width * scale) / 2);
    canvasState.ty = Math.round((rect.height - els.height * scale) / 2);
    canvasState.initialized = true;
    applyCanvasTransform();
  }

  function zoomCanvasAt(factor, clientX, clientY) {
    const els = getCanvasEls();
    if (!els) return;
    const rect = els.viewport.getBoundingClientRect();
    const px = clientX !== undefined ? clientX - rect.left : rect.width / 2;
    const py = clientY !== undefined ? clientY - rect.top : rect.height / 2;
    const nextScale = Math.min(2.2, Math.max(0.25, canvasState.scale * factor));
    const ratio = nextScale / canvasState.scale;
    canvasState.tx = px - (px - canvasState.tx) * ratio;
    canvasState.ty = py - (py - canvasState.ty) * ratio;
    canvasState.scale = nextScale;
    applyCanvasTransform();
  }

  function clientToCanvas(clientX, clientY) {
    const els = getCanvasEls();
    if (!els) return { x: 60, y: 80 };
    const rect = els.viewport.getBoundingClientRect();
    const x = (clientX - rect.left - canvasState.tx) / canvasState.scale;
    const y = (clientY - rect.top - canvasState.ty) / canvasState.scale;
    return {
      x: Math.max(0, Math.min(Math.round(x), els.width - 220)),
      y: Math.max(0, Math.min(Math.round(y), els.height - 140)),
    };
  }

  function csrfToken() {
    return document.querySelector('meta[name="csrf-token"]')?.content || "";
  }

  async function postCardMove(cardId, posX, posY, columnId = null) {
    markCardPending(cardId);
    const params = {
      form_name: "retro_card_move",
      card_id: String(cardId),
    };
    if (posX !== null && posY !== null) {
      params.pos_x = String(Math.round(posX));
      params.pos_y = String(Math.round(posY));
    }
    if (columnId) {
      params.column_id = String(columnId);
    }
    try {
      const response = await fetch(window.location.href, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "X-CSRFToken": csrfToken(),
          Accept: "application/json",
        },
        body: new URLSearchParams(params),
      });
      if (response.ok) {
        const data = await response.json();
        const board = region();
        if (board && data.version) board.dataset.version = data.version;
        const el = document.querySelector(`[data-retro-sticky="${cardId}"]`);
        if (el) {
          if (data.pos_x !== undefined && data.pos_y !== undefined) {
            el.style.left = `${data.pos_x}px`;
            el.style.top = `${data.pos_y}px`;
            el.dataset.posX = String(data.pos_x);
            el.dataset.posY = String(data.pos_y);
          }
          if (data.column_id) syncStickyZoneSelect(el, data.column_id);
        }
        markCardPending(cardId);
      }
    } catch {
      // Next poll reconciles.
    }
  }

  async function postCardTone(cardId, tone) {
    markCardPending(cardId);
    try {
      const response = await fetch(window.location.href, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "X-CSRFToken": csrfToken(),
          Accept: "application/json",
        },
        body: new URLSearchParams({
          form_name: "retro_card_tone",
          card_id: String(cardId),
          tone: String(tone),
        }),
      });
      if (response.ok) {
        const data = await response.json();
        const board = region();
        if (board && data.version) board.dataset.version = data.version;
        markCardPending(cardId);
      }
    } catch {
      // Next poll reconciles.
    }
  }

  function openCanvasAddDialog(posX, posY) {
    const dlg = document.getElementById("retro-canvas-add-dialog");
    if (!dlg) return;
    const xInput = dlg.querySelector("[data-canvas-add-x]");
    const yInput = dlg.querySelector("[data-canvas-add-y]");
    const zoneSelect = dlg.querySelector("[data-canvas-add-zone]");
    if (xInput) xInput.value = posX !== undefined ? String(posX) : "";
    if (yInput) yInput.value = posY !== undefined ? String(posY) : "";
    if (zoneSelect && posX !== undefined) zoneSelect.value = "";
    dlg.showModal();
    dlg.querySelector("[data-canvas-add-text]")?.focus();
  }

  document.addEventListener("click", (event) => {
    const zoomBtn = event.target.closest?.("[data-canvas-zoom]");
    if (zoomBtn) {
      const action = zoomBtn.dataset.canvasZoom;
      if (action === "in") zoomCanvasAt(1.2);
      else if (action === "out") zoomCanvasAt(1 / 1.2);
      else if (action === "fit") fitCanvas();
      return;
    }
    if (event.target.closest?.("[data-canvas-add-open]")) {
      openCanvasAddDialog();
      return;
    }
    if (event.target.closest?.("[data-canvas-add-close]")) {
      event.target.closest("dialog")?.close();
      return;
    }
    if (event.target.closest?.("[data-canvas-design-open]")) {
      document.getElementById("retro-canvas-design-dialog")?.showModal();
      return;
    }
    if (event.target.closest?.("[data-canvas-design-close]")) {
      event.target.closest("dialog")?.close();
      return;
    }
    // Optimistic sticky note color change (0ms UI update, JSON POST, no full board swap).
    const toneDot = event.target.closest?.(".retro-sticky .retro-tone-dot");
    if (toneDot && toneDot.form) {
      event.preventDefault();
      event.stopPropagation();
      const sticky = toneDot.closest("[data-retro-sticky]");
      const tone = toneDot.form.querySelector('input[name="tone"]')?.value;
      if (sticky && tone) {
        syncStickyTone(sticky, tone);
        postCardTone(sticky.dataset.retroSticky, tone);
      }
    }
  });

  // Intercept zone dropdown changes on canvas stickies to move smoothly via JSON instead of full swap.
  document.addEventListener(
    "change",
    (event) => {
      const select = event.target.closest?.('.retro-sticky-zone-form select[name="column_id"]');
      if (!select) return;
      event.stopImmediatePropagation();
      const sticky = select.closest("[data-retro-sticky]");
      if (!sticky) return;
      syncStickyZoneSelect(sticky, select.value);
      postCardMove(sticky.dataset.retroSticky, null, null, select.value);
    },
    true,
  );

  document.addEventListener("dblclick", (event) => {
    const viewport = event.target.closest?.("[data-retro-canvas-viewport]");
    if (!viewport || event.target.closest?.("[data-retro-sticky]")) return;
    if (!document.getElementById("retro-canvas-add-dialog")) return;
    if (!document.querySelector("[data-canvas-add-open]")) return;
    const pos = clientToCanvas(event.clientX, event.clientY);
    openCanvasAddDialog(pos.x, pos.y);
  });

  document.addEventListener(
    "wheel",
    (event) => {
      const viewport = event.target.closest?.("[data-retro-canvas-viewport]");
      if (!viewport) return;
      event.preventDefault();
      zoomCanvasAt(event.deltaY < 0 ? 1.12 : 1 / 1.12, event.clientX, event.clientY);
    },
    { passive: false },
  );

  // Pointer drag for sticky notes and canvas panning (mouse + touch + 2-finger pinch).
  const activePointers = new Map();
  let panStart = null;
  let pinchStart = null;
  let stickyDrag = null;

  document.addEventListener("pointerdown", (event) => {
    const viewport = event.target.closest?.("[data-retro-canvas-viewport]");
    if (!viewport) return;
    if (event.target.closest?.("button, input, textarea, select, a, summary, label")) return;

    activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (activePointers.size === 2) {
      stickyDrag = null;
      panStart = null;
      const [a, b] = [...activePointers.values()];
      pinchStart = {
        dist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
        cx: (a.x + b.x) / 2,
        cy: (a.y + b.y) / 2,
        scale: canvasState.scale,
        tx: canvasState.tx,
        ty: canvasState.ty,
      };
      return;
    }

    const sticky = event.target.closest?.('[data-retro-sticky][data-can-move="1"]');
    if (sticky && event.button === 0) {
      sticky.setPointerCapture?.(event.pointerId);
      sticky.classList.add("is-dragging");
      canvasState.draggingSticky = sticky.dataset.retroSticky;
      stickyDrag = {
        el: sticky,
        id: sticky.dataset.retroSticky,
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        origX: Number(sticky.dataset.posX) || 0,
        origY: Number(sticky.dataset.posY) || 0,
        curX: Number(sticky.dataset.posX) || 0,
        curY: Number(sticky.dataset.posY) || 0,
        moved: false,
      };
      return;
    }

    if (event.button === 0) {
      viewport.classList.add("is-panning");
      panStart = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        origTx: canvasState.tx,
        origTy: canvasState.ty,
      };
    }
  });

  document.addEventListener("pointermove", (event) => {
    if (activePointers.has(event.pointerId)) {
      activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    }
    if (pinchStart && activePointers.size === 2) {
      const els = getCanvasEls();
      if (!els) return;
      const [a, b] = [...activePointers.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const cx = (a.x + b.x) / 2;
      const cy = (a.y + b.y) / 2;
      const rect = els.viewport.getBoundingClientRect();
      const nextScale = Math.min(2.2, Math.max(0.25, pinchStart.scale * (dist / pinchStart.dist)));
      const ratio = nextScale / pinchStart.scale;
      const px = pinchStart.cx - rect.left;
      const py = pinchStart.cy - rect.top;
      canvasState.scale = nextScale;
      canvasState.tx = px - (px - pinchStart.tx) * ratio + (cx - pinchStart.cx);
      canvasState.ty = py - (py - pinchStart.ty) * ratio + (cy - pinchStart.cy);
      applyCanvasTransform();
      return;
    }

    if (stickyDrag && event.pointerId === stickyDrag.pointerId) {
      const els = getCanvasEls();
      if (!els) return;
      const dx = (event.clientX - stickyDrag.startX) / canvasState.scale;
      const dy = (event.clientY - stickyDrag.startY) / canvasState.scale;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) stickyDrag.moved = true;
      stickyDrag.curX = Math.max(0, Math.min(Math.round(stickyDrag.origX + dx), els.width - 220));
      stickyDrag.curY = Math.max(0, Math.min(Math.round(stickyDrag.origY + dy), els.height - 140));
      const tx = stickyDrag.curX - stickyDrag.origX;
      const ty = stickyDrag.curY - stickyDrag.origY;
      stickyDrag.el.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
      if (stickyDrag.el.querySelector(".retro-group-form")) {
        const dragRect = stickyDrag.el.getBoundingClientRect();
        const cx = dragRect.left + dragRect.width / 2;
        const cy = dragRect.top + dragRect.height / 2;
        document.querySelectorAll("[data-retro-sticky]").forEach((other) => {
          if (other === stickyDrag.el) return;
          const r = other.getBoundingClientRect();
          other.classList.toggle("is-drop-target", cx >= r.left && cx <= r.right && cy >= r.top && cy <= r.bottom);
        });
      }
      return;
    }

    if (panStart && event.pointerId === panStart.pointerId) {
      canvasState.tx = panStart.origTx + (event.clientX - panStart.startX);
      canvasState.ty = panStart.origTy + (event.clientY - panStart.startY);
      applyCanvasTransform();
    }
  });

  function endPointer(event) {
    activePointers.delete(event.pointerId);
    if (activePointers.size < 2) pinchStart = null;
    if (panStart && event.pointerId === panStart.pointerId) {
      document.querySelector("[data-retro-canvas-viewport]")?.classList.remove("is-panning");
      panStart = null;
    }
    if (stickyDrag && event.pointerId === stickyDrag.pointerId) {
      const drag = stickyDrag;
      stickyDrag = null;
      drag.el.classList.remove("is-dragging");
      drag.el.style.transform = "";
      document
        .querySelectorAll("[data-retro-sticky].is-drop-target")
        .forEach((other) => other.classList.remove("is-drop-target"));
      canvasState.draggingSticky = null;
      if (!drag.moved) return;

      drag.el.style.left = `${drag.curX}px`;
      drag.el.style.top = `${drag.curY}px`;
      drag.el.dataset.posX = String(drag.curX);
      drag.el.dataset.posY = String(drag.curY);

      // Optimistically update the zone select box immediately on drop.
      const zoneId = zoneIdForPosition(drag.curX, drag.curY);
      if (zoneId) syncStickyZoneSelect(drag.el, zoneId);

      // In group phase, dropping onto another sticky note groups them.
      const groupForm = drag.el.querySelector(".retro-group-form");
      if (groupForm) {
        const dragRect = drag.el.getBoundingClientRect();
        const cx = dragRect.left + dragRect.width / 2;
        const cy = dragRect.top + dragRect.height / 2;
        const target = [...document.querySelectorAll("[data-retro-sticky]")].find((other) => {
          if (other === drag.el) return false;
          const r = other.getBoundingClientRect();
          return cx >= r.left && cx <= r.right && cy >= r.top && cy <= r.bottom;
        });
        if (target) {
          submitForm(groupForm, { target_id: target.dataset.retroSticky });
          return;
        }
      }
      postCardMove(drag.id, drag.curX, drag.curY);
    }
  }

  document.addEventListener("pointerup", endPointer);
  document.addEventListener("pointercancel", endPointer);

  // Keyboard route: arrow keys move focused sticky note.
  document.addEventListener("keydown", (event) => {
    const sticky = event.target.closest?.('[data-retro-sticky][data-can-move="1"]');
    if (!sticky || event.target !== sticky) return;
    const step = event.shiftKey ? 60 : 20;
    let dx = 0;
    let dy = 0;
    if (event.key === "ArrowLeft") dx = -step;
    else if (event.key === "ArrowRight") dx = step;
    else if (event.key === "ArrowUp") dy = -step;
    else if (event.key === "ArrowDown") dy = step;
    else return;
    event.preventDefault();
    const els = getCanvasEls();
    if (!els) return;
    const x = Math.max(0, Math.min((Number(sticky.dataset.posX) || 0) + dx, els.width - 220));
    const y = Math.max(0, Math.min((Number(sticky.dataset.posY) || 0) + dy, els.height - 140));
    sticky.style.left = `${x}px`;
    sticky.style.top = `${y}px`;
    sticky.dataset.posX = String(x);
    sticky.dataset.posY = String(y);
    const zoneId = zoneIdForPosition(x, y);
    if (zoneId) syncStickyZoneSelect(sticky, zoneId);
    markCardPending(sticky.dataset.retroSticky);
    clearTimeout(canvasState.keyMoveTimer);
    canvasState.keyMoveTimer = setTimeout(() => postCardMove(sticky.dataset.retroSticky, x, y), 220);
  });

  // ---- live canvas position sync & participant cursors (LUNORA-108).
  let lastCursorSentAt = 0;
  let canvasSyncing = false;

  function renderCursors(cursors) {
    const layer = document.querySelector("[data-retro-cursors]");
    if (!layer) return;
    layer.replaceChildren(
      ...cursors.map((cursor) => {
        const el = document.createElement("span");
        el.className = "retro-cursor";
        el.style.left = `${cursor.x}px`;
        el.style.top = `${cursor.y}px`;
        el.textContent = cursor.name || cursor.initials || "?";
        return el;
      }),
    );
  }

  async function syncCanvasLive() {
    const els = getCanvasEls();
    const board = region();
    if (!els || !board || canvasSyncing || document.visibilityState !== "visible") return;
    canvasSyncing = true;
    try {
      const response = await fetch(`${window.location.pathname}?canvas_state=1`, {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!response.ok) return;
      const data = await response.json();
      renderCursors(data.cursors || []);

      const existingIds = new Set();
      let structureChanged = false;
      (data.positions || []).forEach((item) => {
        const id = String(item.id);
        existingIds.add(id);
        const el = document.querySelector(`[data-retro-sticky="${id}"]`);
        if (!el) {
          structureChanged = true;
          return;
        }
        // Never overwrite a sticky note while the local user is dragging, editing or awaiting a move/tone save.
        if (canvasState.draggingSticky === id || isCardPending(id) || el.querySelector("details[open]")) return;
        if (Number(el.dataset.posX) !== item.x || Number(el.dataset.posY) !== item.y) {
          el.style.left = `${item.x}px`;
          el.style.top = `${item.y}px`;
          el.dataset.posX = String(item.x);
          el.dataset.posY = String(item.y);
        }
        if (item.column_id) syncStickyZoneSelect(el, item.column_id);
        if (item.tone) syncStickyTone(el, item.tone);
      });
      document.querySelectorAll("[data-retro-sticky]").forEach((el) => {
        if (!existingIds.has(el.dataset.retroSticky)) structureChanged = true;
      });
      if (structureChanged && !isBusy(board)) {
        const page = await fetch(window.location.href, { credentials: "same-origin", cache: "no-store" });
        if (page.ok && !page.redirected && !isBusy(board)) {
          window.lunoraSwapSoftRegions(new DOMParser().parseFromString(await page.text(), "text/html"));
        }
      }
    } catch {
      // Offline or transient error; next tick retries.
    } finally {
      canvasSyncing = false;
    }
  }

  document.addEventListener("pointermove", (event) => {
    if (stickyDrag || panStart) return;
    const viewport = event.target.closest?.("[data-retro-canvas-viewport]");
    if (!viewport || document.visibilityState !== "visible") return;
    const now = Date.now();
    if (now - lastCursorSentAt < CURSOR_SEND_MS) return;
    lastCursorSentAt = now;
    const pos = clientToCanvas(event.clientX, event.clientY);
    fetch(window.location.href, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrfToken(), Accept: "application/json" },
      body: new URLSearchParams({
        form_name: "retro_cursor",
        pos_x: String(pos.x),
        pos_y: String(pos.y),
      }),
    }).catch(() => {});
  });

  // Instant in-place toggle for retro card emoji reactions (LUNORA-150).
  const renderRetroReactions = (container, cardId, reactions, csrfToken) => {
    const list = container.querySelector("[data-retro-reaction-list]");
    if (!list) return;
    list.replaceChildren(
      ...reactions.map((rx) => {
        const form = document.createElement("form");
        form.method = "post";
        form.className = "retro-reaction-form";
        form.dataset.noSoft = "";

        const csrf = document.createElement("input");
        csrf.type = "hidden";
        csrf.name = "csrfmiddlewaretoken";
        csrf.value = csrfToken;

        const fn = document.createElement("input");
        fn.type = "hidden";
        fn.name = "form_name";
        fn.value = "retro_card_react";

        const cid = document.createElement("input");
        cid.type = "hidden";
        cid.name = "card_id";
        cid.value = String(cardId);

        const em = document.createElement("input");
        em.type = "hidden";
        em.name = "emoji";
        em.value = rx.emoji;

        const btn = document.createElement("button");
        btn.type = "submit";
        btn.className = `retro-reaction-chip${rx.reacted ? " is-active" : ""}`;
        if (rx.names) btn.title = rx.names;
        btn.setAttribute("aria-pressed", rx.reacted ? "true" : "false");

        const span = document.createElement("span");
        span.textContent = rx.emoji;
        const small = document.createElement("small");
        small.textContent = String(rx.count);
        btn.append(span, small);
        form.append(csrf, fn, cid, em, btn);
        return form;
      }),
    );
  };

  document.addEventListener(
    "submit",
    async (event) => {
      const form = event.target.closest(".retro-reaction-form");
      if (!form) return;
      const container = form.closest("[data-retro-reactions]");
      if (!container) return;
      event.preventDefault();
      event.stopPropagation();

      if (form.dataset.busy === "1") return;
      form.dataset.busy = "1";

      const picker = form.closest("details.retro-reaction-picker");
      if (picker) picker.open = false;

      const csrfToken = form.querySelector('input[name="csrfmiddlewaretoken"]')?.value || "";
      try {
        const response = await fetch(window.location.href, {
          method: "POST",
          headers: {
            "X-Requested-With": "fetch",
            Accept: "application/json",
            "X-CSRFToken": csrfToken,
          },
          credentials: "same-origin",
          body: new FormData(form),
        });
        if (!response.ok) return;
        const data = await response.json();
        if (data.ok && Array.isArray(data.reactions)) {
          renderRetroReactions(container, data.card_id, data.reactions, csrfToken);
        }
      } catch {
        // Next poll reconciles.
      } finally {
        delete form.dataset.busy;
      }
    },
    { capture: true },
  );

  // Export retro board as HiDPI PNG by rasterizing the server-rendered SVG (LUNORA-119).
  document.addEventListener("click", async (event) => {
    const btn = event.target.closest("[data-retro-export-png]");
    if (!btn) return;
    const svgUrl = btn.dataset.retroExportPng;
    const filename = btn.dataset.filename || "retro.png";
    const menu = btn.closest("details.retro-export-menu");
    if (menu) menu.open = false;
    btn.disabled = true;
    try {
      const response = await fetch(svgUrl, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) return;
      const svgText = await response.text();
      const svgBlob = new Blob([svgText], { type: "image/svg+xml;charset=utf-8" });
      const blobUrl = URL.createObjectURL(svgBlob);
      const img = new Image();
      await new Promise((resolve, reject) => {
        img.onload = resolve;
        img.onerror = reject;
        img.src = blobUrl;
      });
      const scale = 2;
      const canvas = document.createElement("canvas");
      canvas.width = (img.naturalWidth || 1600) * scale;
      canvas.height = (img.naturalHeight || 1000) * scale;
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.scale(scale, scale);
        ctx.drawImage(img, 0, 0);
        const pngUrl = canvas.toDataURL("image/png");
        const link = document.createElement("a");
        link.href = pngUrl;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
      }
      URL.revokeObjectURL(blobUrl);
    } catch {
      // Ignore export errors gracefully.
    } finally {
      btn.disabled = false;
    }
  });

  // On phones the phases are one scrolling row; the current one stays in view.
  function showCurrentPhase() {
    const row = document.querySelector(".retro-phases");
    const current = row?.querySelector(".is-current");
    if (!current || row.scrollWidth <= row.clientWidth) return;
    row.scrollLeft += current.getBoundingClientRect().left - row.getBoundingClientRect().left - 24;
  }

  showCurrentPhase();
  document.addEventListener("lunora:soft-update", () => {
    showCurrentPhase();
    syncPresent();
    tickTimer();
    syncCreateMode();
    if (getCanvasEls()) {
      if (canvasState.initialized) applyCanvasTransform();
      else fitCanvas();
    }
  });
  // ---- Server-Sent Events (SSE) with automatic polling fallback (LUNORA-125).
  let sseConnected = false;
  let sseSource = null;

  function connectRetroSse() {
    const board = region();
    const sseUrl = board?.dataset.sseUrl;
    if (!sseUrl || typeof window.EventSource !== "function") return;
    sseSource?.close();
    sseSource = new EventSource(sseUrl);
    sseSource.addEventListener("open", () => {
      sseConnected = true;
    });
    sseSource.addEventListener("error", () => {
      sseConnected = false;
    });
    sseSource.addEventListener("retro_update", () => {
      poll();
    });
    sseSource.addEventListener("retro_canvas", () => {
      syncCanvasLive();
    });
  }

  window.addEventListener("pagehide", () => {
    sseSource?.close();
    sseSource = null;
    sseConnected = false;
  });

  syncCreateMode();
  syncPresent();
  tickTimer();
  if (getCanvasEls()) fitCanvas();
  connectRetroSse();
  setInterval(tickTimer, 1000);
  setInterval(() => {
    if (!sseConnected) poll();
  }, POLL_INTERVAL_MS);
  setInterval(() => {
    if (!sseConnected) syncCanvasLive();
  }, CANVAS_SYNC_MS);
  setInterval(poll, 30000);
  document.addEventListener("visibilitychange", poll);
})();
