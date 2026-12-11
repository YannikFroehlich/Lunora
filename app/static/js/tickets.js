// Ticket pages (/tickets/…): filters submit on change, and board cards move between columns by
// drag and drop. A drop posts the same status form as the card's "…" menu (the keyboard route),
// inside the board's soft region, so base.js re-renders the board from the server's answer.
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

  let dragged = null;

  function columnAt(target) {
    return dragged ? target.closest?.("[data-ticket-column]") : null;
  }

  function clearTargets() {
    document.querySelectorAll("[data-ticket-column].is-drop-target").forEach((column) => {
      column.classList.remove("is-drop-target");
    });
  }

  document.addEventListener("dragstart", (event) => {
    const card = event.target.closest?.("[data-ticket-card]");
    if (!card) return;
    dragged = card;
    card.classList.add("is-dragging");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", card.dataset.ticketCard);
  });

  document.addEventListener("dragend", () => {
    dragged?.classList.remove("is-dragging");
    dragged = null;
    clearTargets();
  });

  document.addEventListener("dragover", (event) => {
    const column = columnAt(event.target);
    if (!column) return;
    event.preventDefault();
    if (!column.classList.contains("is-drop-target")) {
      clearTargets();
      column.classList.add("is-drop-target");
    }
  });

  document.addEventListener("drop", (event) => {
    const column = columnAt(event.target);
    if (!column) return;
    event.preventDefault();
    const card = dragged;
    clearTargets();
    if (card.closest("[data-ticket-column]") === column) return;
    const template = card.querySelector("form");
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
    if (column.dataset.ticketColumn === "done") card.remove();
    else column.querySelector(".ticket-cards")?.append(card);
    document.querySelector("[data-ticket-board]").append(form);
    form.requestSubmit();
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

// Backlog: "select all" per group, and the bulk bar shows how many tickets are ticked.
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
  sync();
})();

// Small selects that save on change (the release on the ticket page).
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
