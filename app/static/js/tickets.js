// Ticket pages (/tickets/…): filters submit on change, board cards move between columns or back
// to the backlog, backlog drawer items drag directly onto board columns, and backlog rows drag
// between Backlog and Sprints. Every drag posts the same form as its keyboard route inside a
// soft region, so base.js re-renders the affected regions from the server's answer.
(() => {
  const filters = document.querySelector("[data-ticket-filters]");
  if (filters) {
    filters.addEventListener("change", (event) => {
      const box = event.target;
      if (box.matches("[data-single-choice]") && box.checked) {
        filters.querySelectorAll(`[name="${box.name}"]`).forEach((other) => {
          if (other !== box) other.checked = false;
        });
      }
      if (box.type !== "search") filters.requestSubmit();
    });
  }

  let draggedCard = null;
  let draggedBacklogCard = null;
  let draggedSprintRow = null;

  function columnAt(target) {
    return draggedCard || draggedBacklogCard ? target.closest?.("[data-ticket-column]") : null;
  }

  function backlogDrawerAt(target) {
    return draggedCard ? target.closest?.("[data-board-backlog-drop]") : null;
  }

  function sprintZoneAt(target) {
    return draggedSprintRow ? target.closest?.("[data-sprint-drop]") : null;
  }

  function clearTargets() {
    document
      .querySelectorAll(
        "[data-ticket-column].is-drop-target, [data-board-backlog-drop].is-drop-target, [data-sprint-drop].is-drop-target",
      )
      .forEach((node) => {
        node.classList.remove("is-drop-target");
      });
  }

  document.addEventListener("dragstart", (event) => {
    const card = event.target.closest?.("[data-ticket-card]");
    if (card) {
      draggedCard = card;
      card.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", card.dataset.ticketCard);
      return;
    }
    const backlogCard = event.target.closest?.("[data-backlog-card]");
    if (backlogCard) {
      draggedBacklogCard = backlogCard;
      backlogCard.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", backlogCard.dataset.backlogCard);
      return;
    }
    const row = event.target.closest?.("[data-sprint-ticket]");
    if (row) {
      draggedSprintRow = row;
      row.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", row.dataset.sprintTicket);
    }
  });

  document.addEventListener("dragend", () => {
    draggedCard?.classList.remove("is-dragging");
    draggedBacklogCard?.classList.remove("is-dragging");
    draggedSprintRow?.classList.remove("is-dragging");
    draggedCard = null;
    draggedBacklogCard = null;
    draggedSprintRow = null;
    clearTargets();
  });

  document.addEventListener("dragover", (event) => {
    const target = columnAt(event.target) || backlogDrawerAt(event.target) || sprintZoneAt(event.target);
    if (!target) return;
    event.preventDefault();
    if (!target.classList.contains("is-drop-target")) {
      clearTargets();
      target.classList.add("is-drop-target");
    }
  });

  document.addEventListener("drop", (event) => {
    if (draggedBacklogCard) {
      const column = columnAt(event.target);
      if (!column) return;
      event.preventDefault();
      const item = draggedBacklogCard;
      clearTargets();
      const board = document.querySelector("[data-ticket-board]");
      const form = board?.querySelector("[data-board-pull-form]");
      if (!board || !form) return;
      form.elements.task_id.value = item.dataset.backlogCard;
      form.elements.sprint_id.value = board.dataset.activeSprint || "";
      form.elements.stage.value = column.dataset.ticketColumn || "";
      item.remove();
      form.requestSubmit();
      return;
    }

    if (draggedCard) {
      const drawer = backlogDrawerAt(event.target);
      if (drawer) {
        event.preventDefault();
        const card = draggedCard;
        clearTargets();
        const board = document.querySelector("[data-ticket-board]");
        const form = board?.querySelector("[data-board-pull-form]");
        if (!form) return;
        form.elements.task_id.value = card.dataset.ticketCard;
        form.elements.sprint_id.value = "";
        form.elements.stage.value = "";
        card.remove();
        form.requestSubmit();
        return;
      }
      const column = columnAt(event.target);
      if (!column) return;
      event.preventDefault();
      const card = draggedCard;
      clearTargets();
      if (card.closest("[data-ticket-column]") === column) return;
      const template = card.querySelector("form[data-card-status-form]") || card.querySelector("form");
      if (!template) return;
      const form = template.cloneNode(true);
      form.hidden = true;
      const status = document.createElement("input");
      status.type = "hidden";
      status.name = "status";
      status.value = column.dataset.ticketColumn;
      form.querySelectorAll("button").forEach((button) => button.remove());
      form.append(status);
      // Show the move at once; the server's answer replaces the board a moment later.
      column.querySelector(".ticket-cards")?.append(card);
      document.querySelector("[data-ticket-board]").append(form);
      form.requestSubmit();
      return;
    }

    if (draggedSprintRow) {
      const zone = sprintZoneAt(event.target);
      if (!zone) return;
      event.preventDefault();
      const row = draggedSprintRow;
      clearTargets();
      const targetSprint = zone.dataset.sprintDrop || "";
      if (targetSprint === (row.dataset.currentSprint || "")) return;
      const form = document.querySelector("[data-sprint-move-form]");
      if (!form) return;
      form.elements.task_id.value = row.dataset.sprintTicket;
      form.elements.sprint_id.value = targetSprint;
      form.requestSubmit();
    }
  });
})();

// Sprint forms: hide and disable the end date when "Unendlicher Sprint" is ticked, apply quick
// duration presets, and let clicking the wrapped date-field icon open the native date picker.
(() => {
  const formatIsoDate = (date) => {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    return `${year}-${month}-${day}`;
  };

  const syncInfinite = (form, checked) => {
    const wrap = form?.querySelector("[data-sprint-end-wrap]");
    const input = wrap?.querySelector('input[name="end_date"]');
    if (wrap && input) {
      wrap.hidden = checked;
      input.disabled = checked;
      if (checked) input.value = "";
    }
    form?.querySelectorAll("[data-sprint-preset]").forEach((chip) => {
      if (chip.dataset.sprintPreset === "infinite") chip.classList.toggle("is-active", checked);
      else if (checked) chip.classList.remove("is-active");
    });
  };

  document.addEventListener("change", (event) => {
    const box = event.target.closest?.("[data-sprint-infinite-toggle]");
    if (box) {
      syncInfinite(box.closest("[data-sprint-form]"), box.checked);
      return;
    }
    if (event.target.matches?.('[data-sprint-form] input[type="date"]')) {
      event.target
        .closest("[data-sprint-form]")
        ?.querySelectorAll("[data-sprint-preset]")
        .forEach((chip) => chip.classList.remove("is-active"));
    }
  });

  document.addEventListener("click", (event) => {
    const preset = event.target.closest?.("[data-sprint-preset]");
    if (preset) {
      const form = preset.closest("[data-sprint-form]");
      const toggle = form?.querySelector("[data-sprint-infinite-toggle]");
      if (!form) return;
      if (preset.dataset.sprintPreset === "infinite") {
        if (toggle) toggle.checked = true;
        syncInfinite(form, true);
        return;
      }
      const days = Number(preset.dataset.sprintPreset);
      if (!Number.isFinite(days)) return;
      if (toggle) toggle.checked = false;
      syncInfinite(form, false);
      const startInput = form.querySelector('input[name="start_date"]');
      const endInput = form.querySelector('input[name="end_date"]');
      const base = startInput?.value ? new Date(`${startInput.value}T00:00:00`) : new Date();
      if (startInput && !startInput.value) startInput.value = formatIsoDate(base);
      const end = new Date(base.getTime());
      end.setDate(end.getDate() + days);
      if (endInput) endInput.value = formatIsoDate(end);
      form.querySelectorAll("[data-sprint-preset]").forEach((chip) => {
        chip.classList.toggle("is-active", chip === preset);
      });
      return;
    }

    const field = event.target.closest?.(".sprint-date-field");
    if (field && !event.target.matches('input[type="date"]')) {
      const input = field.querySelector('input[type="date"]');
      if (input && !input.disabled) {
        input.focus();
        input.showPicker?.();
      }
    }
  });
})();

// "Link kopieren" on the ticket page.
document.addEventListener("click", async (event) => {
  const button = event.target.closest?.("[data-copy-link]");
  if (!button) return;
  const label = button.querySelector("[data-copy-label]");
  try {
    await navigator.clipboard.writeText(button.dataset.copyLink);
    if (label) label.textContent = "Kopiert";
  } catch {
    if (label) label.textContent = "Kopieren nicht möglich";
  }
  window.setTimeout(() => {
    if (label) label.textContent = "Link kopieren";
  }, 2000);
});

// Create and edit dialogs: show the key the new ticket gets, and only the chosen project's epics.
(() => {
  const dataElement = document.getElementById("ticket-form-data");
  if (!dataElement) return;
  const data = JSON.parse(dataElement.textContent);
  document.querySelectorAll("[data-ticket-form]").forEach((form) => {
    const project = form.elements.task_list;
    const epic = form.elements.epic;
    const hint = form.querySelector("[data-next-key]");
    const sync = () => {
      if (hint)
        hint.textContent = data.next_keys[project.value]
          ? `Wird ${data.next_keys[project.value]}`
          : "Kommt in den Eingang";
      Array.from(epic.options).forEach((option) => {
        option.hidden = Boolean(option.value) && String(data.epic_projects[option.value]) !== project.value;
      });
      if (epic.selectedOptions[0]?.hidden) epic.value = "";
    };
    project.addEventListener("change", sync);
    sync();
  });
})();

// Backlog & Archive: "select all" per group, and the bulk bar shows how many tickets are ticked.
(() => {
  const bar = document.querySelector("[data-ticket-bulk]");
  if (!bar) return;
  const count = bar.querySelector("[data-bulk-count]");
  const sync = () => {
    const ticked = document.querySelectorAll("[data-bulk-item]:checked").length;
    bar.classList.toggle("is-active", ticked > 0);
    count.textContent = ticked ? `${ticked} ausgewählt` : "Auswahl";
    bar.querySelectorAll("button").forEach((button) => {
      button.disabled = !ticked;
    });
  };
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-bulk-all]")) {
      event.target
        .closest("table")
        .querySelectorAll("[data-bulk-item]")
        .forEach((box) => {
          box.checked = event.target.checked;
        });
    }
    if (event.target.matches("[data-bulk-all], [data-bulk-item]")) sync();
  });
  document.addEventListener("lunora:soft-update", sync);
  sync();
})();

// Small selects that save on change (release and sprint on the ticket page).
document.addEventListener("change", (event) => {
  if (event.target.matches("select[data-submit-on-change]")) event.target.form.requestSubmit();
});

// Timeline: drag a bar to move the ticket's dates, drag its right edge to move the end only.
// Keyboard: Alt+Arrow moves by a day, Alt+Shift+Arrow moves the end. The server snaps to days.
(() => {
  const submitShift = (bar, moveDays, endDays) => {
    const form = document.querySelector("[data-timeline-form]");
    if (!form || (!moveDays && !endDays)) return;
    form.elements.task_id.value = bar.dataset.timelineBar;
    form.elements.move_days.value = moveDays;
    form.elements.end_days.value = endDays;
    form.requestSubmit();
  };
  let drag = null;
  document.addEventListener("pointerdown", (event) => {
    const bar = event.target.closest("[data-timeline-bar]");
    if (!bar || event.button !== 0) return;
    const track = bar.parentElement;
    const table = bar.closest("[data-window-days]");
    drag = {
      bar,
      startX: event.clientX,
      dayWidth: track.clientWidth / Number(table.dataset.windowDays),
      resize: event.target.classList.contains("timeline-bar-end"),
      width: bar.offsetWidth,
      days: 0,
    };
    bar.setPointerCapture(event.pointerId);
  });
  document.addEventListener("pointermove", (event) => {
    if (!drag) return;
    drag.days = Math.round((event.clientX - drag.startX) / drag.dayWidth);
    const offset = drag.days * drag.dayWidth;
    if (drag.resize) {
      drag.bar.style.width = `${Math.max(drag.width + offset, drag.dayWidth)}px`;
    } else {
      drag.bar.style.transform = `translateX(${offset}px)`;
    }
    drag.bar.classList.toggle("is-dragging", drag.days !== 0);
  });
  document.addEventListener("pointerup", () => {
    if (!drag) return;
    const { bar, days, resize } = drag;
    drag = null;
    if (!days) return;
    // A drag is not a click: keep the link from opening the ticket.
    bar.addEventListener("click", (event) => event.preventDefault(), { once: true });
    submitShift(bar, resize ? 0 : days, resize ? days : 0);
  });
  document.addEventListener("keydown", (event) => {
    const bar = event.target.closest?.("[data-timeline-bar]");
    if (!bar || !event.altKey || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    const step = event.key === "ArrowLeft" ? -1 : 1;
    submitShift(bar, event.shiftKey ? 0 : step, event.shiftKey ? step : 0);
  });
})();
