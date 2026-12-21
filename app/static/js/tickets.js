// Ticket pages (/tickets/…): filters submit on change, board cards move between columns or back
// to the backlog, backlog drawer items drag directly onto board columns, and backlog rows drag
// between Backlog and Sprints. Every drag posts the same form as its keyboard route inside a
// soft region, so base.js re-renders the affected regions from the server's answer.

// Asks before tickets an open ticket still blocks move to "In Arbeit" (LUNORA-141). The move buttons
// carry the same question as data-confirm; this covers dragging and changing several at once.
function confirmBlocked(items, status) {
  if (status !== "in_progress") return true;
  const lines = [...items]
    .filter((item) => item?.dataset.blockedBy)
    .map((item) => `${item.dataset.ticketKey} wird noch von ${item.dataset.blockedBy} blockiert.`);
  return !lines.length || window.confirm(`${lines.join("\n")}\nTrotzdem verschieben?`);
}

(() => {
  // Delegated: a soft page navigation (LUNORA-87) brings a new filter form.
  document.addEventListener("change", (event) => {
    const box = event.target;
    const filters = box.closest?.("[data-ticket-filters]");
    if (!filters) return;
    if (box.matches("[data-single-choice]") && box.checked) {
      filters.querySelectorAll(`[name="${box.name}"]`).forEach((other) => {
        if (other !== box) other.checked = false;
      });
    }
    if (box.type !== "search") filters.requestSubmit();
  });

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

  // Manual order (LUNORA-56): with "Sortieren: Manuell" a row dropped on another own row of the
  // same table takes its place, before or after it depending on the pointer's half.
  function rankRowAt(target) {
    if (!draggedSprintRow || !draggedSprintRow.closest("[data-rank-order]")) return null;
    const row = target.closest?.("tr[data-sprint-ticket]");
    if (!row || row === draggedSprintRow || row.closest("tbody") !== draggedSprintRow.closest("tbody")) return null;
    return row;
  }

  function clearRankMarks() {
    document.querySelectorAll("tr.is-rank-before, tr.is-rank-after").forEach((row) => {
      row.classList.remove("is-rank-before", "is-rank-after");
    });
  }

  function clearTargets() {
    clearRankMarks();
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
    const rankRow = rankRowAt(event.target);
    if (rankRow) {
      event.preventDefault();
      const box = rankRow.getBoundingClientRect();
      const before = event.clientY < box.top + box.height / 2;
      clearTargets();
      rankRow.classList.add(before ? "is-rank-before" : "is-rank-after");
      return;
    }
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
      if (!board || !form || !confirmBlocked([item], column.dataset.ticketColumn)) return;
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
      if (!template || !confirmBlocked([card], column.dataset.ticketColumn)) return;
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
      const rankRow = rankRowAt(event.target);
      if (rankRow) {
        event.preventDefault();
        const placement = rankRow.classList.contains("is-rank-before") ? "before" : "after";
        const row = draggedSprintRow;
        clearTargets();
        rankRow.insertAdjacentElement(placement === "before" ? "beforebegin" : "afterend", row);
        submitRank(row, rankRow, placement);
        return;
      }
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

  function submitRank(row, target, placement) {
    const form = document.querySelector("[data-rank-form]");
    if (!form) return;
    form.elements.task_id.value = row.dataset.sprintTicket;
    form.elements.target_id.value = target.dataset.sprintTicket;
    form.elements.placement.value = placement;
    form.requestSubmit();
  }

  // Keyboard route: Alt+Arrow up/down moves the own row holding the focus past its own neighbour.
  document.addEventListener("keydown", (event) => {
    if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    const row = event.target.closest?.("[data-rank-order] tr[data-sprint-ticket]");
    if (!row) return;
    const up = event.key === "ArrowUp";
    let neighbour = up ? row.previousElementSibling : row.nextElementSibling;
    while (neighbour && !neighbour.matches("tr[data-sprint-ticket]")) {
      neighbour = up ? neighbour.previousElementSibling : neighbour.nextElementSibling;
    }
    event.preventDefault();
    if (!neighbour) return;
    neighbour.insertAdjacentElement(up ? "beforebegin" : "afterend", row);
    event.target.focus();
    submitRank(row, neighbour, up ? "before" : "after");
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
    const input = wrap?.querySelector('input[name="end_date"], input[name="new_sprint_end_date"]');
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

  const syncCompleteTarget = (select) => {
    const form = select?.closest("[data-sprint-complete-form]");
    if (!form) return;
    const isNew = select.value === "__new__";
    const newWrap = form.querySelector("[data-sprint-complete-new]");
    const nameInput = form.querySelector("[data-sprint-new-name]");
    if (newWrap) {
      newWrap.hidden = !isNew;
      newWrap.querySelectorAll("input, textarea, select").forEach((field) => {
        field.disabled = !isNew;
      });
    }
    if (nameInput) nameInput.required = isNew;
    if (isNew) {
      const infiniteToggle = form.querySelector("[data-sprint-infinite-toggle]");
      if (infiniteToggle) syncInfinite(form, infiniteToggle.checked);
    }
    const hint = form.querySelector("[data-sprint-complete-hint]");
    if (hint) {
      const count = Number(form.dataset.openCount || 0);
      const countHtml = `<strong>${count}</strong> offene${count === 1 ? "s" : ""} Ticket${count === 1 ? "" : "s"} ${count === 1 ? "wird" : "werden"}`;
      if (!select.value) {
        hint.innerHTML = `${countHtml} ins Backlog verschoben.`;
      } else if (isNew) {
        const label = nameInput?.value.trim() || "dem neuen Sprint";
        const span = document.createElement("span");
        span.textContent = label;
        hint.innerHTML = `${countHtml} in den neuen Sprint „${span.innerHTML}“ übernommen.`;
      } else {
        const optionText = select.selectedOptions?.[0]?.textContent?.trim() || "den gewählten Sprint";
        const span = document.createElement("span");
        span.textContent = optionText;
        hint.innerHTML = `${countHtml} nach „${span.innerHTML}“ verschoben.`;
      }
    }
  };

  document.addEventListener("change", (event) => {
    const targetSelect = event.target.closest?.("[data-sprint-complete-target]");
    if (targetSelect) {
      syncCompleteTarget(targetSelect);
      return;
    }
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

  document.addEventListener("input", (event) => {
    const nameInput = event.target.closest?.("[data-sprint-new-name]");
    if (!nameInput) return;
    const form = nameInput.closest("[data-sprint-complete-form]");
    const select = form?.querySelector("[data-sprint-complete-target]");
    if (select) syncCompleteTarget(select);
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
      const startInput = form.querySelector('input[name="start_date"], input[name="new_sprint_start_date"]');
      const endInput = form.querySelector('input[name="end_date"], input[name="new_sprint_end_date"]');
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
  if (label && !label.dataset.copyIdle) label.dataset.copyIdle = label.textContent;
  try {
    await navigator.clipboard.writeText(button.dataset.copyLink);
    if (label) label.textContent = "Kopiert";
  } catch {
    if (label) label.textContent = "Kopieren nicht möglich";
  }
  window.setTimeout(() => {
    if (label) label.textContent = label.dataset.copyIdle;
  }, 2000);
});

// "Release-Notes kopieren": copies the text of the (hidden) field the button names.
document.addEventListener("click", async (event) => {
  const button = event.target.closest?.("[data-copy-from]");
  if (!button) return;
  const source = document.getElementById(button.dataset.copyFrom);
  const label = button.querySelector("[data-copy-label]");
  const original = label?.textContent;
  try {
    await navigator.clipboard.writeText(source?.value ?? "");
    if (label) label.textContent = "Kopiert";
  } catch {
    if (label) label.textContent = "Kopieren nicht möglich";
  }
  window.setTimeout(() => {
    if (label) label.textContent = original;
  }, 2000);
});

// Ticket attachments (LUNORA-59): files dropped on the panel or pasted anywhere on the page
// (a screenshot from the clipboard) go through the panel's upload form like picked ones.
(() => {
  const upload = (files, panel = null) => {
    const form = (panel || document).querySelector("[data-ticket-attachment-form]");
    const input = form?.querySelector('input[type="file"]');
    if (!input || !files.length) return false;
    const transfer = new DataTransfer();
    const now = new Date();
    const pad = (value) => String(value).padStart(2, "0");
    const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}`;
    files.forEach((file, index) => {
      // Pasted screenshots all arrive as "image.png"; give them a telling, distinct name.
      const pasted = /^image\.(png|jpe?g|webp)$/i.test(file.name);
      const name = pasted
        ? `screenshot-${stamp}${index ? `-${index + 1}` : ""}.${file.name.split(".").pop()}`
        : file.name;
      transfer.items.add(pasted ? new File([file], name, { type: file.type }) : file);
    });
    input.files = transfer.files;
    form.requestSubmit();
    return true;
  };

  document.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files || [])];
    if (files.length && upload(files)) event.preventDefault();
  });

  document.addEventListener("dragover", (event) => {
    const panel = event.target.closest?.("[data-ticket-attachments]");
    if (!panel || !event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    panel.classList.add("is-dragover");
  });
  document.addEventListener("dragleave", (event) => {
    const panel = event.target.closest?.("[data-ticket-attachments]");
    if (panel && !panel.contains(event.relatedTarget)) panel.classList.remove("is-dragover");
  });
  document.addEventListener("drop", (event) => {
    const panel = event.target.closest?.("[data-ticket-attachments]");
    if (!panel) return;
    event.preventDefault();
    panel.classList.remove("is-dragover");
    upload([...(event.dataTransfer?.files || [])], panel);
  });
})();

// Create and edit dialogs: show the key the new ticket gets, and only the chosen project's epics
// and components (LUNORA-100).
// The edit dialog's fields sit in a soft region, so elements are looked up afresh on every sync.
(() => {
  // Read on every use: a soft page navigation (LUNORA-87) brings the next page's data.
  const formData = () => {
    const element = document.getElementById("ticket-form-data");
    return element ? JSON.parse(element.textContent) : null;
  };
  const sync = (form) => {
    const data = formData();
    if (!data) return;
    const project = form.elements.task_list;
    const epic = form.elements.epic;
    if (!project || !epic) return;
    const hint = form.querySelector("[data-next-key]");
    if (hint)
      hint.textContent = data.next_keys[project.value]
        ? `Wird ${data.next_keys[project.value]}`
        : "Kommt in den Eingang";
    const owners = [
      [epic, data.epic_projects],
      [form.elements.component, data.component_projects || {}],
    ];
    owners.forEach(([select, projects]) => {
      if (!select) return;
      Array.from(select.options).forEach((option) => {
        option.hidden = Boolean(option.value) && String(projects[option.value]) !== project.value;
      });
      if (select.selectedOptions[0]?.hidden) select.value = "";
    });
    applyTemplate(form, data);
  };
  // Description template per project and kind (LUNORA-163), only while creating and only as long as
  // the field is empty or still holds the template put in last time.
  const applyTemplate = (form, data) => {
    const description = form.elements.description;
    if (form.elements.form_name?.value !== "task_add" || !description || !data.description_templates) return;
    if (description.value.trim() && description.value !== form.dataset.templateText) return;
    const kind = form.querySelector('[name="kind"]:checked')?.value || "task";
    const text = (data.description_templates[form.elements.task_list.value] || {})[kind] || "";
    description.value = text;
    form.dataset.templateText = text;
  };
  const syncAll = () => document.querySelectorAll("[data-ticket-form]").forEach(sync);
  document.addEventListener("change", (event) => {
    const form = event.target.closest?.("[data-ticket-form]");
    if (form && (event.target.name === "task_list" || event.target.name === "kind")) sync(form);
  });
  document.addEventListener("lunora:soft-update", syncAll);
  syncAll();
})();

// Backlog & Archive: "select all" per group, Shift-click for a range, X ticks the focused row, Esc
// clears the selection, and the bulk bar shows how many tickets are ticked. A bulk action on many
// tickets asks first.
const BULK_CONFIRM_FROM = 10;
(() => {
  // Looked up on every use: a soft page navigation (LUNORA-87) brings a new bar, or none.
  const bulkBar = () => document.querySelector("[data-ticket-bulk]");
  const boxes = () => Array.from(document.querySelectorAll("[data-bulk-item]"));
  let anchor = null;
  const sync = () => {
    const bar = bulkBar();
    if (!bar) return;
    const count = bar.querySelector("[data-bulk-count]");
    const ticked = document.querySelectorAll("[data-bulk-item]:checked").length;
    bar.classList.toggle("is-active", ticked > 0);
    if (count) count.textContent = ticked ? `${ticked} ausgewählt` : "Auswahl";
    bar.querySelectorAll("button").forEach((button) => {
      button.disabled = !ticked;
    });
    document.querySelectorAll("table [data-bulk-all]").forEach((all) => {
      const own = Array.from(all.closest("table").querySelectorAll("[data-bulk-item]"));
      const checked = own.filter((box) => box.checked).length;
      all.checked = own.length > 0 && checked === own.length;
      all.indeterminate = checked > 0 && checked < own.length;
    });
  };
  const clear = () => {
    boxes().forEach((box) => {
      box.checked = false;
    });
    anchor = null;
    sync();
  };
  document.addEventListener("click", (event) => {
    const box = event.target.closest?.("[data-bulk-item]");
    if (!box) return;
    // Shift-click (or Shift+Space) sets every box between the last one clicked and this one.
    const all = boxes();
    if (event.shiftKey && anchor && all.includes(anchor) && anchor !== box) {
      const [from, to] = [all.indexOf(anchor), all.indexOf(box)].sort((a, b) => a - b);
      all.slice(from, to + 1).forEach((item) => {
        item.checked = box.checked;
      });
      sync();
    }
    anchor = box;
  });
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
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    if (target.closest?.("dialog, [role='menu']")) return;
    const typing = target.matches?.("input:not([type='checkbox']), textarea, select, [contenteditable]");
    if (event.key === "Escape" && !typing && document.querySelector("[data-bulk-item]:checked")) {
      event.preventDefault();
      clear();
      return;
    }
    if ((event.key === "x" || event.key === "X") && !typing) {
      const box = target.closest?.("tr")?.querySelector("[data-bulk-item]");
      if (!box) return;
      event.preventDefault();
      box.click();
    }
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-ticket-bulk] [data-bulk-clear]")) clear();
  });
  // In the capture phase, so it runs before base.js's soft submit and data-confirm (both listen on
  // the document while the event bubbles).
  document.addEventListener(
    "submit",
    (event) => {
      const form = event.target.closest?.("[data-ticket-bulk]");
      if (!form) return;
      const items = [...document.querySelectorAll("[data-bulk-item]:checked")];
      const rows = items.map((box) => box.closest("[data-backlog-row]"));
      if (event.submitter?.value === "status" && !confirmBlocked(rows, form.elements.bulk_status?.value)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      const ticked = items.length;
      if (ticked < BULK_CONFIRM_FROM || event.submitter?.dataset.confirm) return;
      const label = event.submitter?.getAttribute("aria-label") || event.submitter?.textContent.trim() || "Ändern";
      if (!window.confirm(`${label}: ${ticked} Tickets auf einmal ändern?`)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    },
    true,
  );
  document.addEventListener("lunora:soft-update", () => {
    anchor = null;
    sync();
  });
  sync();
})();

// Backlog custom right-click context menu: acts on checked tickets (or the right-clicked ticket
// when nothing is checked) and submits the same bulk action form inside the soft region.
(() => {
  // Looked up on every use: a soft page navigation (LUNORA-87) brings a new menu, or none.
  const contextMenu = () => document.querySelector("[data-backlog-context-menu]");
  let activeRows = [];
  let singleUrl = "";

  const clearHighlight = () => {
    activeRows.forEach((row) => row.classList.remove("has-context-menu"));
    activeRows = [];
  };

  const closeMenu = () => {
    const menu = contextMenu();
    if (menu && !menu.hidden) menu.hidden = true;
    clearHighlight();
  };

  const positionMenu = (menu, x, y) => {
    menu.querySelectorAll("details[open]").forEach((node) => {
      node.open = false;
    });
    menu.hidden = false;
    const rect = menu.getBoundingClientRect();
    const pad = 12;
    const left = Math.max(pad, Math.min(x, window.innerWidth - rect.width - pad));
    const top = Math.max(pad, Math.min(y, window.innerHeight - rect.height - pad));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.querySelector("button:not([hidden])")?.focus({ preventScroll: true });
  };

  const resolveRows = (clickedRow) => {
    // A board card (LUNORA-90) or a row of the board's backlog drawer (LUNORA-113) acts on itself;
    // neither has checkboxes.
    if (clickedRow?.matches("[data-ticket-card], [data-backlog-card]")) return [clickedRow];
    const checkedBoxes = Array.from(document.querySelectorAll("[data-bulk-item]:checked"));
    if (checkedBoxes.length > 0) {
      return checkedBoxes.map((box) => box.closest("tr[data-backlog-row]")).filter(Boolean);
    }
    return clickedRow ? [clickedRow] : [];
  };
  const rowId = (row) => row.dataset.backlogRow || row.dataset.ticketCard || row.dataset.backlogCard;

  document.addEventListener("contextmenu", (event) => {
    // Backlog rows, the cards of the board and the rows of its backlog drawer (LUNORA-113).
    const row = event.target.closest?.(
      "tr[data-backlog-row], [data-ticket-board] [data-ticket-card], [data-backlog-card]",
    );
    const inBacklogArea = row || event.target.closest?.("[data-sprint-board]");
    if (!inBacklogArea) return;
    const checkedAny = document.querySelector("[data-bulk-item]:checked");
    if (!row && !checkedAny) return;
    const rows = resolveRows(row);
    const menu = contextMenu();
    if (!rows.length || !menu) return;
    const head = menu.querySelector("[data-context-head]");
    const openBtn = menu.querySelector("[data-context-open]");
    const archiveBtn = menu.querySelector("[data-context-archive-btn]");
    const backlogBtn = menu.querySelector("[data-context-backlog-btn]");
    const boardSub = menu.querySelector("[data-context-board-sub]");
    event.preventDefault();
    closeMenu();
    activeRows = rows;
    activeRows.forEach((item) => item.classList.add("has-context-menu"));

    if (head) {
      head.textContent =
        rows.length === 1 ? `${rows[0].dataset.ticketKey || "Ticket"}` : `${rows.length} Tickets ausgewählt`;
    }
    singleUrl = rows.length === 1 ? rows[0].dataset.ticketUrl || "" : "";
    if (openBtn) openBtn.hidden = !singleUrl;
    if (archiveBtn) {
      archiveBtn.hidden = !rows.some((item) => item.dataset.ticketDone === "1");
    }
    if (backlogBtn) {
      backlogBtn.hidden = !rows.some((item) => Boolean(item.dataset.ticketSprint));
    }
    // "Ins Board" with a column instead of "Zurück ins Backlog" for a row of the drawer.
    if (boardSub) boardSub.hidden = !(rows.length === 1 && rows[0].matches("[data-backlog-card]"));
    // Actions only the owner may take stay out for someone else's ticket (data-ticket-own="0").
    const allOwn = rows.every((item) => item.dataset.ticketOwn !== "0");
    menu.querySelectorAll("[data-context-own]").forEach((node) => {
      // Archive, "Zurück ins Backlog" and "Ins Board" keep their own condition from above.
      if (!allOwn) node.hidden = true;
      else if (node !== archiveBtn && node !== backlogBtn && node !== boardSub) node.hidden = false;
    });
    // The context-menu key or Shift+F10 reports no pointer position: open at the card instead.
    let { clientX: x, clientY: y } = event;
    if (!x && !y) {
      const box = (row || event.target).getBoundingClientRect();
      x = box.left + 16;
      y = box.top + 16;
    }
    positionMenu(menu, x, y);
  });

  document.addEventListener("click", (event) => {
    if (!event.target.closest?.("[data-backlog-context-menu]")) return;
    if (event.target.closest("[data-context-open]")) {
      const targetUrl = singleUrl;
      closeMenu();
      if (targetUrl) window.location.assign(targetUrl);
      return;
    }
    const button = event.target.closest?.("button[data-context-action]");
    if (!button) return;
    const action = button.dataset.contextAction;
    const value = button.dataset.contextValue ?? "";
    const ids = activeRows.map(rowId).filter(Boolean);
    if (!ids.length) {
      closeMenu();
      return;
    }
    if (action === "delete") {
      const promptText =
        ids.length === 1
          ? `${activeRows[0].dataset.ticketKey || "Dieses Ticket"} in den Papierkorb legen?`
          : `${ids.length} ausgewählte Tickets in den Papierkorb legen?`;
      if (!window.confirm(promptText)) {
        closeMenu();
        return;
      }
    } else if (ids.length >= BULK_CONFIRM_FROM && !window.confirm(`${ids.length} Tickets auf einmal ändern?`)) {
      closeMenu();
      return;
    }
    if ((action === "board" || action === "status") && !confirmBlocked(activeRows, value)) {
      closeMenu();
      return;
    }
    if (action === "board") {
      // The drag route's form (LUNORA-93): into the active sprint, with the column as its status.
      const board = document.querySelector("[data-ticket-board]");
      const pullForm = board?.querySelector("[data-board-pull-form]");
      closeMenu();
      if (!pullForm) return;
      pullForm.elements.task_id.value = ids[0];
      pullForm.elements.sprint_id.value = board.dataset.activeSprint || "";
      pullForm.elements.stage.value = value;
      pullForm.requestSubmit();
      return;
    }
    const form = document.querySelector("[data-backlog-context-form]");
    if (!form) {
      closeMenu();
      return;
    }
    form.elements.bulk_action.value = action;
    [
      "bulk_status",
      "bulk_resolution",
      "bulk_sprint",
      "bulk_priority",
      "bulk_epic",
      "bulk_component",
      "bulk_release",
      "bulk_label",
    ].forEach((name) => {
      if (form.elements[name]) form.elements[name].value = "";
    });
    const fieldName = `bulk_${button.dataset.contextField || action}`;
    if (form.elements[fieldName]) form.elements[fieldName].value = value;
    const idHolder = form.querySelector("[data-context-ids]");
    if (idHolder) {
      idHolder.replaceChildren(
        ...ids.map((id) => {
          const input = document.createElement("input");
          input.type = "hidden";
          input.name = "task_ids";
          input.value = id;
          return input;
        }),
      );
    }
    closeMenu();
    form.requestSubmit();
  });

  document.addEventListener("click", (event) => {
    const menu = contextMenu();
    if (menu && !menu.hidden && !event.target.closest("[data-backlog-context-menu]")) closeMenu();
  });

  document.addEventListener("keydown", (event) => {
    const menu = contextMenu();
    if (!menu || menu.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeMenu();
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const items = Array.from(menu.querySelectorAll("button:not([hidden]), summary")).filter(
        (node) => node.offsetParent !== null,
      );
      if (!items.length) return;
      event.preventDefault();
      const index = items.indexOf(document.activeElement);
      const next =
        event.key === "ArrowDown"
          ? items[(index + 1) % items.length]
          : items[(index - 1 + items.length) % items.length];
      next.focus();
    }
  });

  document.addEventListener(
    "toggle",
    (event) => {
      const menu = event.target.closest?.("[data-backlog-context-menu]");
      if (!menu || menu.hidden) return;
      const rect = menu.getBoundingClientRect();
      const pad = 12;
      if (rect.bottom > window.innerHeight - pad) {
        menu.style.top = `${Math.max(pad, window.innerHeight - rect.height - pad)}px`;
      }
    },
    true,
  );

  window.addEventListener("resize", closeMenu);
  window.addEventListener(
    "scroll",
    (event) => {
      const menu = contextMenu();
      if (menu && !menu.hidden && !menu.contains(event.target)) closeMenu();
    },
    true,
  );
  document.addEventListener("lunora:soft-update", closeMenu);
})();

// Small fields that save on change (release, sprint, story points on the ticket page).
document.addEventListener("change", (event) => {
  if (event.target.matches("select[data-submit-on-change], input[data-submit-on-change]")) {
    if (event.target.checkValidity()) event.target.form.requestSubmit();
    else event.target.reportValidity();
  }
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

// Keyboard shortcuts (LUNORA-33). Everywhere on the ticket pages: c opens "Ticket erstellen", /
// the search, ? the overview. On the board: j/k/↓/↑ move within a column, h/l/←/→ to the next
// column, Enter opens the focused ticket (it is a link), 1–5 set its status. Never while typing,
// with Ctrl/Alt/Cmd held, or while a dialog or menu is open.
(() => {
  const typingTarget = (target) =>
    target instanceof Element &&
    (target.matches("input, textarea, select, [contenteditable]:not([contenteditable='false'])") ||
      target.closest("[contenteditable]:not([contenteditable='false'])"));
  const visible = (element) => element.getClientRects().length > 0;
  const board = () => document.querySelector("[data-ticket-board]");
  const cardOf = (element) => element?.closest?.("[data-ticket-card]");
  const focusCard = (card) => {
    if (!card) return;
    const link = card.querySelector(".ticket-card-title");
    link?.focus({ preventScroll: true });
    card.scrollIntoView({ block: "nearest", inline: "nearest" });
  };
  // Columns are [data-ticket-column] boxes; grouped by project they repeat per lane.
  const columns = () => [...(board()?.querySelectorAll("[data-ticket-column]") || [])].filter(visible);
  const cardsIn = (column) => [...column.querySelectorAll("[data-ticket-card]")].filter(visible);
  const firstCard = () => {
    for (const column of columns()) {
      const cards = cardsIn(column);
      if (cards.length) return cards[0];
    }
    return null;
  };

  const moveVertical = (card, step) => {
    const status = card.closest("[data-ticket-column]")?.dataset.ticketColumn;
    // Across lanes too: all boxes of the same status, top to bottom.
    const cards = columns()
      .filter((column) => column.dataset.ticketColumn === status)
      .flatMap(cardsIn);
    return cards[cards.indexOf(card) + step] || null;
  };

  const moveHorizontal = (card, step) => {
    const column = card.closest("[data-ticket-column]");
    const row = columns().filter((item) => item.parentElement === column.parentElement);
    const index = cardsIn(column).indexOf(card);
    for (let position = row.indexOf(column) + step; position >= 0 && position < row.length; position += step) {
      const cards = cardsIn(row[position]);
      if (cards.length) return cards[Math.min(index, cards.length - 1)];
    }
    return null;
  };

  const setStatus = (card, number) => {
    const statuses = [...new Set(columns().map((column) => column.dataset.ticketColumn))];
    const status = statuses[number - 1];
    const button = status && card.querySelector(`[data-card-status-form] button[value="${status}"]`);
    // No button: the ticket already has that status.
    button?.form.requestSubmit(button);
  };

  const MOVES = {
    j: [moveVertical, 1],
    ArrowDown: [moveVertical, 1],
    k: [moveVertical, -1],
    ArrowUp: [moveVertical, -1],
    l: [moveHorizontal, 1],
    ArrowRight: [moveHorizontal, 1],
    h: [moveHorizontal, -1],
    ArrowLeft: [moveHorizontal, -1],
  };

  // A status change or a background refresh replaces the board's markup, and with it the focused
  // card: the focus follows the ticket to its new place instead of falling back to the page.
  let lastCard = null;
  document.addEventListener("focusin", (event) => {
    lastCard = cardOf(event.target) || null;
  });
  document.addEventListener("lunora:soft-update", () => {
    if (!lastCard || lastCard.isConnected || typingTarget(document.activeElement)) return;
    if (document.querySelector("dialog[open]")) return;
    focusCard(board()?.querySelector(`[data-ticket-card="${lastCard.dataset.ticketCard}"]`));
  });

  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
    if (typingTarget(event.target)) return;
    if (document.querySelector("dialog[open], [role='menu']:not([hidden]), details.details-menu[open]")) return;

    if (event.key === "?") {
      event.preventDefault();
      document.getElementById("ticket-shortcuts")?.showModal();
      return;
    }
    if (event.key === "/") {
      const search = document.querySelector("[data-ticket-filters] input[name='q']");
      if (!search) return;
      event.preventDefault();
      search.focus();
      search.select();
      return;
    }
    if (event.key === "c") {
      const dialog = document.getElementById("ticket-create");
      if (!dialog) return;
      event.preventDefault();
      dialog.showModal();
      return;
    }
    if (!board()) return;
    const card = cardOf(document.activeElement);
    if (event.key === "Escape" && card) {
      event.preventDefault();
      document.activeElement.blur();
      return;
    }
    if (card && /^[1-5]$/.test(event.key)) {
      event.preventDefault();
      setStatus(card, Number(event.key));
      return;
    }
    const move = MOVES[event.key];
    if (!move || event.shiftKey) return;
    // Arrow keys only steer cards once one has the focus; otherwise they scroll as usual.
    if (!card && event.key.startsWith("Arrow")) return;
    const target = card ? move[0](card, move[1]) : firstCard();
    if (card && !target) return;
    event.preventDefault();
    focusCard(target);
  });
})();

// Phones (LUNORA-39): the board shows one column per swipe. The chips above it jump to a column and
// follow the swipes; strips that scroll sideways (the views strip) fade out at the edge that has more.
(() => {
  const boardScroller = () => document.querySelector(".ticket-board-scroll");
  const markCurrentColumn = () => {
    const scroller = boardScroller();
    const buttons = document.querySelectorAll("[data-column-jump]");
    if (!scroller || !buttons.length) return;
    const left = scroller.getBoundingClientRect().left;
    let current = null;
    let best = Infinity;
    scroller.querySelectorAll(".ticket-column").forEach((column) => {
      const distance = Math.abs(column.getBoundingClientRect().left - left);
      if (distance < best) {
        best = distance;
        current = column.dataset.ticketColumn;
      }
    });
    buttons.forEach((button) => {
      if (button.dataset.columnJump === current) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    });
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-column-jump]");
    if (!button) return;
    const column = document.querySelector(`.ticket-column[data-ticket-column="${button.dataset.columnJump}"]`);
    const scroller = boardScroller();
    if (!column || !scroller) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    scroller.scrollTo({
      left: scroller.scrollLeft + column.getBoundingClientRect().left - scroller.getBoundingClientRect().left,
      behavior: reduce ? "auto" : "smooth",
    });
  });

  let frame = 0;
  document.addEventListener(
    "scroll",
    (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches(".ticket-board-scroll")) {
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(markCurrentColumn);
      }
    },
    true,
  );
  window.addEventListener("resize", markCurrentColumn);
  document.addEventListener("lunora:soft-update", markCurrentColumn);
  markCurrentColumn();
})();

// Timeline on phones (LUNORA-40): the chart is wider than the screen, so it opens scrolled to today
// rather than to the start of the window. Later swaps keep the user's position (the scroller has an id).
(() => {
  const scrollToToday = () => {
    const scroller = document.querySelector("[data-timeline-scroll]");
    const today = scroller?.querySelector(".timeline-today");
    if (!scroller || !today || scroller.scrollWidth <= scroller.clientWidth) return;
    const sticky = scroller.querySelector("tbody th")?.getBoundingClientRect().width || 0;
    const offset = today.getBoundingClientRect().left - scroller.getBoundingClientRect().left;
    // Today a third into the visible chart, so bars that started a little earlier show too.
    scroller.scrollLeft = Math.max(0, offset - sticky - (scroller.clientWidth - sticky) / 3);
  };
  scrollToToday();
  // A new page, not a background refresh: the user's own scrolling stays (LUNORA-87).
  document.addEventListener("lunora:soft-page", scrollToToday);
})();

// The board's backlog drawer (LUNORA-93): it grows with its rows, which come in pages. The board
// renders the first page; the row "… weitere laden" at the end fetches the next one from the
// list's data-backlog-url (ticket_board_backlog) as soon as it nears the viewport (or is clicked).
// The search field (LUNORA-50) asks the server too, so it covers the whole backlog, not only the
// loaded rows. A swap of the drawer (a background refresh, "Ins Board") renders the first page
// again: the typed search and as many rows as were loaded are then fetched back in one go.
(() => {
  const PAGE_SIZE = 30;
  let query = "";
  let loaded = 0;
  let stateUrl = "";
  let searchTimer = 0;
  let request = 0;
  let observer = null;
  // The list's height and the page's scroll position as last seen, to hold both across a swap.
  let listHeight = 0;
  let scrollY = window.scrollY;

  const list = () => document.getElementById("board-backlog-list");
  const pageUrl = () => window.location.pathname + window.location.search;
  const rowCount = () => list()?.querySelectorAll("[data-backlog-card]").length || 0;

  function drawerUrl(params) {
    const url = new URL(list().dataset.backlogUrl, window.location.origin);
    Object.entries(params).forEach(([name, value]) => {
      if (value) url.searchParams.set(name, value);
      else url.searchParams.delete(name);
    });
    return url.toString();
  }

  function showEmpty() {
    const empty = document.querySelector("[data-backlog-search-empty]");
    if (empty) empty.hidden = !query || rowCount() > 0;
  }

  // Fetches rows and either replaces the list's rows or takes the place of the "more" row.
  async function load(url, { replace = false, more = null } = {}) {
    const target = list();
    if (!target) return;
    const ticket = ++request;
    target.setAttribute("aria-busy", "true");
    try {
      const answer = await fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } });
      if (!answer.ok || ticket !== request || !target.isConnected) return;
      const template = document.createElement("template");
      template.innerHTML = await answer.text();
      if (replace) target.replaceChildren(template.content);
      else if (more?.isConnected) more.replaceWith(template.content);
      else return;
      loaded = rowCount();
      stateUrl = pageUrl();
      showEmpty();
      window.YFComponents?.init(target);
      observe();
    } catch {
      // Offline or the server failed: the "more" button stays and can be tried again.
    } finally {
      if (ticket === request) {
        target.removeAttribute("aria-busy");
        target.style.minHeight = "";
        listHeight = target.offsetHeight;
      }
    }
  }

  function loadMore(more) {
    if (!more || more.dataset.loading) return;
    more.dataset.loading = "1";
    load(more.dataset.backlogMore, { more }).finally(() => {
      if (more.isConnected) delete more.dataset.loading;
    });
  }

  function observe() {
    observer?.disconnect();
    const more = list()?.querySelector("[data-backlog-more]");
    if (!more || !("IntersectionObserver" in window)) return;
    observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) loadMore(more);
      },
      { rootMargin: "400px 0px" },
    );
    observer.observe(more);
  }

  function search(value) {
    query = value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (!list()) return;
      load(drawerUrl({ search: query, offset: "", limit: "" }), { replace: true });
    }, 200);
  }

  // After a swap: the same page again keeps what the user saw; another page starts afresh.
  function restore() {
    const target = list();
    if (!target) {
      observer?.disconnect();
      return;
    }
    if (stateUrl !== pageUrl()) {
      query = "";
      loaded = 0;
      stateUrl = pageUrl();
    }
    const field = document.querySelector("[data-backlog-search]");
    if (field && field.value !== query) field.value = query;
    const wanted = Math.max(loaded, PAGE_SIZE);
    if (query || rowCount() < Math.min(loaded, wanted)) {
      // The swap brought only the first page: keep the old height until the rows are back, or the
      // page shrinks for a moment and the browser scrolls up.
      if (listHeight > target.offsetHeight) {
        target.style.minHeight = `${listHeight}px`;
        if (window.scrollY < scrollY) window.scrollTo({ top: scrollY, behavior: "instant" });
      }
      load(drawerUrl({ search: query, offset: "", limit: String(wanted) }), { replace: true });
    } else {
      loaded = rowCount();
      showEmpty();
      observe();
    }
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-backlog-more-button]");
    if (button) loadMore(button.closest("[data-backlog-more]"));
  });
  // Opening the drawer brings its last row into view only now.
  document.addEventListener(
    "toggle",
    (event) => {
      if (event.target.id === "board-backlog-drawer" && event.target.open) observe();
    },
    true,
  );
  document.addEventListener("input", (event) => {
    if (event.target.matches?.("[data-backlog-search]")) search(event.target.value);
  });
  document.addEventListener("keydown", (event) => {
    // Enter would submit nothing useful; Esc clears the search first.
    if (!event.target.matches?.("[data-backlog-search]")) return;
    if (event.key === "Enter") event.preventDefault();
    if (event.key === "Escape" && event.target.value) {
      event.preventDefault();
      event.stopPropagation();
      event.target.value = "";
      search("");
    }
  });
  document.addEventListener("lunora:soft-update", restore);
  window.addEventListener(
    "scroll",
    () => {
      if (!list()?.style.minHeight) scrollY = window.scrollY;
    },
    { passive: true },
  );
  stateUrl = pageUrl();
  loaded = rowCount();
  listHeight = list()?.offsetHeight || 0;
  observe();
})();

// Timeline: collapse/expand epic rows (LUNORA-53), kept across soft refreshes in localStorage.
(() => {
  const storageKey = "lunora-timeline-collapsed";
  const load = () => {
    try {
      const raw = JSON.parse(localStorage.getItem(storageKey) || "[]");
      return new Set(Array.isArray(raw) ? raw.map(String) : []);
    } catch {
      return new Set();
    }
  };
  const save = (collapsed) => {
    try {
      localStorage.setItem(storageKey, JSON.stringify([...collapsed]));
    } catch {
      // Storage unavailable (private mode / quota).
    }
  };
  const apply = () => {
    const collapsed = load();
    document.querySelectorAll("[data-timeline-epic-toggle]").forEach((button) => {
      const id = button.dataset.timelineEpicToggle;
      const isCollapsed = collapsed.has(id);
      button.setAttribute("aria-expanded", String(!isCollapsed));
      document.querySelectorAll(`tr[data-timeline-epic-child="${id}"]`).forEach((row) => {
        row.hidden = isCollapsed;
      });
    });
  };
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-timeline-epic-toggle]");
    if (!button) return;
    const id = button.dataset.timelineEpicToggle;
    const collapsed = load();
    if (collapsed.has(id)) {
      collapsed.delete(id);
    } else {
      collapsed.add(id);
    }
    save(collapsed);
    apply();
  });
  document.addEventListener("lunora:soft-update", apply);
  apply();
})();

// Timeline: the arrows between blocking tickets (LUNORA-141), from the end of one bar to the start of
// the other. The server renders the paths; only the browser knows where the bars ended up.
(() => {
  const BEND = 8;
  const draw = () => {
    const svg = document.querySelector("[data-timeline-links]");
    const table = svg?.parentElement.querySelector("table");
    if (!table) return;
    svg.setAttribute("width", table.offsetWidth);
    svg.setAttribute("height", table.offsetHeight);
    const origin = svg.getBoundingClientRect();
    const boxOf = (id) => svg.parentElement.querySelector(`[data-timeline-node="${id}"]`)?.getBoundingClientRect();
    svg.querySelectorAll("[data-from]").forEach((path) => {
      const from = boxOf(path.dataset.from);
      const to = boxOf(path.dataset.to);
      // A row inside a collapsed epic has no box: no arrow.
      if (!from?.width || !to?.width) {
        path.removeAttribute("d");
        return;
      }
      const x1 = from.right - origin.left;
      const y1 = from.top + from.height / 2 - origin.top;
      const x2 = to.left - origin.left;
      const y2 = to.top + to.height / 2 - origin.top;
      if (x2 - x1 >= 2 * BEND) {
        path.setAttribute("d", `M${x1} ${y1}H${x1 + BEND}V${y2}H${x2}`);
        return;
      }
      // The successor starts too early to go straight there: pass between the rows.
      const gap = y2 + (y2 > y1 ? -1 : 1) * (to.height / 2 + BEND);
      path.setAttribute("d", `M${x1} ${y1}H${x1 + BEND}V${gap}H${x2 - BEND}V${y2}H${x2}`);
    });
  };
  // Collapsing an epic, resizing the window and late fonts all change the table's size.
  const observer = new ResizeObserver(draw);
  const watch = () => {
    observer.disconnect();
    const table = document.querySelector("[data-timeline-links]")?.parentElement.querySelector("table");
    if (table) observer.observe(table);
  };
  document.addEventListener("lunora:soft-update", watch);
  document.addEventListener("lunora:soft-page", watch);
  document.addEventListener("pointermove", (event) => {
    if (event.target.closest?.(".timeline-bar.is-dragging")) draw();
  });
  watch();
})();

// Board drag auto-scroll (LUNORA-71): scroll inner column lists or the board container when
// dragging a card near the top or bottom edge.
(() => {
  const EDGE = 48;
  const STEP = 14;
  document.addEventListener("dragover", (event) => {
    const scroller =
      event.target.closest?.(".ticket-column > .ticket-cards") || event.target.closest?.(".ticket-board-scroll");
    if (!scroller || scroller.scrollHeight <= scroller.clientHeight) return;
    const rect = scroller.getBoundingClientRect();
    if (event.clientY < rect.top + EDGE) {
      scroller.scrollTop -= STEP;
    } else if (event.clientY > rect.bottom - EDGE) {
      scroller.scrollTop += STEP;
    }
  });
})();

// Sidebar: remember collapsed Projects section + Starred flyout search/close (LUNORA-72).
(() => {
  const storageKey = "lunora-sidebar-projects-open";
  const applyProjects = () => {
    const details = document.querySelector("[data-sidebar-projects]");
    if (!details) return;
    try {
      const saved = localStorage.getItem(storageKey);
      if (saved === "0") details.open = false;
      else if (saved === "1") details.open = true;
    } catch {
      // Ignore storage errors.
    }
  };
  document.addEventListener(
    "toggle",
    (event) => {
      const details = event.target;
      if (!details?.matches?.("[data-sidebar-projects]")) return;
      try {
        localStorage.setItem(storageKey, details.open ? "1" : "0");
      } catch {
        // Ignore storage errors.
      }
    },
    true,
  );
  document.addEventListener("click", (event) => {
    const closeBtn = event.target.closest?.("[data-starred-close]");
    if (!closeBtn) return;
    const menu = closeBtn.closest("details");
    if (menu) {
      menu.open = false;
      menu.querySelector("summary")?.focus();
    }
  });
  document.addEventListener("input", (event) => {
    const field = event.target;
    if (!field?.matches?.("[data-starred-search]")) return;
    const menu = field.closest(".tickets-starred-popover");
    if (!menu) return;
    const words = field.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    menu.querySelectorAll("[data-starred-item]").forEach((item) => {
      const text = item.dataset.searchText || "";
      const match = words.every((word) => text.includes(word));
      item.hidden = !match;
      if (match) shown += 1;
    });
    const empty = menu.querySelector("[data-starred-empty]");
    if (empty) empty.hidden = shown > 0;
  });
  document.addEventListener("lunora:soft-update", applyProjects);
  applyProjects();
})();

// Inline edit for ticket title and description on /browse/<key>/ (LUNORA-73).
(() => {
  const autogrow = (textarea) => {
    textarea.style.height = "auto";
    textarea.style.height = `${textarea.scrollHeight}px`;
  };

  const openEditor = (wrapper) => {
    const trigger = wrapper.querySelector("[data-inline-trigger]");
    const form = wrapper.querySelector("[data-inline-form]");
    const input = wrapper.querySelector("[data-inline-input]");
    if (!trigger || !form || !input) return;
    wrapper.setAttribute("data-refresh-paused", "");
    trigger.hidden = true;
    form.hidden = false;
    autogrow(input);
    input.focus();
    const len = input.value.length;
    input.setSelectionRange(len, len);
  };

  const closeEditor = (wrapper, { restoreFocus = true } = {}) => {
    const trigger = wrapper.querySelector("[data-inline-trigger]");
    const form = wrapper.querySelector("[data-inline-form]");
    const input = wrapper.querySelector("[data-inline-input]");
    if (!trigger || !form || !input) return;
    input.value = input.defaultValue;
    form.hidden = true;
    trigger.hidden = false;
    wrapper.removeAttribute("data-refresh-paused");
    if (restoreFocus) trigger.focus();
  };

  const commitOrClose = (wrapper) => {
    const form = wrapper.querySelector("[data-inline-form]");
    const input = wrapper.querySelector("[data-inline-input]");
    if (!form || !input || form.hidden) return;
    const isTitle = wrapper.dataset.inlineEdit === "title";
    const value = isTitle ? input.value.trim() : input.value;
    if ((isTitle && !value) || value === input.defaultValue) {
      closeEditor(wrapper, { restoreFocus: false });
      return;
    }
    if (isTitle) input.value = value;
    wrapper.removeAttribute("data-refresh-paused");
    form.requestSubmit();
  };

  document.addEventListener("click", (event) => {
    const cancelBtn = event.target.closest?.("[data-inline-cancel]");
    if (cancelBtn) {
      const wrapper = cancelBtn.closest("[data-inline-edit]");
      if (wrapper) closeEditor(wrapper);
      return;
    }
    const trigger = event.target.closest?.("[data-inline-trigger]");
    if (!trigger) return;
    // Clicking a link inside the rendered description navigates instead of opening edit mode, and a
    // code block's buttons (LUNORA-112) do their own thing.
    if (event.target.closest?.("a, button")) return;
    const wrapper = trigger.closest("[data-inline-edit]");
    if (wrapper) openEditor(wrapper);
  });

  document.addEventListener("keydown", (event) => {
    // Only on the trigger itself: Enter on a link or button inside the description stays theirs.
    const trigger = event.target.matches?.("[data-inline-trigger]") ? event.target : null;
    if (trigger && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      const wrapper = trigger.closest("[data-inline-edit]");
      if (wrapper) openEditor(wrapper);
      return;
    }
    const input = event.target.closest?.("[data-inline-input]");
    if (!input) return;
    const wrapper = input.closest("[data-inline-edit]");
    if (!wrapper) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeEditor(wrapper);
      return;
    }
    if (wrapper.dataset.inlineEdit === "title" && event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      commitOrClose(wrapper);
      return;
    }
    if (wrapper.dataset.inlineEdit === "description" && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      commitOrClose(wrapper);
    }
  });

  document.addEventListener("input", (event) => {
    const input = event.target.closest?.("[data-inline-input]");
    if (input) autogrow(input);
  });

  document.addEventListener("focusout", (event) => {
    const input = event.target.closest?.("[data-inline-input]");
    if (!input) return;
    const wrapper = input.closest("[data-inline-edit]");
    if (!wrapper || wrapper.dataset.inlineEdit !== "title") return;
    commitOrClose(wrapper);
  });
})();

// Ticket image attachment lightbox (LUNORA-74): modal <dialog> with keyboard/swipe navigation.
// Zoom (LUNORA-81): the image keeps its fitted layout size and is scaled and moved with a
// transform. Scale 1 is "fitted"; the level shown is relative to the image's own pixels. Buttons,
// +/−/0/1 keys, the wheel (with or without Ctrl, which is also a trackpad pinch), a two-finger
// pinch and a double-click zoom around a point; dragging pans. Every image change resets it.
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

  const dialog = () => document.getElementById("ticket-lightbox");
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
      // Ctrl+wheel is also what a trackpad pinch sends, in much smaller steps.
      const delta = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
      const factor = Math.exp(-delta * (event.ctrlKey ? 0.01 : 0.002));
      zoomTo(view.scale * factor, { x: event.clientX, y: event.clientY });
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
      if (event.target?.id !== "ticket-lightbox") return;
      resetZoom();
      if (opener?.isConnected) opener.focus();
    },
    true,
  );
})();

// Custom ARIA combobox for ticket linking on /browse/<key>/ (LUNORA-75).
(() => {
  const norm = (value) =>
    (value || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase();

  const visibleOptions = (box) => [...box.querySelectorAll("[data-link-option]")].filter((opt) => !opt.hidden);

  const setActive = (box, option) => {
    const input = box.querySelector("[data-link-combobox-input]");
    box.querySelectorAll("[data-link-option]").forEach((opt) => {
      opt.setAttribute("aria-selected", opt === option ? "true" : "false");
    });
    if (input) {
      if (option) {
        input.setAttribute("aria-activedescendant", option.id);
        option.scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }
  };

  const openBox = (box) => {
    const input = box.querySelector("[data-link-combobox-input]");
    const list = box.querySelector("[data-link-listbox]");
    if (!input || !list) return;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    box.setAttribute("data-refresh-paused", "");
  };

  const closeBox = (box) => {
    const input = box.querySelector("[data-link-combobox-input]");
    const list = box.querySelector("[data-link-listbox]");
    if (!input || !list) return;
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    box.removeAttribute("data-refresh-paused");
    setActive(box, null);
  };

  const filterBox = (box) => {
    const input = box.querySelector("[data-link-combobox-input]");
    if (!input) return;
    const words = norm(input.value).split(/\s+/).filter(Boolean);
    let shown = 0;
    box.querySelectorAll("[data-link-option]").forEach((opt) => {
      const hay = norm(opt.dataset.searchText);
      const match = words.every((word) => hay.includes(word));
      opt.hidden = !match;
      if (match) shown += 1;
    });
    const empty = box.querySelector("[data-link-empty]");
    if (empty) empty.hidden = shown > 0 || box.dataset.linkLoaded === "loading";
    const current = box.querySelector('[data-link-option][aria-selected="true"]');
    if (current && current.hidden) setActive(box, null);
  };

  const pickOption = (box, option) => {
    const input = box.querySelector("[data-link-combobox-input]");
    if (!input || !option) return;
    input.value = option.dataset.linkOption || "";
    closeBox(box);
    input.focus();
  };

  // The options come from the server on first use, not with every page load (LUNORA-162).
  const loadOptions = (box) => {
    const source = box.dataset.linkSource;
    if (!source || box.dataset.linkLoaded) return;
    box.dataset.linkLoaded = "loading";
    const list = box.querySelector("[data-link-listbox]");
    list?.setAttribute("aria-busy", "true");
    fetch(source, { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then((response) => (response.ok ? response.text() : Promise.reject(response)))
      .then((html) => {
        if (!box.isConnected || !list) return;
        const empty = list.querySelector("[data-link-empty]");
        const template = document.createElement("template");
        template.innerHTML = html;
        list.insertBefore(template.content, empty);
        box.dataset.linkLoaded = "1";
        filterBox(box);
      })
      .catch(() => {
        delete box.dataset.linkLoaded;
      })
      .finally(() => list?.removeAttribute("aria-busy"));
  };

  document.addEventListener("focusin", (event) => {
    const input = event.target.closest?.("[data-link-combobox-input]");
    if (!input) return;
    const box = input.closest("[data-link-combobox]");
    if (!box) return;
    loadOptions(box);
    filterBox(box);
    openBox(box);
  });

  document.addEventListener("input", (event) => {
    const input = event.target.closest?.("[data-link-combobox-input]");
    if (!input) return;
    const box = input.closest("[data-link-combobox]");
    if (!box) return;
    filterBox(box);
    openBox(box);
  });

  document.addEventListener("keydown", (event) => {
    const input = event.target.closest?.("[data-link-combobox-input]");
    if (!input) return;
    const box = input.closest("[data-link-combobox]");
    const list = box?.querySelector("[data-link-listbox]");
    if (!box || !list) return;
    if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      event.stopPropagation();
      closeBox(box);
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) {
        filterBox(box);
        openBox(box);
      }
      const options = visibleOptions(box);
      if (!options.length) return;
      const current = box.querySelector('[data-link-option][aria-selected="true"]');
      const idx = options.indexOf(current);
      const next =
        event.key === "ArrowDown"
          ? options[(idx + 1) % options.length]
          : options[(idx <= 0 ? options.length : idx) - 1];
      setActive(box, next);
      return;
    }
    if (event.key === "Enter" && !list.hidden) {
      const current = box.querySelector('[data-link-option][aria-selected="true"]');
      if (current) {
        event.preventDefault();
        pickOption(box, current);
      }
    }
  });

  document.addEventListener("mousedown", (event) => {
    const option = event.target.closest?.("[data-link-option]");
    if (option) {
      event.preventDefault();
      const box = option.closest("[data-link-combobox]");
      if (box) pickOption(box, option);
    }
  });

  document.addEventListener("click", (event) => {
    document.querySelectorAll("[data-link-combobox]").forEach((box) => {
      if (!box.contains(event.target)) closeBox(box);
    });
  });
})();

// LUNORA-79: on desktop the board fills the viewport (LUNORA-71). Its height is measured with the
// backlog drawer and burndown collapsed and pinned, so opening or closing either one only grows or
// shrinks the page below/above the board instead of resizing the columns.
(() => {
  const desktop = window.matchMedia("(min-width: 901px)");

  function pinBoardHeight() {
    const shell = document.querySelector(".tickets-shell.is-board-viewport");
    if (!shell) return;
    const scroll = shell.querySelector(".ticket-board-scroll");
    if (!scroll || !desktop.matches) {
      shell.classList.remove("is-board-pinned");
      return;
    }
    // Collapsing the drawer for the measurement shortens the page for a moment; with a long backlog
    // (LUNORA-93) the browser would scroll up to fit, so the position is put back afterwards.
    const pageScroll = window.scrollY;
    shell.classList.remove("is-board-pinned");
    shell.classList.add("is-board-measuring");
    const shellHeight = shell.getBoundingClientRect().height;
    const scrollHeight = scroll.getBoundingClientRect().height;
    shell.classList.remove("is-board-measuring");
    shell.style.setProperty("--board-shell-height", `${Math.round(shellHeight)}px`);
    shell.style.setProperty("--board-scroll-height", `${Math.round(scrollHeight)}px`);
    shell.classList.add("is-board-pinned");
    if (window.scrollY !== pageScroll) window.scrollTo({ top: pageScroll, behavior: "instant" });
  }

  // Whatever sits above or below the board can still change size after the first measurement
  // (late stylesheet, fonts, wrapping chips, a re-rendered region), so every sibling is observed.
  const observer = "ResizeObserver" in window ? new ResizeObserver(() => pinBoardHeight()) : null;

  function observeSiblings() {
    if (!observer) return;
    observer.disconnect();
    const main = document.querySelector(".tickets-shell.is-board-viewport > .tickets-main");
    if (!main) return;
    for (const child of main.children) {
      if (!child.matches(".ticket-board-scroll")) observer.observe(child);
    }
  }

  pinBoardHeight();
  observeSiblings();
  desktop.addEventListener("change", pinBoardHeight);
  window.addEventListener("resize", pinBoardHeight);
  document.addEventListener("lunora:soft-update", () => {
    pinBoardHeight();
    observeSiblings();
  });
})();

// The projects dropdown on phones (LUNORA-94) closes on a tap outside it and on Escape.
(() => {
  const openMenus = () => document.querySelectorAll("[data-scope-menu][open]");
  document.addEventListener("click", (event) => {
    openMenus().forEach((menu) => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    openMenus().forEach((menu) => {
      menu.open = false;
      menu.querySelector("summary")?.focus();
    });
  });
})();

// Markdown editor for descriptions and comments (LUNORA-112): every [data-markdown-field] around a
// textarea gets a toolbar (heading, bold, italic, code, code block, link, lists, quote, table),
// Ctrl/Cmd+B/I/E/K, Tab/Shift+Tab indenting inside a ``` block, and "Schreiben / Vorschau", the
// preview rendered by the server (data-preview-url) with the same renderer as the saved text.
// Rendered code blocks (.md-code) get "Umbrechen" and "Kopieren" buttons.
(() => {
  const TOOLS = [
    { id: "heading", icon: "fa-heading", label: "Überschrift" },
    { id: "bold", icon: "fa-bold", label: "Fett", key: "b" },
    { id: "italic", icon: "fa-italic", label: "Kursiv", key: "i" },
    { id: "code", icon: "fa-code", label: "Code", key: "e" },
    { id: "codeblock", icon: "fa-file-code", label: "Codeblock" },
    { id: "link", icon: "fa-link", label: "Link", key: "k" },
    { id: "list", icon: "fa-list-ul", label: "Liste" },
    { id: "checklist", icon: "fa-list-check", label: "Checkliste" },
    { id: "quote", icon: "fa-quote-right", label: "Zitat" },
    { id: "table", icon: "fa-table", label: "Tabelle einfügen" },
  ];
  const SHORTCUTS = Object.fromEntries(TOOLS.filter((tool) => tool.key).map((tool) => [tool.key, tool.id]));
  const INDENT = "    ";
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || "");

  const fieldOf = (node) => node?.closest?.("[data-markdown-field]");
  const textareaOf = (field) => field.querySelector("textarea");

  // Replace start..end with text, keeping the browser's undo history where it can.
  function insert(textarea, start, end, text, selectStart, selectEnd) {
    textarea.focus();
    textarea.setSelectionRange(start, end);
    let done;
    try {
      done = document.execCommand("insertText", false, text);
    } catch {
      done = false;
    }
    if (!done) {
      textarea.setRangeText(text, start, end, "end");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    }
    textarea.setSelectionRange(start + selectStart, start + selectEnd);
  }

  function wrap(textarea, before, after, placeholder) {
    const { selectionStart: start, selectionEnd: end, value } = textarea;
    const selected = value.slice(start, end);
    if (
      selected &&
      value.slice(start - before.length, start) === before &&
      value.slice(end, end + after.length) === after
    ) {
      // Already wrapped: unwrap.
      insert(textarea, start - before.length, end + after.length, selected, 0, selected.length);
      return;
    }
    const inner = selected || placeholder;
    insert(textarea, start, end, before + inner + after, before.length, before.length + inner.length);
  }

  // Put a prefix in front of every selected line, or take it off when all lines have it.
  function prefixLines(textarea, prefix, pattern) {
    const { value } = textarea;
    const start = value.lastIndexOf("\n", textarea.selectionStart - 1) + 1;
    let end = value.indexOf("\n", textarea.selectionEnd);
    if (end === -1) end = value.length;
    const lines = value.slice(start, end).split("\n");
    const all = lines.every((line) => pattern.test(line));
    const changed = lines.map((line) => (all ? line.replace(pattern, "") : prefix + line)).join("\n");
    insert(textarea, start, end, changed, changed.length, changed.length);
  }

  function blockInsert(textarea, block, selectFrom, selectTo) {
    const { selectionStart: start, selectionEnd: end, value } = textarea;
    const lead = start > 0 && value[start - 1] !== "\n" ? "\n" : "";
    const tail = end < value.length && value[end] !== "\n" ? "\n" : "";
    insert(textarea, start, end, lead + block + tail, lead.length + selectFrom, lead.length + selectTo);
  }

  function apply(textarea, tool) {
    const selected = textarea.value.slice(textarea.selectionStart, textarea.selectionEnd);
    switch (tool) {
      case "heading":
        prefixLines(textarea, "## ", /^#{1,4}\s+/);
        break;
      case "bold":
        wrap(textarea, "**", "**", "fett");
        break;
      case "italic":
        wrap(textarea, "_", "_", "kursiv");
        break;
      case "code":
        wrap(textarea, "`", "`", "code");
        break;
      case "codeblock": {
        const body = selected || "";
        // The cursor lands after the opening fence, ready for the language (```python).
        blockInsert(textarea, "```\n" + body + "\n```", 3, 3);
        break;
      }
      case "link": {
        const label = selected || "Linktext";
        const text = `[${label}](https://)`;
        insert(textarea, textarea.selectionStart, textarea.selectionEnd, text, label.length + 3, text.length - 1);
        break;
      }
      case "list":
        prefixLines(textarea, "- ", /^\s*[-*+]\s+(?!\[[ xX]\])/);
        break;
      case "checklist":
        prefixLines(textarea, "- [ ] ", /^\s*[-*+]\s+\[[ xX]\]\s+/);
        break;
      case "quote":
        prefixLines(textarea, "> ", /^\s*>\s?/);
        break;
      case "table": {
        const block = "| Spalte 1 | Spalte 2 |\n| --- | --- |\n|  |  |";
        blockInsert(textarea, block, 2, 10);
        break;
      }
      default:
    }
  }

  // Inside a fenced block when an odd number of ``` lines stand before the cursor's line.
  function inCodeBlock(textarea) {
    const before = textarea.value.slice(0, textarea.value.lastIndexOf("\n", textarea.selectionStart - 1) + 1);
    return (before.match(/^\s*```/gm) || []).length % 2 === 1;
  }

  function indent(textarea, outdent) {
    const { value, selectionStart, selectionEnd } = textarea;
    if (!outdent && selectionStart === selectionEnd) {
      insert(textarea, selectionStart, selectionEnd, INDENT, INDENT.length, INDENT.length);
      return;
    }
    const start = value.lastIndexOf("\n", selectionStart - 1) + 1;
    let end = value.indexOf("\n", selectionEnd);
    if (end === -1) end = value.length;
    const lines = value.slice(start, end).split("\n");
    const changed = lines
      .map((line) => (outdent ? line.replace(new RegExp(`^ {1,${INDENT.length}}|^\\t`), "") : INDENT + line))
      .join("\n");
    insert(textarea, start, end, changed, 0, changed.length);
  }

  const csrfToken = (field) =>
    field.closest("form")?.querySelector("input[name=csrfmiddlewaretoken]")?.value ||
    document.querySelector('meta[name="csrf-token"]')?.content ||
    "";

  function setMode(field, preview) {
    const textarea = textareaOf(field);
    const panel = field.querySelector("[data-md-preview]");
    if (!textarea || !panel) return;
    field.querySelectorAll("[data-md-mode]").forEach((button) => {
      button.setAttribute("aria-pressed", String((button.dataset.mdMode === "preview") === preview));
    });
    field.querySelectorAll("[data-md-tool]").forEach((button) => {
      button.disabled = preview;
    });
    textarea.hidden = preview;
    panel.hidden = !preview;
    field.classList.toggle("is-previewing", preview);
    if (!preview) return;
    if (!textarea.value.trim()) {
      panel.innerHTML = '<p class="ticket-muted">Nichts zum Anzeigen.</p>';
      return;
    }
    panel.setAttribute("aria-busy", "true");
    const body = new FormData();
    body.append("text", textarea.value);
    fetch(field.dataset.previewUrl, {
      method: "POST",
      body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrfToken(field), Accept: "application/json" },
    })
      .then((answer) => (answer.ok ? answer.json() : Promise.reject(answer)))
      .then((data) => {
        if (!field.classList.contains("is-previewing")) return;
        // Server-rendered by ticket_markdown.py: every text escaped, only safe URLs linked.
        panel.innerHTML = data.html || '<p class="ticket-muted">Nichts zum Anzeigen.</p>';
        enhanceCode(panel);
      })
      .catch(() => {
        panel.innerHTML = '<p class="ticket-muted">Die Vorschau ließ sich nicht laden.</p>';
      })
      .finally(() => panel.removeAttribute("aria-busy"));
  }

  function button(className, html, attrs) {
    const node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.innerHTML = html;
    Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, value));
    return node;
  }

  function setUp(field) {
    if (field.dataset.mdReady) return;
    const textarea = textareaOf(field);
    if (!textarea) return;
    field.dataset.mdReady = "1";
    const bar = document.createElement("div");
    bar.className = "md-toolbar";
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Formatierung");
    const modes = document.createElement("div");
    modes.className = "md-modes";
    modes.append(
      button("md-mode", "Schreiben", { "data-md-mode": "write", "aria-pressed": "true" }),
      button("md-mode", "Vorschau", { "data-md-mode": "preview", "aria-pressed": "false" }),
    );
    const tools = document.createElement("div");
    tools.className = "md-tools";
    TOOLS.forEach((tool) => {
      const shortcut = tool.key ? ` (${isMac ? "⌘" : "Strg+"}${tool.key.toUpperCase()})` : "";
      tools.append(
        button("md-tool", `<i class="fa-solid ${tool.icon}" aria-hidden="true"></i>`, {
          "data-md-tool": tool.id,
          "aria-label": tool.label,
          title: tool.label + shortcut,
        }),
      );
    });
    bar.append(modes, tools);
    const panel = document.createElement("div");
    panel.className = "md-preview ticket-markdown";
    panel.hidden = true;
    panel.setAttribute("data-md-preview", "");
    panel.setAttribute("aria-live", "polite");
    field.prepend(bar);
    field.append(panel);
  }

  function enhanceCode(root) {
    root.querySelectorAll(".md-code").forEach((block) => {
      const head = block.querySelector(".md-code-head");
      if (!head || head.querySelector("[data-md-copy]")) return;
      const actions = document.createElement("span");
      actions.className = "md-code-actions";
      actions.append(
        button("md-code-button", '<i class="fa-solid fa-arrow-turn-down" aria-hidden="true"></i>', {
          "data-md-wrap": "",
          "aria-pressed": "false",
          "aria-label": "Lange Zeilen umbrechen",
          title: "Zeilen umbrechen",
        }),
        button("md-code-button", '<i class="fa-regular fa-copy" aria-hidden="true"></i><span>Kopieren</span>', {
          "data-md-copy": "",
          "aria-label": "Code kopieren",
        }),
      );
      head.append(actions);
    });
  }

  function setUpAll(root = document) {
    root.querySelectorAll("[data-markdown-field]").forEach(setUp);
    enhanceCode(root);
  }

  document.addEventListener("click", (event) => {
    const copy = event.target.closest?.("[data-md-copy]");
    if (copy) {
      event.preventDefault();
      event.stopPropagation();
      const code = copy.closest(".md-code")?.querySelector("pre code")?.textContent || "";
      const label = copy.querySelector("span");
      navigator.clipboard?.writeText(code).then(
        () => {
          if (label) label.textContent = "Kopiert";
          setTimeout(() => {
            if (label) label.textContent = "Kopieren";
          }, 1600);
        },
        () => {},
      );
      return;
    }
    const wrapButton = event.target.closest?.("[data-md-wrap]");
    if (wrapButton) {
      event.preventDefault();
      event.stopPropagation();
      const block = wrapButton.closest(".md-code");
      const wrapped = !block.classList.contains("is-wrapped");
      block.classList.toggle("is-wrapped", wrapped);
      wrapButton.setAttribute("aria-pressed", String(wrapped));
      return;
    }
    const field = fieldOf(event.target);
    if (!field) {
      // Cancelling the inline description editor also leaves its preview.
      const cancel = event.target.closest?.("[data-inline-cancel]");
      const inlineField = cancel?.closest("[data-inline-edit]")?.querySelector("[data-markdown-field]");
      if (inlineField) setMode(inlineField, false);
      return;
    }
    const mode = event.target.closest("[data-md-mode]");
    if (mode) {
      setMode(field, mode.dataset.mdMode === "preview");
      if (mode.dataset.mdMode === "write") textareaOf(field)?.focus();
      return;
    }
    const tool = event.target.closest("[data-md-tool]");
    if (tool && !tool.disabled) apply(textareaOf(field), tool.dataset.mdTool);
  });

  document.addEventListener("keydown", (event) => {
    const textarea = event.target;
    if (textarea?.tagName !== "TEXTAREA" || !fieldOf(textarea)) return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      const tool = SHORTCUTS[event.key.toLowerCase()];
      if (tool) {
        event.preventDefault();
        apply(textarea, tool);
      }
      return;
    }
    // Tab indents inside a code block only; elsewhere it keeps moving the focus.
    if (event.key === "Tab" && !event.ctrlKey && !event.metaKey && !event.altKey && inCodeBlock(textarea)) {
      event.preventDefault();
      indent(textarea, event.shiftKey);
    }
  });

  // A form sent from the preview is sent as written; the next render starts in "Schreiben".
  document.addEventListener("submit", (event) => {
    event.target.querySelectorAll?.("[data-markdown-field].is-previewing").forEach((field) => setMode(field, false));
  });

  document.addEventListener("lunora:soft-update", () => setUpAll());
  setUpAll();
})();

// @mention autocomplete for ticket descriptions and comments (LUNORA-96).
(() => {
  const POPUP_ID = "ticket-mention-popup";
  const state = { textarea: null, matches: [], active: 0, start: -1 };

  const getCandidates = () => {
    const el = document.getElementById("ticket-mention-candidates");
    if (!el) return [];
    try {
      const parsed = JSON.parse(el.textContent || "[]");
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  };

  const getPopup = () => {
    let popup = document.getElementById(POPUP_ID);
    if (!popup) {
      popup = document.createElement("div");
      popup.id = POPUP_ID;
      popup.className = "ticket-mention-popup";
      popup.setAttribute("role", "listbox");
      popup.setAttribute("aria-label", "Personen erwähnen");
      popup.hidden = true;
      document.body.appendChild(popup);
    }
    return popup;
  };

  const hide = () => {
    const popup = document.getElementById(POPUP_ID);
    if (popup) {
      popup.hidden = true;
      popup.replaceChildren();
    }
    if (state.textarea) {
      state.textarea.setAttribute("aria-expanded", "false");
      state.textarea.removeAttribute("aria-activedescendant");
    }
    state.textarea = null;
    state.matches = [];
    state.active = 0;
    state.start = -1;
  };

  const positionPopup = (popup, textarea) => {
    const rect = textarea.getBoundingClientRect();
    const width = Math.min(320, Math.max(220, rect.width));
    popup.style.width = `${width}px`;
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
    const spaceBelow = window.innerHeight - rect.bottom;
    popup.style.left = `${left}px`;
    if (spaceBelow < 220 && rect.top > 220) {
      popup.style.top = "";
      popup.style.bottom = `${window.innerHeight - rect.top + 6}px`;
    } else {
      popup.style.bottom = "";
      popup.style.top = `${rect.bottom + 6}px`;
    }
  };

  const render = () => {
    if (!state.textarea || !state.matches.length) {
      hide();
      return;
    }
    const popup = getPopup();
    popup.replaceChildren(
      ...state.matches.map((candidate, index) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.id = `ticket-mention-opt-${index}`;
        btn.className = "ticket-mention-option";
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", String(index === state.active));
        btn.dataset.mentionIndex = String(index);

        const avatar = document.createElement("span");
        avatar.className = "ticket-avatar";
        avatar.setAttribute("aria-hidden", "true");
        if (candidate.avatar_url) {
          const img = document.createElement("img");
          img.src = candidate.avatar_url;
          img.alt = "";
          avatar.appendChild(img);
        } else {
          avatar.textContent = candidate.initials || "?";
        }
        const meta = document.createElement("span");
        meta.className = "ticket-mention-option-meta";
        const name = document.createElement("strong");
        name.textContent = candidate.name || candidate.username;
        const handle = document.createElement("small");
        handle.textContent = `@${candidate.username}`;
        meta.append(name, handle);
        btn.append(avatar, meta);
        return btn;
      }),
    );
    positionPopup(popup, state.textarea);
    popup.hidden = false;
    state.textarea.setAttribute("aria-controls", POPUP_ID);
    state.textarea.setAttribute("aria-expanded", "true");
    state.textarea.setAttribute("aria-activedescendant", `ticket-mention-opt-${state.active}`);
  };

  const update = (textarea) => {
    const candidates = getCandidates();
    if (!candidates.length) {
      hide();
      return;
    }
    const pos = textarea.selectionStart ?? textarea.value.length;
    const before = textarea.value.slice(0, pos);
    const match = before.match(/(^|[^\p{L}\p{N}_.-])@([A-Za-z0-9_.-]{0,40})$/u);
    if (!match) {
      hide();
      return;
    }
    const query = match[2].toLocaleLowerCase();
    const matches = candidates.filter(
      (candidate) =>
        (candidate.username || "").toLocaleLowerCase().includes(query) ||
        (candidate.name || "").toLocaleLowerCase().includes(query),
    );
    if (!matches.length) {
      hide();
      return;
    }
    state.textarea = textarea;
    state.matches = matches.slice(0, 8);
    state.active = 0;
    state.start = before.length - match[2].length - 1;
    render();
  };

  const insert = (index) => {
    const textarea = state.textarea;
    const candidate = state.matches[index];
    if (!textarea || !candidate || state.start < 0) return;
    const pos = textarea.selectionStart ?? textarea.value.length;
    const inserted = `@${candidate.username} `;
    textarea.value = textarea.value.slice(0, state.start) + inserted + textarea.value.slice(pos);
    const caret = state.start + inserted.length;
    textarea.setSelectionRange(caret, caret);
    hide();
    textarea.focus();
  };

  document.addEventListener("input", (event) => {
    if (event.target.matches?.("textarea[data-ticket-mentions]")) {
      update(event.target);
    }
  });

  document.addEventListener(
    "keydown",
    (event) => {
      if (!state.matches.length || event.target !== state.textarea) return;
      const count = state.matches.length;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        state.active = (state.active + (event.key === "ArrowDown" ? 1 : count - 1)) % count;
        render();
        return;
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        event.stopPropagation();
        insert(state.active);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        hide();
      }
    },
    true,
  );

  document.addEventListener("mousedown", (event) => {
    const option = event.target.closest?.(".ticket-mention-option[data-mention-index]");
    if (!option) return;
    event.preventDefault();
    insert(Number(option.dataset.mentionIndex));
  });

  document.addEventListener("click", (event) => {
    if (!state.textarea) return;
    const popup = document.getElementById(POPUP_ID);
    if (event.target !== state.textarea && (!popup || !popup.contains(event.target))) {
      hide();
    }
  });

  document.addEventListener("lunora:soft-update", hide);
})();

/* Interactive Markdown checklist toggling in ticket descriptions (LUNORA-133). */
(() => {
  const applyCheckState = (btn, checked) => {
    btn.classList.toggle("is-checked", checked);
    btn.setAttribute("aria-pressed", checked ? "true" : "false");
    btn.setAttribute("aria-label", checked ? "Abhaken rückgängig machen" : "Als erledigt abhaken");
    btn.innerHTML = checked ? '<i class="fa-solid fa-check" aria-hidden="true"></i>' : "";
    const row = btn.closest("li.md-check");
    if (row) row.classList.toggle("is-checked", checked);
  };

  const updateProgress = (section, done, total) => {
    const count = section.querySelector("[data-checklist-count]");
    if (count) count.textContent = `${done} von ${total}`;
    const bar = section.querySelector("[data-checklist-progress]");
    if (bar) {
      bar.value = done;
      bar.max = total;
    }
  };

  document.addEventListener("click", async (event) => {
    const btn = event.target.closest?.(".md-checkbox-btn[data-check-index]");
    if (!btn || btn.disabled) return;
    const section = btn.closest("[data-checklist-url]");
    const url = section?.dataset.checklistUrl;
    if (!url) return;
    event.preventDefault();
    event.stopPropagation();

    const index = Number(btn.dataset.checkIndex);
    if (!Number.isInteger(index) || index < 0) return;

    const wasChecked = btn.getAttribute("aria-pressed") === "true";
    const nextChecked = !wasChecked;
    const csrf =
      section.querySelector('input[name="csrfmiddlewaretoken"]')?.value ||
      document.querySelector('input[name="csrfmiddlewaretoken"]')?.value ||
      "";

    const buttons = [...section.querySelectorAll(".md-checkbox-btn[data-check-index]")];
    const prevDone = buttons.filter((b) => b.getAttribute("aria-pressed") === "true").length;
    const total = buttons.length;

    btn.disabled = true;
    applyCheckState(btn, nextChecked);
    updateProgress(section, prevDone + (nextChecked ? 1 : -1), total);

    try {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrf,
          "X-Requested-With": "XMLHttpRequest",
        },
        credentials: "same-origin",
        body: JSON.stringify({ index, checked: nextChecked }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (!data.ok) throw new Error("Toggle failed");
      applyCheckState(btn, Boolean(data.checked));
      updateProgress(section, data.done, data.total);
      const textarea = section.querySelector('textarea[name="description"]');
      if (textarea && typeof data.description === "string") {
        textarea.value = data.description;
        textarea.defaultValue = data.description;
      }
    } catch {
      applyCheckState(btn, wasChecked);
      updateProgress(section, prevDone, total);
    } finally {
      btn.disabled = false;
    }
  });

  // Live toggle for ticket comment emoji reactions (LUNORA-118).
  const renderCommentReactions = (container, reactions, reactUrl, csrfToken) => {
    const list = container.querySelector("[data-reaction-list]");
    if (!list) return;
    list.replaceChildren(
      ...reactions.map((item) => {
        const form = document.createElement("form");
        form.className = "ticket-reaction-form";
        form.method = "post";
        form.action = reactUrl;
        form.dataset.noSoft = "";

        const csrfInput = document.createElement("input");
        csrfInput.type = "hidden";
        csrfInput.name = "csrfmiddlewaretoken";
        csrfInput.value = csrfToken;

        const emojiInput = document.createElement("input");
        emojiInput.type = "hidden";
        emojiInput.name = "emoji";
        emojiInput.value = item.emoji;

        const btn = document.createElement("button");
        btn.className = `ticket-reaction-chip${item.reacted ? " is-active" : ""}`;
        btn.type = "submit";
        btn.title = item.names || "";
        btn.setAttribute("aria-label", `${item.emoji} (${item.count}): ${item.names || ""}`);
        btn.setAttribute("aria-pressed", item.reacted ? "true" : "false");

        const emojiSpan = document.createElement("span");
        emojiSpan.textContent = item.emoji;
        const countSmall = document.createElement("small");
        countSmall.textContent = String(item.count);
        btn.append(emojiSpan, countSmall);
        form.append(csrfInput, emojiInput, btn);
        return form;
      }),
    );
  };

  document.addEventListener(
    "submit",
    async (event) => {
      const form = event.target.closest(".ticket-reaction-form");
      if (!form) return;
      const container = form.closest("[data-comment-reactions]");
      if (!container) return;
      event.preventDefault();
      event.stopPropagation();

      if (form.dataset.busy === "1") return;
      form.dataset.busy = "1";

      const reactUrl = container.dataset.reactUrl || form.action;
      const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
      const csrfToken = csrfInput ? csrfInput.value : "";
      const picker = form.closest("details.ticket-reaction-picker");
      if (picker) picker.open = false;

      try {
        const response = await fetch(reactUrl, {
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
          renderCommentReactions(container, data.reactions, reactUrl, csrfToken);
        }
      } catch {
        // Fall back silently; next reload or click reconciles.
      } finally {
        delete form.dataset.busy;
      }
    },
    { capture: true },
  );

  // Slide-over ticket detail drawer for Board & Backlog (LUNORA-134).
  const drawerQuery = window.matchMedia("(max-width: 900px)");
  let drawerKey = "";
  let drawerOpener = null;
  let drawerAbort = null;

  function drawerElements() {
    const backdrop = document.querySelector("[data-ticket-drawer]");
    if (!backdrop) return null;
    const panel = backdrop.querySelector(".ticket-drawer");
    const body = backdrop.querySelector("[data-ticket-drawer-body]");
    return { backdrop, panel, body };
  }

  function isBoardOrBacklogPage() {
    return Boolean(document.querySelector("[data-ticket-board], [data-sprint-board]"));
  }

  function cleanReturnUrl() {
    const u = new URL(window.location.href);
    u.searchParams.delete("ticket");
    return u.pathname + u.search;
  }

  function markActiveTicket(key) {
    document.querySelectorAll(".is-drawer-active").forEach((el) => el.classList.remove("is-drawer-active"));
    if (!key) return;
    document
      .querySelectorAll(`[data-ticket-key="${CSS.escape(key)}"]`)
      .forEach((el) => el.classList.add("is-drawer-active"));
  }

  function setTicketQueryParam(key, mode = "push") {
    const u = new URL(window.location.href);
    const current = u.searchParams.get("ticket") || "";
    if ((key || "") === current) return;
    if (key) u.searchParams.set("ticket", key);
    else u.searchParams.delete("ticket");
    const target = u.pathname + u.search + u.hash;
    if (mode === "replace") history.replaceState(history.state, "", target);
    else history.pushState(history.state, "", target);
  }

  async function loadDrawer(key, { preserveScroll = false } = {}) {
    const els = drawerElements();
    if (!els) return;
    drawerAbort?.abort();
    drawerAbort = new AbortController();
    const prevScroll = preserveScroll ? els.body.scrollTop : 0;
    if (!preserveScroll) {
      els.body.innerHTML = '<p class="ticket-drawer-loading">Ticket wird geladen …</p>';
    }
    const returnTo = encodeURIComponent(cleanReturnUrl());
    try {
      const res = await fetch(`/browse/${encodeURIComponent(key)}/drawer/?return_to=${returnTo}`, {
        headers: { "X-Requested-With": "fetch" },
        credentials: "same-origin",
        signal: drawerAbort.signal,
      });
      if (!res.ok) {
        els.body.innerHTML = '<p class="ticket-drawer-error">Ticket konnte nicht geladen werden.</p>';
        return;
      }
      const html = await res.text();
      if (drawerKey !== key) return;
      els.body.innerHTML = html;
      window.YFComponents?.init?.(els.body);
      if (preserveScroll) els.body.scrollTop = prevScroll;
      else els.body.scrollTop = 0;
    } catch (err) {
      if (err?.name === "AbortError") return;
      els.body.innerHTML = '<p class="ticket-drawer-error">Verbindungsfehler beim Laden.</p>';
    }
  }

  function openTicketDrawer(key, { updateUrl = true, opener = null } = {}) {
    const els = drawerElements();
    if (!els || !key) return;
    drawerKey = key;
    if (opener) drawerOpener = opener;
    els.backdrop.hidden = false;
    els.backdrop.setAttribute("data-refresh-paused", "1");
    requestAnimationFrame(() => els.backdrop.classList.add("is-open"));
    markActiveTicket(key);
    if (updateUrl) setTicketQueryParam(key, "push");
    loadDrawer(key);
    els.panel?.focus({ preventScroll: true });
  }

  function closeTicketDrawer({ updateUrl = true, restoreFocus = true } = {}) {
    const els = drawerElements();
    if (!els || els.backdrop.hidden) return;
    drawerAbort?.abort();
    drawerKey = "";
    els.backdrop.classList.remove("is-open");
    els.backdrop.removeAttribute("data-refresh-paused");
    els.backdrop.hidden = true;
    els.body.innerHTML = "";
    markActiveTicket("");
    if (updateUrl) setTicketQueryParam("", "push");
    if (restoreFocus && drawerOpener?.isConnected) {
      drawerOpener.focus({ preventScroll: true });
    }
    drawerOpener = null;
  }

  // Intercept ticket link clicks on Board & Backlog (desktop split-view).
  document.addEventListener(
    "click",
    (event) => {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

      const closeBtn = event.target.closest?.("[data-drawer-close]");
      if (closeBtn) {
        event.preventDefault();
        closeTicketDrawer();
        return;
      }

      const backdrop = event.target.closest?.("[data-ticket-drawer]");
      if (backdrop && event.target === backdrop) {
        closeTicketDrawer();
        return;
      }

      if (drawerQuery.matches || !isBoardOrBacklogPage()) return;
      const link = event.target.closest?.(
        "[data-ticket-card] a.ticket-card-title, [data-ticket-card] a.ticket-card-cover, " +
          "[data-backlog-card] a.board-backlog-title, [data-backlog-card] a.backlog-key-link, " +
          "[data-backlog-row] a.backlog-title, [data-backlog-row] .backlog-key a",
      );
      if (!link) return;
      const holder = link.closest("[data-ticket-key]");
      const key = holder?.dataset.ticketKey;
      if (!key) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      openTicketDrawer(key, { updateUrl: true, opener: link });
    },
    { capture: true },
  );

  // Close on Escape (unless typing inside an active inline editor or a modal dialog is open).
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !drawerKey) return;
    if (document.querySelector("dialog[open]")) return;
    if (event.target?.closest?.("[data-inline-form]:not([hidden])")) return;
    event.preventDefault();
    closeTicketDrawer();
  });

  // Auto-submit selects inside the drawer.
  document.addEventListener("change", (event) => {
    const field = event.target;
    if (!field?.matches?.("[data-submit-on-change]")) return;
    const form = field.closest?.("form[data-drawer-form]");
    if (form) form.requestSubmit();
  });

  // Submit drawer forms via fetch: update Board/Backlog soft regions + refresh drawer in place.
  document.addEventListener(
    "submit",
    async (event) => {
      const form = event.target.closest?.("form[data-drawer-form]");
      if (!form) return;
      const confirmMessage = event.submitter?.dataset?.confirm || form.dataset?.confirm;
      if (confirmMessage && !window.confirm(confirmMessage)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      const body = new FormData(form);
      if (event.submitter?.name) {
        body.set(event.submitter.name, event.submitter.value);
      }
      const openDetails = form.closest("details");
      if (openDetails) openDetails.open = false;
      try {
        const res = await fetch(form.action, {
          method: "POST",
          body,
          headers: { "X-Requested-With": "fetch" },
          credentials: "same-origin",
        });
        if (res.ok) {
          const html = await res.text();
          const doc = new DOMParser().parseFromString(html, "text/html");
          window.lunoraSwapSoftRegions?.(doc);
          if (drawerKey) {
            markActiveTicket(drawerKey);
            await loadDrawer(drawerKey, { preserveScroll: true });
          }
        }
      } catch {
        form.submit();
      }
    },
    { capture: true },
  );

  // Sync drawer state with ?ticket= URL parameter (initial load, Back/Forward, soft page).
  function syncDrawerFromUrl() {
    if (!isBoardOrBacklogPage() || drawerQuery.matches) {
      closeTicketDrawer({ updateUrl: false, restoreFocus: false });
      return;
    }
    const key = (new URLSearchParams(window.location.search).get("ticket") || "").trim();
    if (key && key !== drawerKey) {
      openTicketDrawer(key, { updateUrl: false });
    } else if (!key && drawerKey) {
      closeTicketDrawer({ updateUrl: false, restoreFocus: false });
    } else if (key) {
      markActiveTicket(key);
    }
  }

  window.addEventListener("popstate", syncDrawerFromUrl);
  document.addEventListener("lunora:soft-page", syncDrawerFromUrl);
  document.addEventListener("lunora:soft-update", () => {
    if (drawerKey) markActiveTicket(drawerKey);
  });
  syncDrawerFromUrl();
})();

// Phones fold the filters, the sprint bar and a ticket's details (LUNORA-151). What is open sits on
// <html>, outside every soft region, so it survives their swaps; another page starts folded again.
(() => {
  const root = document.documentElement;
  const open = new Set();
  const sync = () => {
    root.dataset.ticketsOpen = [...open].join(" ");
    document.querySelectorAll("[data-tickets-fold]").forEach((button) => {
      button.setAttribute("aria-expanded", String(open.has(button.dataset.ticketsFold)));
    });
  };
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-tickets-fold]");
    if (!button) return;
    const name = button.dataset.ticketsFold;
    if (!open.delete(name)) open.add(name);
    sync();
  });
  let page = window.location.pathname;
  document.addEventListener("lunora:soft-update", () => {
    if (window.location.pathname !== page) open.clear();
    page = window.location.pathname;
    sync();
  });
})();

// Ticket activity (LUNORA-135): the chosen tab (Alle/Kommentare/Verlauf/Zeit) is remembered, and
// "Zitieren" puts a comment as a Markdown quote into the comment field.
(() => {
  const storageKey = "lunora-ticket-activity";
  const restore = () => {
    if (new URLSearchParams(window.location.search).has("activity")) return;
    let saved;
    try {
      saved = localStorage.getItem(storageKey);
    } catch {
      return;
    }
    const tab = saved && document.querySelector(`#ticket-activity [data-activity-tab="${CSS.escape(saved)}"]`);
    if (tab && tab.getAttribute("aria-current") !== "page") tab.click();
  };
  document.addEventListener("click", (event) => {
    const tab = event.target.closest?.("#ticket-activity [data-activity-tab]");
    if (tab) {
      try {
        localStorage.setItem(storageKey, tab.dataset.activityTab);
      } catch {
        // Private mode: the choice just isn't kept.
      }
      return;
    }
    const quote = event.target.closest?.("[data-comment-quote]");
    if (!quote) return;
    const field = document.querySelector("#ticket-activity [data-comment-new] textarea[name=body]");
    if (!field) return;
    const lines = quote.dataset.commentQuote.split("\n").map((line) => `> ${line}`.trimEnd());
    const text = `> **${quote.dataset.quoteAuthor}:**\n${lines.join("\n")}\n\n`;
    const before = field.value.trimEnd();
    field.value = (before ? `${before}\n\n` : "") + text;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
    field.scrollIntoView({ block: "center", behavior: "smooth" });
  });
  restore();
  document.addEventListener("lunora:soft-page", restore);
})();
