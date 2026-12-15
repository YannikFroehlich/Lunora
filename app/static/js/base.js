const THEME_STORAGE_KEY = "lunora-theme";
const SCROLL_RESTORE_STORAGE_KEY = "lunora-pending-scroll-restore";
const SCROLL_RESTORE_MAX_AGE_MS = 60 * 1000;
const isAuthenticated = document.documentElement.dataset.authenticated === "true";
const themeToggleButton = document.querySelector(".theme-toggle");
const themeToggleIcon = themeToggleButton?.querySelector("i");
const themeChoiceButtons = document.querySelectorAll("[data-theme-choice]");

// The scroll position is kept per path, not per full URL: paging through a view (calendar months
// and weeks via ?year=/?date=, task sorting, filters) is still the same page and shouldn't jump to
// the top.
function getCurrentPageKey() {
  return window.location.pathname;
}

function saveScrollPosition() {
  try {
    sessionStorage.setItem(
      SCROLL_RESTORE_STORAGE_KEY,
      JSON.stringify({
        page: getCurrentPageKey(),
        left: window.scrollX,
        top: window.scrollY,
        savedAt: Date.now(),
      }),
    );
  } catch (_error) {
    // Navigating still works normally if session storage is unavailable.
  }
}

function restoreScrollPosition() {
  let savedPosition = null;

  try {
    const storedValue = sessionStorage.getItem(SCROLL_RESTORE_STORAGE_KEY);
    sessionStorage.removeItem(SCROLL_RESTORE_STORAGE_KEY);
    savedPosition = storedValue ? JSON.parse(storedValue) : null;
  } catch (_error) {
    return;
  }

  const isRecent =
    savedPosition &&
    Number.isFinite(savedPosition.left) &&
    Number.isFinite(savedPosition.top) &&
    Date.now() - savedPosition.savedAt <= SCROLL_RESTORE_MAX_AGE_MS;

  // A #fragment asks for a specific spot (e.g. a settings section), which wins over the old position.
  if (!isRecent || savedPosition.page !== getCurrentPageKey() || window.location.hash) {
    return;
  }

  const applyScroll = () => {
    window.scrollTo({
      left: savedPosition.left,
      top: savedPosition.top,
      behavior: "auto",
    });
  };

  // The script runs at the end of <body>, so the DOM is already parsed and
  // laid out - but pages with images/fonts can still grow after that, so the
  // scroll is re-applied once everything has finished loading. This avoids
  // requestAnimationFrame, which browsers throttle or never fire for
  // background/non-composited tabs.
  applyScroll();
  if (document.readyState !== "complete") {
    window.addEventListener("load", applyScroll, { once: true });
  }
}

let scrollSaveTimeoutId = null;

function scheduleScrollSave() {
  if (scrollSaveTimeoutId !== null) {
    return;
  }
  scrollSaveTimeoutId = window.setTimeout(() => {
    scrollSaveTimeoutId = null;
    saveScrollPosition();
  }, 200);
}

restoreScrollPosition();
// pagehide/beforeunload timing around redirects (e.g. a form save that
// bounces back to the same page) isn't reliable across browsers, so the
// position is kept fresh continuously rather than only at the last moment.
window.addEventListener("scroll", scheduleScrollSave, { passive: true });
document.addEventListener("submit", saveScrollPosition, { capture: true });
window.addEventListener("pagehide", saveScrollPosition);

// Signed-in users choose light, dark or "system" in their profile; the header button toggles
// yfserver.js's localStorage("yf-theme") between auto, light and dark. Resolve both into an
// explicit light/dark data-theme attribute so yfserver.css and Lunora's [data-theme="dark"] rules
// always stay in sync.
function readYfThemeMode() {
  try {
    const mode = localStorage.getItem("yf-theme");
    return ["auto", "light", "dark"].includes(mode) ? mode : null;
  } catch (_error) {
    return null;
  }
}

function saveYfThemeMode(mode) {
  try {
    localStorage.setItem("yf-theme", mode);
  } catch (_error) {
    // Theme still changes for this page even if storage is unavailable.
  }
}

function getThemePreference() {
  const yfMode = readYfThemeMode();
  if (yfMode) {
    return yfMode === "auto" ? "system" : yfMode;
  }
  if (isAuthenticated) {
    return document.documentElement.dataset.themePreference || "light";
  }
  return readStoredTheme() || "system";
}

function getInitialTheme() {
  const preference = getThemePreference();
  return preference === "system" ? getSystemTheme() : preference;
}

function readStoredTheme() {
  try {
    const theme = localStorage.getItem(THEME_STORAGE_KEY);
    return ["light", "dark"].includes(theme) ? theme : null;
  } catch (_error) {
    return null;
  }
}

function saveStoredTheme(theme) {
  try {
    localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch (_error) {
    // Theme still changes for this page even if storage is unavailable.
  }
}

function getSystemTheme() {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function getCurrentTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function updateThemeButton(theme) {
  if (!themeToggleButton || !themeToggleIcon) return;

  const isDarkMode = theme === "dark";
  themeToggleIcon.classList.toggle("fa-moon", !isDarkMode);
  themeToggleIcon.classList.toggle("fa-sun", isDarkMode);
  themeToggleButton.setAttribute("aria-label", isDarkMode ? "Zum hellen Modus wechseln" : "Zum dunklen Modus wechseln");
}

function updateThemeChoices() {
  const preference = getThemePreference();
  themeChoiceButtons.forEach((button) => {
    const isActive = button.dataset.themeChoice === preference;
    button.classList.toggle("is-active", isActive);
    const input = button.querySelector("input[type='radio']");
    if (input) {
      input.checked = isActive;
    }
  });
}

// Mobile browsers tint their toolbar with theme-color; follow the page background token.
// A fresh probe element reads it, since <body> may still be mid-transition right after a switch,
// and a canvas normalizes the color-mix()/color(srgb …) result to plain rgb.
function syncThemeColorMeta() {
  const meta = document.querySelector("meta[name='theme-color']");
  const context = document.createElement("canvas").getContext("2d");
  if (!meta || !context) return;

  const probe = document.createElement("span");
  probe.hidden = true;
  probe.style.backgroundColor = "var(--bg-base)";
  document.body.append(probe);
  const background = getComputedStyle(probe).backgroundColor;
  probe.remove();

  const sentinel = "#010203";
  context.fillStyle = sentinel;
  context.fillStyle = background;
  if (context.fillStyle === sentinel) return;

  context.fillRect(0, 0, 1, 1);
  const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
  const hex = `#${[red, green, blue].map((value) => value.toString(16).padStart(2, "0")).join("")}`;
  meta.setAttribute("content", hex);
}

function applyTheme(theme, { persist = false } = {}) {
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme;

  if (persist && !isAuthenticated) {
    saveStoredTheme(theme);
  }

  updateThemeButton(theme);
  updateThemeChoices();
  syncThemeColorMeta();
}

applyTheme(getInitialTheme());

themeToggleButton?.addEventListener("click", () => {
  const nextTheme = getCurrentTheme() === "dark" ? "light" : "dark";
  applyTheme(nextTheme, { persist: true });
});

themeChoiceButtons.forEach((button) => {
  button.addEventListener("click", () => {
    const input = button.querySelector("input[type='radio']");
    if (input) {
      input.checked = true;
    }
    const choice = button.dataset.themeChoice;
    saveYfThemeMode(choice === "system" ? "auto" : choice);
    if (isAuthenticated) {
      document.documentElement.dataset.themePreference = choice;
      applyTheme(getInitialTheme());
    } else {
      applyTheme(choice === "system" ? getSystemTheme() : choice, { persist: true });
    }
  });
});

// Re-apply resolved light/dark data-theme after yfserver.js's DOMContentLoaded listener runs,
// because yfserver.js removes data-theme in "auto" mode while Lunora's CSS relies on [data-theme="dark"].
document.addEventListener("DOMContentLoaded", () => {
  applyTheme(getInitialTheme());
});

// Sync after yfserver.js cycles auto -> light -> dark on [data-yf-theme] buttons.
document.querySelectorAll("[data-yf-theme]").forEach((button) => {
  button.addEventListener("click", () => {
    window.setTimeout(() => {
      const mode = readYfThemeMode() || "auto";
      const resolved = mode === "auto" ? getSystemTheme() : mode;
      applyTheme(resolved);
    }, 0);
  });
});

// Notes sheet background: strictly white ("light") or dark ("dark"), defaulting to the page theme.
const NOTE_PAPER_STORAGE_KEY = "lunora-note-paper";

function initNotePaperToggle() {
  const shell = document.querySelector(".notes-shell");
  if (!shell) return;
  const button = shell.querySelector("[data-note-paper-toggle]");

  const readPaper = () => {
    try {
      const stored = localStorage.getItem(NOTE_PAPER_STORAGE_KEY);
      return stored === "light" || stored === "dark" ? stored : null;
    } catch (_error) {
      return null;
    }
  };

  const applyPaper = (mode) => {
    const resolved = mode || getCurrentTheme();
    shell.dataset.notePaper = resolved;
    if (!button) return;
    const isDark = resolved === "dark";
    button.setAttribute("aria-pressed", String(isDark));
    const label = isDark ? "Blattfarbe: Dunkel (auf Weiß wechseln)" : "Blattfarbe: Weiß (auf Dunkel wechseln)";
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
  };

  applyPaper(readPaper());

  button?.addEventListener("click", () => {
    const next = shell.dataset.notePaper === "dark" ? "light" : "dark";
    try {
      localStorage.setItem(NOTE_PAPER_STORAGE_KEY, next);
    } catch (_error) {
      // Still switches paper color for this session if storage is unavailable.
    }
    applyPaper(next);
  });

  // Follow theme switches when the user hasn't pinned a sheet color manually.
  new MutationObserver(() => {
    if (!readPaper()) applyPaper(null);
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
}

initNotePaperToggle();

window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (getThemePreference() === "system") {
    applyTheme(getInitialTheme());
  }
});

// Responsive header menu & account dropdown (matching Nexora's yfserver header).
function initSiteHeader() {
  const header = document.querySelector(".site-header");
  const toggle = document.getElementById("mobile-menu-toggle");
  if (header && toggle) {
    header.classList.add("has-mobile-menu");
    const setOpen = (open) => {
      header.classList.toggle("is-menu-open", open);
      toggle.setAttribute("aria-expanded", String(open));
      toggle.setAttribute("aria-label", open ? toggle.dataset.closeLabel : toggle.dataset.openLabel);
    };
    toggle.addEventListener("click", () => setOpen(!header.classList.contains("is-menu-open")));
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && header.classList.contains("is-menu-open")) {
        setOpen(false);
        toggle.focus();
      }
    });
  }

  const accountMenu = document.querySelector(".account-menu");
  const notificationMenu = document.querySelector("[data-notification-menu]");
  if (accountMenu) {
    accountMenu.addEventListener("toggle", () => {
      if (accountMenu.open && notificationMenu?.open) {
        notificationMenu.open = false;
      }
    });
    document.addEventListener("click", (event) => {
      if (accountMenu.open && !accountMenu.contains(event.target)) {
        accountMenu.open = false;
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && accountMenu.open) {
        accountMenu.open = false;
        accountMenu.querySelector("summary")?.focus();
      }
    });
  }
}

initSiteHeader();

// Disclosures (see base.css) animate only from here on, so <details> that scripts open while the
// page loads (remembered note folders, a linked comment thread) appear open instead of unfolding.
document.addEventListener("DOMContentLoaded", () => {
  requestAnimationFrame(() => {
    requestAnimationFrame(() => document.documentElement.classList.add("disclosures-ready"));
  });
});

// Browsers without `interpolate-size` can't transition ::details-content to height: auto, so a
// summary click animates the height of its <details> here instead; closing keeps it open until
// the animation has ended. Enter and Space on a summary arrive as clicks too. Menus and links or
// buttons inside a summary are left alone.
if (!CSS.supports("interpolate-size", "allow-keywords")) {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const animations = new WeakMap();
  const timing = { duration: 350, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "forwards" };

  const closedHeight = (details, summary) => {
    const box = getComputedStyle(details);
    const summaryBottom = summary.getBoundingClientRect().bottom + parseFloat(getComputedStyle(summary).marginBottom);
    const below = parseFloat(box.paddingBottom) + parseFloat(box.borderBottomWidth);
    return summaryBottom - details.getBoundingClientRect().top + below;
  };

  document.addEventListener("click", (event) => {
    const summary = event.target.closest("summary");
    const details = summary?.parentElement;
    const control = event.target.closest("a, button, input, select, textarea, label");
    if (
      event.defaultPrevented ||
      reduceMotion.matches ||
      details?.tagName !== "DETAILS" ||
      details.classList.contains("details-menu") ||
      summary !== details.querySelector(":scope > summary") ||
      summary.contains(control)
    ) {
      return;
    }
    event.preventDefault();
    const open = !(animations.get(details)?.open ?? details.open);
    const start = details.offsetHeight;
    animations.get(details)?.animation.cancel();
    details.open = true;
    const end = open ? details.offsetHeight : closedHeight(details, summary);
    details.style.overflow = "clip";
    const animation = details.animate({ height: [`${start}px`, `${end}px`] }, timing);
    animations.set(details, { animation, open });
    animation.onfinish = () => {
      animations.delete(details);
      details.open = open;
      details.style.overflow = "";
      animation.cancel();
    };
  });
}

window.addEventListener("pageshow", () => {
  applyTheme(getInitialTheme());
});

window.addEventListener("storage", (event) => {
  if (!isAuthenticated && event.key === THEME_STORAGE_KEY) {
    applyTheme(readStoredTheme() || getSystemTheme());
  }
});

document.querySelectorAll(".switch").forEach((control) => {
  const checkbox = control.querySelector("input[type='checkbox']");
  if (!checkbox) {
    control.addEventListener("click", () => control.classList.toggle("is-on"));
    return;
  }

  const syncSwitchState = () => {
    control.classList.toggle("is-on", checkbox.checked);
  };

  syncSwitchState();
  checkbox.addEventListener("change", syncSwitchState);
});

document.querySelector("#appearance-form")?.addEventListener("reset", () => {
  window.setTimeout(() => window.location.reload(), 0);
});

function initFlashMessages() {
  const stack = document.querySelector("[data-flash-stack]");
  if (!stack) return;

  const removeMessage = (message) => {
    if (!message || message.dataset.flashClosing === "true") return;

    message.dataset.flashClosing = "true";
    message.classList.add("is-leaving");

    // None under reduced motion, so the message goes at once.
    Promise.allSettled(message.getAnimations().map((animation) => animation.finished)).then(() => {
      const currentStack = message.closest("[data-flash-stack]");
      message.remove();

      if (currentStack && !currentStack.querySelector("[data-flash-message]")) {
        currentStack.remove();
      }
    });
  };

  if (stack.dataset.flashReady !== "true") {
    stack.dataset.flashReady = "true";
    stack.addEventListener("click", (event) => {
      const dismissButton = event.target.closest("[data-flash-dismiss]");
      if (!dismissButton) return;

      event.preventDefault();
      removeMessage(dismissButton.closest("[data-flash-message]"));
    });
  }

  stack.querySelectorAll("[data-flash-message]").forEach((message) => {
    if (message.dataset.flashTimerReady === "true") return;

    message.dataset.flashTimerReady = "true";
    // An undo button needs time to be found and reached.
    let timeout = 4200;
    if (message.classList.contains("is-error")) timeout = 7000;
    if (message.querySelector(".flash-undo")) timeout = 10000;
    // Stays while it is pointed at or focused (being read, or "Rückgängig" about to be pressed).
    const dismissLater = (delay) => {
      window.setTimeout(() => {
        if (message.matches(":hover, :focus-within")) dismissLater(2000);
        else removeMessage(message);
      }, delay);
    };
    dismissLater(timeout);
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initFlashMessages);
} else {
  initFlashMessages();
}

window.addEventListener("pageshow", initFlashMessages);

async function hasActiveWebPushSubscription() {
  const pushUrl = document.documentElement.dataset.webPushSubscriptionUrl;
  if (!pushUrl || !("serviceWorker" in navigator) || !("PushManager" in window)) return false;
  try {
    const registration = await Promise.race([
      navigator.serviceWorker.ready,
      new Promise((resolve) => window.setTimeout(() => resolve(null), 4000)),
    ]);
    if (!registration) return false;
    return Boolean(await registration.pushManager.getSubscription());
  } catch (_error) {
    return false;
  }
}

async function initDesktopReminderNotifications() {
  const claimUrl = document.documentElement.dataset.notificationClaimUrl;
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
  if (!isAuthenticated || !claimUrl || !csrfToken || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  if (await hasActiveWebPushSubscription()) return;

  let claimInProgress = false;
  const claimNotifications = async () => {
    if (claimInProgress) return;
    claimInProgress = true;
    try {
      const response = await fetch(claimUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrfToken,
        },
      });
      if (!response.ok) return;
      const payload = await response.json();
      (payload.notifications || []).forEach((item) => {
        const notification = new Notification(item.title, {
          body: item.body || (item.due_label ? `Fällig: ${item.due_label}` : "Eine Lunora-Erinnerung ist fällig."),
          tag: `lunora-notification-${item.id}`,
        });
        notification.addEventListener("click", () => {
          window.focus();
          window.location.href = item.url;
          notification.close();
        });
      });
    } catch (_error) {
      // A later polling cycle retries if the browser or network is temporarily unavailable.
    } finally {
      claimInProgress = false;
    }
  };

  window.setTimeout(claimNotifications, 1500);
  window.setInterval(claimNotifications, 60 * 1000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initDesktopReminderNotifications);
} else {
  initDesktopReminderNotifications();
}

const pwaInstallState = {
  deferredPrompt: null,
  installed: window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
};

function announcePwaState() {
  window.dispatchEvent(
    new CustomEvent("lunora:pwa-state-change", {
      detail: {
        installable: Boolean(pwaInstallState.deferredPrompt),
        installed: pwaInstallState.installed,
      },
    }),
  );
}

window.lunoraPwa = {
  isInstalled() {
    return pwaInstallState.installed;
  },
  isInstallable() {
    return Boolean(pwaInstallState.deferredPrompt);
  },
  async install() {
    if (!pwaInstallState.deferredPrompt) {
      return { outcome: "unavailable" };
    }

    const prompt = pwaInstallState.deferredPrompt;
    await prompt.prompt();
    const choice = await prompt.userChoice;
    pwaInstallState.deferredPrompt = null;
    announcePwaState();
    return choice;
  },
};

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  pwaInstallState.deferredPrompt = event;
  announcePwaState();
});

window.addEventListener("appinstalled", () => {
  pwaInstallState.deferredPrompt = null;
  pwaInstallState.installed = true;
  announcePwaState();
});

function normalizeCommandText(value) {
  return value.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
}

// Ctrl/Cmd+K opens a palette of pages and settings; typing filters it, Enter opens the
// highlighted entry or falls back to the global search for the typed text.
const RECENT_COMMANDS_STORAGE_KEY = "lunora-recent-commands";
const MAX_RECENT_COMMANDS = 5;

function readRecentCommands() {
  try {
    const stored = JSON.parse(localStorage.getItem(RECENT_COMMANDS_STORAGE_KEY) || "[]");
    return Array.isArray(stored) ? stored.filter((id) => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function rememberCommand(element) {
  if (!element.hasAttribute("data-command-item")) return;
  try {
    const recent = [element.id, ...readRecentCommands().filter((id) => id !== element.id)];
    localStorage.setItem(RECENT_COMMANDS_STORAGE_KEY, JSON.stringify(recent.slice(0, MAX_RECENT_COMMANDS)));
  } catch {
    // Storage unavailable (private mode, blocked site data): the list keeps its fixed order.
  }
}

function initCommandPalette() {
  const dialog = document.querySelector("[data-command-palette]");
  if (!dialog) return;
  const form = dialog.querySelector("[data-command-form]");
  const input = dialog.querySelector("[data-command-input]");
  const searchOption = dialog.querySelector("[data-command-search]");
  const quickOptions = Array.from(dialog.querySelectorAll("[data-command-quick]"));
  const queryLabels = dialog.querySelectorAll("[data-command-query]");
  const liveList = dialog.querySelector("[data-command-live]");
  let liveItems = [];
  let liveTimer = null;
  let liveSequence = 0;
  const items = Array.from(dialog.querySelectorAll("[data-command-item]")).map((element, index) => ({
    element,
    index,
    text: normalizeCommandText(`${element.textContent} ${element.dataset.keywords || ""}`),
  }));
  // The pages come first in the list; whatever follows them (live hits, quick capture) stays put.
  const itemsEnd = items.at(-1)?.element.nextElementSibling ?? null;
  let visible = [];
  let activeIndex = 0;

  function setActive(index) {
    activeIndex = index;
    const active = visible[index];
    // Clear every entry, not just visible ones, so a filtered-out item never keeps the highlight.
    [...items.map((item) => item.element), ...liveItems, ...quickOptions, searchOption].forEach((element) =>
      element.classList.toggle("is-active", element === active),
    );
    if (active) {
      input.setAttribute("aria-activedescendant", active.id);
      active.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  // "!a text" creates a task, "!t text" an event, "!n text" a note, without the other entries.
  const QUICK_PREFIXES = { a: "task", t: "event", n: "note" };

  function parseInput() {
    const raw = input.value.trim();
    const match = raw.match(/^!([atn])(?:\s+|$)/i);
    const kind = match && QUICK_PREFIXES[match[1].toLowerCase()];
    const forced = kind && quickOptions.find((option) => option.dataset.commandQuick === kind);
    return forced ? { text: raw.slice(match[0].length).trim(), forced } : { text: raw, forced: null };
  }

  function filter() {
    const { text: query, forced } = parseInput();
    const words = normalizeCommandText(query).split(/\s+/).filter(Boolean);
    const matches = [];
    items.forEach((item) => {
      const match = !forced && words.every((word) => item.text.includes(word));
      item.element.hidden = !match;
      if (match) matches.push(item.element);
    });
    const shownQuick = forced ? [forced] : query ? quickOptions : [];
    searchOption.hidden = !query || Boolean(forced);
    quickOptions.forEach((option) => {
      option.hidden = !shownQuick.includes(option);
    });
    liveItems.forEach((element) => {
      element.hidden = Boolean(forced);
    });
    queryLabels.forEach((label) => {
      label.textContent = query;
    });
    searchOption.href = `${form.action}?${new URLSearchParams({ q: query })}`;
    // Commands come first, then live hits; creating from the text and the search entry stay
    // reachable after them.
    if (forced) visible = query ? [forced] : [];
    else visible = query ? [...matches, ...liveItems, ...shownQuick, searchOption] : matches;
    setActive(0);
  }

  function renderLive(results) {
    liveList.replaceChildren();
    liveItems = results.map((result, index) => {
      const link = document.createElement("a");
      link.className = "command-palette-item";
      link.id = `command-live-${index}`;
      link.setAttribute("role", "option");
      link.href = result.url;
      if (result.external) {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      const icon = document.createElement("i");
      icon.className = result.icon;
      icon.setAttribute("aria-hidden", "true");
      const title = document.createElement("span");
      title.textContent = result.title;
      const area = document.createElement("small");
      area.textContent = result.area;
      link.append(icon, title, area);
      liveList.append(link);
      return link;
    });
  }

  // Asks the server for matching notes, tasks, bookmarks … while typing; a slower answer to an
  // older text never replaces a newer one.
  function scheduleLiveSearch() {
    window.clearTimeout(liveTimer);
    const { text, forced } = parseInput();
    const sequence = ++liveSequence;
    if (!liveList || forced || text.length < 2) {
      renderLive([]);
      return;
    }
    liveTimer = window.setTimeout(async () => {
      try {
        const response = await fetch(`${dialog.dataset.quickSearchUrl}?${new URLSearchParams({ q: text })}`, {
          headers: { Accept: "application/json" },
        });
        if (!response.ok || sequence !== liveSequence) return;
        const payload = await response.json();
        if (sequence !== liveSequence) return;
        renderLive(payload.results || []);
        filter();
      } catch {
        // Offline or blocked: the pages and the full search entry still work.
      }
    }, 200);
  }

  // Sends the typed line to the tasks or calendar quick-add (both redirect back to this page) or
  // creates a note, which then opens.
  function quickCapture(option) {
    const quickForm = dialog.querySelector(`[data-command-quick-form="${option.dataset.commandQuick}"]`);
    if (!quickForm) return;
    quickForm.querySelector("[data-command-quick-text]").value = parseInput().text;
    const returnField = quickForm.querySelector("[data-command-quick-return]");
    if (returnField) returnField.value = `${window.location.pathname}${window.location.search}`;
    quickForm.requestSubmit();
  }

  quickOptions.forEach((option) =>
    option.addEventListener("click", (event) => {
      event.preventDefault();
      quickCapture(option);
    }),
  );

  // The pages opened last from here come first, newest on top; only page ids are kept in this
  // browser, never typed text or search hits.
  function sortByRecent() {
    const recent = readRecentCommands();
    const rank = (item) => {
      const position = recent.indexOf(item.element.id);
      return position === -1 ? recent.length + item.index : position;
    };
    items.sort((first, second) => rank(first) - rank(second));
    items.forEach((item) => item.element.parentElement.insertBefore(item.element, itemsEnd));
  }

  function open() {
    sortByRecent();
    input.value = "";
    renderLive([]);
    filter();
    dialog.showModal();
    input.focus();
  }

  input.addEventListener("input", () => {
    scheduleLiveSearch();
    filter();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!visible.length) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((activeIndex + step + visible.length) % visible.length);
    } else if (event.key === "Enter" && visible[activeIndex]) {
      event.preventDefault();
      const active = visible[activeIndex];
      rememberCommand(active);
      if (active.dataset.commandQuick) quickCapture(active);
      else if (active.target === "_blank") window.open(active.href, "_blank", "noopener");
      else window.location.href = active.href;
    }
  });
  // A click on the backdrop lands on the dialog element itself, outside the panel.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
    const item = event.target.closest?.("[data-command-item]");
    if (item) rememberCommand(item);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key.toLowerCase() !== "k" || !(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    if (dialog.open) {
      dialog.close();
    } else {
      open();
    }
  });
}

initCommandPalette();

// The magnifier in the header unfolds a search field in place; while typing, the best hits of
// every area (the command palette's /search/quick/) appear underneath like search suggestions.
// Enter opens the highlighted hit or, with none picked, the full search for the typed text.
function initHeaderSearch() {
  const root = document.querySelector("[data-header-search]");
  if (!root) return;
  const form = root.querySelector("[data-header-search-form]");
  const input = root.querySelector("[data-header-search-input]");
  const list = root.querySelector("[data-header-search-list]");
  const toggle = root.querySelector("[data-header-search-toggle]");
  let options = [];
  let activeIndex = -1;
  let timer = null;
  let sequence = 0;

  function setActive(index) {
    activeIndex = index;
    options.forEach((option, position) => option.classList.toggle("is-active", position === index));
    if (options[index]) {
      input.setAttribute("aria-activedescendant", options[index].id);
      options[index].scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function showList(show) {
    list.hidden = !show;
    input.setAttribute("aria-expanded", String(show));
  }

  // The typed words are set in bold inside the suggestion, built as text nodes, never as HTML.
  function highlighted(text, words) {
    const fragment = document.createDocumentFragment();
    const pattern = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    if (!pattern) {
      fragment.append(text);
      return fragment;
    }
    text.split(new RegExp(`(${pattern})`, "gi")).forEach((part, index) => {
      if (!part) return;
      if (index % 2) fragment.append(Object.assign(document.createElement("strong"), { textContent: part }));
      else fragment.append(part);
    });
    return fragment;
  }

  function option(id, href, iconClass, content, area) {
    const link = document.createElement("a");
    link.className = "command-palette-item header-search__option";
    link.id = id;
    link.href = href;
    link.setAttribute("role", "option");
    const icon = document.createElement("i");
    icon.className = iconClass;
    icon.setAttribute("aria-hidden", "true");
    const title = document.createElement("span");
    title.append(content);
    const label = document.createElement("small");
    label.textContent = area;
    link.append(icon, title, label);
    return link;
  }

  function render(query, results) {
    const words = query.split(/\s+/).filter(Boolean);
    const searchUrl = `${form.action}?${new URLSearchParams({ q: query })}`;
    const everywhere = document.createDocumentFragment();
    everywhere.append(
      "Überall suchen nach „",
      Object.assign(document.createElement("strong"), { textContent: query }),
      "“",
    );
    options = [
      option("header-search-all", searchUrl, "fa-solid fa-magnifying-glass", everywhere, "Suche"),
      ...results.map((result, index) => {
        const link = option(
          `header-search-hit-${index}`,
          result.url,
          result.icon,
          highlighted(result.title, words),
          result.area,
        );
        if (result.external) {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        return link;
      }),
    ];
    list.replaceChildren(...options);
    setActive(-1);
    showList(true);
  }

  // A slower answer to an older text never replaces a newer one.
  function suggest() {
    window.clearTimeout(timer);
    const query = input.value.trim();
    const current = ++sequence;
    if (!query) {
      options = [];
      list.replaceChildren();
      showList(false);
      return;
    }
    render(query, []);
    if (query.length < 2) return;
    timer = window.setTimeout(async () => {
      try {
        const response = await fetch(`${root.dataset.quickSearchUrl}?${new URLSearchParams({ q: query })}`, {
          headers: { Accept: "application/json" },
        });
        if (!response.ok || current !== sequence) return;
        const payload = await response.json();
        if (current === sequence) render(query, payload.results || []);
      } catch {
        // Offline or blocked: the full search entry still works.
      }
    }, 200);
  }

  function open() {
    root.classList.add("is-open");
    toggle.setAttribute("aria-expanded", "true");
    input.focus();
    if (input.value.trim()) suggest();
  }

  function close() {
    showList(false);
    root.classList.remove("is-open");
    toggle.setAttribute("aria-expanded", "false");
  }

  toggle.addEventListener("click", () => {
    if (!root.classList.contains("is-open")) open();
    else if (input.value.trim()) form.requestSubmit();
    else close();
  });
  input.addEventListener("input", suggest);
  input.addEventListener("focus", () => {
    if (input.value.trim() && list.hidden) suggest();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!options.length) return;
      if (list.hidden) showList(true);
      // -1 is the typed text itself, so the arrows can always get back to it.
      const count = options.length + 1;
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive(((activeIndex + 1 + step + count) % count) - 1);
    } else if (event.key === "Enter" && options[activeIndex] && !list.hidden) {
      event.preventDefault();
      const active = options[activeIndex];
      if (active.target === "_blank") window.open(active.href, "_blank", "noopener");
      else window.location.href = active.href;
    } else if (event.key === "Escape") {
      event.preventDefault();
      if (!list.hidden) showList(false);
      else {
        input.value = "";
        close();
        toggle.focus();
      }
    }
  });
  form.addEventListener("submit", (event) => {
    if (!input.value.trim()) event.preventDefault();
  });
  // A click elsewhere folds the suggestions away, and the field too while it is empty.
  document.addEventListener("pointerdown", (event) => {
    if (root.contains(event.target)) return;
    showList(false);
    if (!input.value.trim()) close();
  });
}

initHeaderSearch();

function registerLunoraServiceWorker() {
  const serviceWorkerUrl = document.documentElement.dataset.serviceWorkerUrl;
  if (!serviceWorkerUrl || !("serviceWorker" in navigator) || !window.isSecureContext) return;

  const register = () => {
    navigator.serviceWorker
      .register(serviceWorkerUrl, {
        scope: "/",
        updateViaCache: "none",
      })
      .catch(() => {
        // The app remains fully usable online if registration is blocked.
      });
  };

  if (document.readyState === "complete") {
    register();
  } else {
    window.addEventListener("load", register, { once: true });
  }
}

registerLunoraServiceWorker();

// Forms carrying data-confirm ask before submitting (e.g. destructive delete buttons). A submit
// button can carry its own data-confirm, so one form can have a plain save and a guarded delete.
document.addEventListener("submit", (event) => {
  const message = event.submitter?.dataset?.confirm || event.target.dataset?.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
});

// Soft submits: a POST form inside a [data-soft-region] (or carrying data-soft itself) is sent in
// the background instead of reloading the page. The server answers exactly as for a normal submit,
// usually a redirect back to this page, and only the page's soft regions are swapped from that
// answer (matched by id), so scroll position, focus, open <details> and half-typed text elsewhere
// survive. Page scripts re-attach what they need on the "lunora:soft-update" event. A form outside
// every region is reset after it succeeded and closes the <dialog> it sits in. Anything unexpected
// (another page, an error, no redirect for a form outside the regions, no network) falls back to
// the normal submit or a reload, which shows the same thing as before this existed. A form that
// always leads to another page carries data-no-soft, so it isn't fetched once for nothing.
const SOFT_REGION = "[data-soft-region]";
let softSequence = 0;

function isSoftForm(form) {
  return (
    form.method === "post" &&
    !form.target &&
    !form.hasAttribute("data-no-soft") &&
    (form.hasAttribute("data-soft") || Boolean(form.closest(SOFT_REGION)))
  );
}

// Identifies a control across a swap even without an id: the same action, the same item ids
// and the same field, e.g. the checkbox of task 12 after its row was re-rendered.
function softFocusKey(element) {
  const form = element.form || element.closest("form");
  // A link outside a form is known by where it leads (a board card's title, say).
  if (!form) return element.matches("a[href]") ? `a&${element.getAttribute("href")}` : null;
  const fields = [...form.querySelectorAll("input[type=hidden]")]
    .filter((input) => input.name === "form_name" || input.name.endsWith("_id"))
    .map((input) => `${input.name}=${input.value}`);
  return [form.getAttribute("action") || "", ...fields, element.tagName, element.name || ""].join("&");
}

function swapSoftRegions(freshDocument, { keepFlash = false } = {}) {
  const active = document.activeElement;
  const activeRegion = active?.closest?.(SOFT_REGION);
  const activeKey = activeRegion ? softFocusKey(active) : null;

  document.querySelectorAll(SOFT_REGION).forEach((region) => {
    const fresh = region.id && freshDocument.getElementById(region.id);
    if (!fresh) return;
    const openDetails = [...region.querySelectorAll("details[open][id]")].map((details) => details.id);
    const scrolled = [...region.querySelectorAll("[id]")]
      .filter((element) => element.scrollTop || element.scrollLeft)
      .map((element) => [element.id, element.scrollTop, element.scrollLeft]);
    // The region element itself stays, so scripts holding it keep working; only its attributes
    // and children follow the server.
    [...region.attributes].forEach(({ name }) => {
      if (!fresh.hasAttribute(name)) region.removeAttribute(name);
    });
    [...fresh.attributes].forEach(({ name, value }) => region.setAttribute(name, value));
    region.replaceChildren(...fresh.childNodes);
    openDetails.forEach((id) => {
      const details = document.getElementById(id);
      if (details) details.open = true;
    });
    scrolled.forEach(([id, top, left]) => {
      const element = document.getElementById(id);
      if (element) element.scrollTo(left, top);
    });
  });

  // Focus was on something that is gone now: move it to the same control in the new markup, or
  // at least into the region, so keyboard users don't restart at the top of the page.
  if (activeRegion && !active.isConnected) {
    let target = active.id ? document.getElementById(active.id) : null;
    if (activeKey) {
      target ||= [...document.querySelectorAll(`${SOFT_REGION} :is(input, button, select, textarea, a[href])`)].find(
        (candidate) => softFocusKey(candidate) === activeKey,
      );
    }
    if (!target && activeRegion.isConnected && activeRegion.getClientRects().length) {
      activeRegion.tabIndex = -1;
      target = activeRegion;
    }
    target?.focus({ preventScroll: true });
  }

  const freshFlash = freshDocument.querySelector("[data-flash-stack]");
  // Like a page load: the previous action's message goes, the new one (if any) comes. A background
  // refresh keeps it: its fresh copy never carries one, the user's last message should stay.
  if (!keepFlash) document.querySelector("[data-flash-stack]")?.remove();
  if (freshFlash && !keepFlash) {
    document.querySelector("main")?.prepend(freshFlash);
    initFlashMessages();
  }

  document.dispatchEvent(new CustomEvent("lunora:soft-update"));
  window.YFComponents?.init();
}

// For pages that reload their regions on their own, e.g. when a shared board changed elsewhere.
window.lunoraSwapSoftRegions = swapSoftRegions;

// Background refresh: on a page that carries `data-background-refresh` (its value: milliseconds
// between rounds), things created or changed elsewhere (another tab or device, a shared project,
// an assistant over MCP) show up without a reload. The page is fetched again and its soft regions
// are swapped in place, only when their markup changed and nothing is going on here that a swap
// would undo: typing, a ticked checkbox, an open menu or dialog, a drag, or an element marked
// `data-refresh-paused` (the dashboard while it is being arranged). Fields inside
// `[data-refresh-ignore]` (the dashboard's layout controls) don't count as edits.
function initBackgroundRefresh() {
  const marker = document.querySelector("[data-background-refresh]");
  if (!marker) return;
  const interval = Math.max(5000, Number(marker.dataset.backgroundRefresh) || 10000);
  // The masked CSRF token differs on every render; it must not count as a change.
  const CSRF_VALUE = /(name="csrfmiddlewaretoken" value=")[^"]*/g;
  const signature = (root) =>
    [...root.querySelectorAll("[data-soft-region][id]")]
      .map((region) => region.outerHTML)
      .join("\n")
      .replace(CSRF_VALUE, "$1");

  function isEdited(field) {
    if (field.closest("[data-refresh-ignore]")) return false;
    if (field.type === "checkbox" || field.type === "radio") return field.checked !== field.defaultChecked;
    if (field.tagName === "SELECT") {
      const options = [...field.options];
      if (field.multiple) return options.some((option) => option.selected !== option.defaultSelected);
      // Without a selected attribute a single select starts on its first option.
      return (
        field.selectedIndex !==
        Math.max(
          0,
          options.findIndex((option) => option.defaultSelected),
        )
      );
    }
    return field.type !== "hidden" && field.type !== "file" && field.value !== field.defaultValue;
  }

  function isBusy() {
    const active = document.activeElement;
    return (
      document.visibilityState !== "visible" ||
      Boolean(
        document.querySelector(
          "dialog[open], form[aria-busy='true'], [data-soft-page][aria-busy='true'], .is-dragging, .has-context-menu, .context-menu:not([hidden]), details.details-menu[open], [data-refresh-paused]",
        ),
      ) ||
      Boolean(
        !active?.closest("[data-refresh-ignore]") &&
        active?.matches("textarea, select, [contenteditable], input:not([type=checkbox], [type=radio])"),
      ) ||
      [...document.querySelectorAll("main :is(input, textarea, select)")].some(isEdited)
    );
  }

  // Open and closed sections (board lanes, the backlog drawer) stay as the user left them, as long
  // as the region still has the same number of them.
  function rememberDisclosures() {
    return [...document.querySelectorAll("[data-soft-region][id]")].map((region) => [
      region.id,
      [...region.querySelectorAll("details")].map((details) => details.open),
    ]);
  }

  function restoreDisclosures(remembered) {
    remembered.forEach(([id, states]) => {
      const sections = document.getElementById(id)?.querySelectorAll("details") || [];
      if (sections.length !== states.length) return;
      sections.forEach((details, index) => {
        details.open = states[index];
      });
    });
  }

  // What the regions showed when last taken from the server; null after the user's own changes,
  // whose answer this script never sees, so the next round swaps once to be sure.
  let known = signature(document);
  let swapping = false;
  let inFlight = false;
  document.addEventListener("lunora:soft-update", () => {
    if (!swapping) known = null;
  });

  async function refresh() {
    if (inFlight || isBusy()) return;
    inFlight = true;
    const asked = window.location.href;
    try {
      const answer = await fetch(asked, { credentials: "same-origin", cache: "no-store" });
      if (!answer.ok || answer.redirected) return;
      const fresh = new DOMParser().parseFromString(await answer.text(), "text/html");
      const next = signature(fresh);
      // A soft page navigation (LUNORA-87) went elsewhere meanwhile: this answer is for the old page.
      if (next === known || isBusy() || window.location.href !== asked) return;
      const disclosures = rememberDisclosures();
      // Something changed elsewhere: pages fetched ahead may predate it (LUNORA-88).
      clearSoftPagePrefetches();
      swapping = true;
      try {
        swapSoftRegions(fresh, { keepFlash: true });
      } finally {
        swapping = false;
      }
      restoreDisclosures(disclosures);
      known = next;
    } catch {
      // Offline or a hiccup; the next round tries again.
    } finally {
      inFlight = false;
    }
  }

  setInterval(refresh, interval);
  document.addEventListener("visibilitychange", refresh);
}

initBackgroundRefresh();

// The normal, full-page submit; the submit button's name/value goes last, so it wins over a
// hidden field of the same name exactly as when the button itself is pressed.
function nativeSubmit(form, submitter) {
  if (submitter?.name) {
    form.append(
      Object.assign(document.createElement("input"), { type: "hidden", name: submitter.name, value: submitter.value }),
    );
  }
  if (!form.isConnected) document.body.append(form);
  HTMLFormElement.prototype.submit.call(form);
}

async function softSubmit(form, submitter) {
  // Pages fetched ahead may not show this change yet (LUNORA-88).
  clearSoftPagePrefetches();
  const body = new FormData(form, submitter);
  const sequence = ++softSequence;
  const inRegion = Boolean(form.closest(SOFT_REGION));
  form.setAttribute("aria-busy", "true");
  let response;
  let html;
  try {
    response = await fetch(form.action, { method: "POST", body, credentials: "same-origin" });
    html = await response.text();
  } catch (_error) {
    form.removeAttribute("aria-busy");
    nativeSubmit(form, submitter);
    return;
  }
  form.removeAttribute("aria-busy");

  if (response.status >= 500) {
    // The change may or may not have happened; show the page as it is now instead of repeating it.
    window.location.reload();
    return;
  }
  // Rejected requests (403, 404, …) changed nothing; the normal submit shows the error page.
  if (!response.ok) {
    nativeSubmit(form, submitter);
    return;
  }
  const url = new URL(response.url);
  if (url.pathname !== window.location.pathname) {
    // Signed out, or the action leads to another page.
    window.location.assign(response.url);
    return;
  }
  // Without a redirect the server re-rendered the page with form errors and changed nothing.
  // A form inside a region shows them after the swap; any other form shows them the normal way.
  if (!response.redirected && !inRegion) {
    nativeSubmit(form, submitter);
    return;
  }
  // A later submit is on its way and its answer includes this one's change.
  if (sequence !== softSequence) return;

  if (response.redirected) {
    form.closest("dialog")?.close();
    if (!inRegion) form.reset();
  }
  const freshDocument = new DOMParser().parseFromString(html, "text/html");
  // The old state cross-fades into the new one, like page loads do (@view-transition in base.css).
  // Not from a dialog, which fades out on its own, and not for the background refreshes of shared
  // boards, which call swapSoftRegions directly and shouldn't flicker while someone works.
  if (
    document.startViewTransition &&
    !form.closest("dialog") &&
    !window.matchMedia("(prefers-reduced-motion: reduce)").matches
  ) {
    document.startViewTransition(() => swapSoftRegions(freshDocument));
  } else {
    swapSoftRegions(freshDocument);
  }
  if (`${url.pathname}${url.search}` !== `${window.location.pathname}${window.location.search}`) {
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}`);
    shownLocation = `${url.pathname}${url.search}`;
  }
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !(form instanceof HTMLFormElement) || !isSoftForm(form)) return;
  event.preventDefault();
  // A second click while the first is still on its way would do the same thing twice.
  if (form.getAttribute("aria-busy") === "true") return;
  softSubmit(form, event.submitter);
});

// Soft links: a link carrying data-soft-link that stays on this page and only changes its query
// (tabs such as a ticket's Kommentare/Verlauf/Zeit) is fetched in the background and the page's
// soft regions are swapped from the answer, like soft submits. The address bar follows, and
// Back/Forward swap the same way. Anything else (another page, an error, no network) navigates
// normally.
let shownLocation = `${window.location.pathname}${window.location.search}`;
let softLinkSequence = 0;

async function softNavigate(url, push) {
  const sequence = ++softLinkSequence;
  const focusedHref = document.activeElement?.matches?.("a[data-soft-link]") ? document.activeElement.href : null;
  let response;
  let html;
  try {
    response = await fetch(url, { credentials: "same-origin" });
    html = await response.text();
  } catch {
    window.location.assign(url);
    return;
  }
  if (sequence !== softLinkSequence) return;
  if (!response.ok || new URL(response.url).pathname !== window.location.pathname) {
    window.location.assign(url);
    return;
  }
  if (push) window.history.pushState({ softLink: true }, "", url);
  const target = new URL(url);
  shownLocation = `${target.pathname}${target.search}`;
  swapSoftRegions(new DOMParser().parseFromString(html, "text/html"));
  // The clicked tab was re-rendered; keyboard users stay on it.
  if (focusedHref)
    document.querySelector(`a[data-soft-link][href="${CSS.escape(target.search + target.hash)}"]`)?.focus();
}

document.addEventListener("click", (event) => {
  const link = event.target.closest?.("a[data-soft-link]");
  if (!link || event.defaultPrevented || event.button !== 0) return;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.target) return;
  const url = new URL(link.href);
  if (url.origin !== window.location.origin || url.pathname !== window.location.pathname) return;
  event.preventDefault();
  softNavigate(url.href, true);
});

window.addEventListener("popstate", () => {
  const current = `${window.location.pathname}${window.location.search}`;
  // A step that only moved the #hash leaves the page as it is.
  if (current === shownLocation) return;
  if (softPageAllows(new URL(window.location.href))) {
    softPageNavigate(window.location.href, { push: false });
  } else if (window.location.pathname === new URL(shownLocation, window.location.origin).pathname) {
    softNavigate(window.location.href, false);
  } else {
    window.location.reload();
  }
});

// Soft pages (LUNORA-87): an element carrying data-soft-page (the ticket area's layout) holds a
// whole family of pages that share their stylesheets and scripts. A link or a GET form (filters,
// project chips, tabs, sorting, the sidebar) leading to another page of that family is fetched in
// the background and only that element, the title and the flash messages are swapped, so header,
// scripts and styles stay and nothing flashes. data-soft-page-paths lists the path prefixes of the
// family, data-soft-page-skip the ones inside that are no pages (attachment files). The address bar
// follows, Back/Forward swap the same way and restore the scroll position, a slow answer shows a
// progress bar, an older answer than the last click is dropped, and anything unexpected (another
// family, other scripts or styles, an error, no network) navigates normally. Page scripts redo
// their setup on "lunora:soft-update"; "lunora:soft-page" tells them that a new page came in.
const SOFT_PAGE = "[data-soft-page]";
let softPageSequence = 0;
let softPageController = null;
let softPageEntry = 0;
const softPageScroll = new Map();

function softPageAllows(url) {
  const page = document.querySelector(SOFT_PAGE);
  if (!page || url.origin !== window.location.origin) return false;
  const words = (name) => (page.getAttribute(name) || "").split(/\s+/).filter(Boolean);
  return (
    words("data-soft-page-paths").some((prefix) => url.pathname.startsWith(prefix)) &&
    !words("data-soft-page-skip").some((prefix) => url.pathname.startsWith(prefix))
  );
}

// The stylesheets and scripts a page loads; a page with others needs a real page load.
function softPageAssets(root) {
  // A parsed answer reads <noscript> content as elements, the live page as text: left out.
  return [...root.querySelectorAll("link[rel=stylesheet][href], script[src]")]
    .filter((node) => !node.closest("noscript"))
    .map((node) => node.getAttribute("href") || node.getAttribute("src"))
    .join("\n");
}

// Finds a control again in the new markup: by id, else by its form and name (a filter field), or
// by where a link leads.
function softPageFocusKey(element) {
  // An icon dropdown's button is rebuilt with a new id; it is known by the select behind it.
  if (element.matches(".icon-select-trigger")) {
    const select = element.parentElement?.previousElementSibling;
    const key = select?.matches("select") ? softPageFocusKey(select) : null;
    return key ? `icon&${key}` : null;
  }
  if (element.id) return `#${element.id}`;
  if (element.matches("a[href]")) return `a&${element.getAttribute("href")}`;
  const form = element.form || element.closest("form");
  if (!form || !element.name) return null;
  const checkable = element.type === "checkbox" || element.type === "radio";
  return [
    form.getAttribute("aria-label") || form.getAttribute("action") || "",
    element.tagName,
    element.name,
    checkable ? element.value : "",
  ].join("&");
}

function findSoftPageFocus(page, key) {
  if (!key) return null;
  if (key.startsWith("icon&")) {
    const select = findSoftPageFocus(page, key.slice(5));
    return select?.nextElementSibling?.querySelector(".icon-select-trigger") || null;
  }
  if (key.startsWith("#")) return document.getElementById(key.slice(1));
  return [...page.querySelectorAll("input, select, textarea, button, a[href]")].find(
    (candidate) => softPageFocusKey(candidate) === key,
  );
}

function announceSoftPage(text) {
  let status = document.getElementById("soft-page-status");
  if (!status) {
    status = Object.assign(document.createElement("div"), { id: "soft-page-status", className: "visually-hidden" });
    status.setAttribute("aria-live", "polite");
    document.body.append(status);
  }
  status.textContent = "";
  window.setTimeout(() => {
    status.textContent = text;
  }, 50);
}

function rememberSoftPageScroll() {
  softPageScroll.set(softPageEntry, window.scrollY);
}

// The answer as plain data, so a prefetched one can be used later and by one caller only.
async function loadSoftPage(href, signal) {
  const answer = await fetch(href, { credentials: "same-origin", headers: { Accept: "text/html" }, signal });
  return {
    ok: answer.ok,
    url: answer.url,
    redirected: answer.redirected,
    type: answer.headers.get("Content-Type") || "",
    html: await answer.text(),
  };
}

// Prefetch (LUNORA-88): a link inside a soft page is fetched while the pointer rests on it or as
// soon as it is pressed, so the page is often there by the time the click lands. Only a few,
// short-lived entries are kept, each used once, and every change made on the page (a soft submit,
// a background refresh that found news) drops them, so a prefetched page is never staler than the
// moment of the hover. Not with the browser's data saver on.
const SOFT_PAGE_PREFETCH_TTL = 10000;
const SOFT_PAGE_PREFETCH_MAX = 6;
const softPagePrefetches = new Map();

function softPagePrefetchKey(href) {
  const url = new URL(href);
  url.hash = "";
  return url.href;
}

function takeSoftPagePrefetch(href) {
  const key = softPagePrefetchKey(href);
  const entry = softPagePrefetches.get(key);
  softPagePrefetches.delete(key);
  return entry && Date.now() - entry.at < SOFT_PAGE_PREFETCH_TTL ? entry.promise : null;
}

function prefetchSoftPage(href) {
  const key = softPagePrefetchKey(href);
  // The page on screen is fresh enough; a click on it fetches anew.
  if (navigator.connection?.saveData || key === softPagePrefetchKey(window.location.href)) return;
  const entry = softPagePrefetches.get(key);
  if (entry && Date.now() - entry.at < SOFT_PAGE_PREFETCH_TTL) return;
  const promise = loadSoftPage(key);
  // A failed prefetch is forgotten; the click then fetches on its own.
  promise.catch(() => {
    if (softPagePrefetches.get(key)?.promise === promise) softPagePrefetches.delete(key);
  });
  softPagePrefetches.set(key, { promise, at: Date.now() });
  while (softPagePrefetches.size > SOFT_PAGE_PREFETCH_MAX) {
    softPagePrefetches.delete(softPagePrefetches.keys().next().value);
  }
}

function clearSoftPagePrefetches() {
  softPagePrefetches.clear();
}

// The link a click on this element would follow softly, if any.
function softPageLink(element) {
  const link = element?.closest?.("a[href]");
  if (!link?.closest(SOFT_PAGE) || link.target || link.hasAttribute("download")) return null;
  if (link.hasAttribute("data-no-soft") || link.hasAttribute("data-soft-link")) return null;
  const url = new URL(link.href);
  if (!softPageAllows(url)) return null;
  // Only the #hash changes: the browser jumps there on its own.
  if (url.pathname === window.location.pathname && url.search === window.location.search && url.hash) return null;
  return link;
}

let softPageHover = null;
document.addEventListener("mouseover", (event) => {
  const link = softPageLink(event.target);
  if (!link || softPageHover?.link === link) return;
  window.clearTimeout(softPageHover?.timer);
  softPageHover = { link, timer: window.setTimeout(() => prefetchSoftPage(link.href), 65) };
});
document.addEventListener("mouseout", (event) => {
  if (!softPageHover || softPageHover.link.contains(event.relatedTarget)) return;
  window.clearTimeout(softPageHover.timer);
  softPageHover = null;
});
document.addEventListener(
  "pointerdown",
  (event) => {
    if (event.button !== 0) return;
    // Pressed: the hover's own prefetch would only come late and twice.
    window.clearTimeout(softPageHover?.timer);
    const link = softPageLink(event.target);
    if (link) prefetchSoftPage(link.href);
  },
  { passive: true },
);

// Instant feedback (LUNORA-88): in a navigation that marks its current page (the sidebar, tabs),
// the clicked link is marked at once instead of when the answer arrives.
function markSoftPagePending(link) {
  const group = link.closest("nav, [role=tablist]");
  const current = group?.querySelector('a[aria-current="page"]');
  if (!current || current === link) return;
  current.removeAttribute("aria-current");
  link.setAttribute("aria-current", "page");
}

async function softPageNavigate(url, { push }) {
  const page = document.querySelector(SOFT_PAGE);
  if (!page) {
    window.location.assign(url);
    return;
  }
  const sequence = ++softPageSequence;
  softPageController?.abort();
  softPageController = new AbortController();
  const target = new URL(url);
  // The entry being left keeps its scroll position for Back/Forward.
  rememberSoftPageScroll();
  const loading = window.setTimeout(() => document.documentElement.classList.add("is-soft-loading"), 150);
  page.setAttribute("aria-busy", "true");
  let response;
  try {
    // A page fetched ahead (hover, pointerdown; LUNORA-88) is used once, even if still on its way.
    const ahead = takeSoftPagePrefetch(target.href);
    response = await (ahead || loadSoftPage(target.href, softPageController.signal));
  } catch (error) {
    if (error.name !== "AbortError") window.location.assign(target.href);
    return;
  } finally {
    if (sequence === softPageSequence) {
      window.clearTimeout(loading);
      document.documentElement.classList.remove("is-soft-loading");
      page.removeAttribute("aria-busy");
    }
  }
  if (sequence !== softPageSequence) return;
  const finalUrl = new URL(response.url);
  finalUrl.hash = target.hash;
  const fresh =
    response.ok && response.type.includes("text/html")
      ? new DOMParser().parseFromString(response.html, "text/html")
      : null;
  const freshPage = fresh?.querySelector(SOFT_PAGE);
  if (!freshPage || freshPage.id !== page.id || softPageAssets(fresh) !== softPageAssets(document)) {
    window.location.assign(target.href);
    return;
  }

  // Compared with the page on screen: after Back/Forward the address bar already shows the new one.
  const samePath = finalUrl.pathname === new URL(shownLocation, window.location.origin).pathname;
  if (push) {
    softPageEntry = Date.now();
    window.history.pushState({ softPage: softPageEntry }, "", finalUrl.href);
  } else {
    softPageEntry = window.history.state?.softPage || 0;
    if (response.redirected) window.history.replaceState(window.history.state, "", finalUrl.href);
  }
  if ("scrollRestoration" in window.history) window.history.scrollRestoration = "manual";
  shownLocation = `${finalUrl.pathname}${finalUrl.search}`;

  const active = document.activeElement;
  const focusKey = active && page.contains(active) ? softPageFocusKey(active) : null;
  // On the same page (a filter, a tab) open sections and scrolled lists stay as they were.
  const openDetails = samePath ? [...page.querySelectorAll("details[open][id]")].map((node) => node.id) : [];
  const scrolled = samePath
    ? [...page.querySelectorAll("[id]")]
        .filter((node) => node.scrollTop || node.scrollLeft)
        .map((node) => [node.id, node.scrollTop, node.scrollLeft])
    : [];

  [...page.attributes].forEach(({ name }) => {
    if (!freshPage.hasAttribute(name)) page.removeAttribute(name);
  });
  [...freshPage.attributes].forEach(({ name, value }) => page.setAttribute(name, value));
  page.replaceChildren(...freshPage.childNodes);
  document.title = fresh.title;
  openDetails.forEach((id) => {
    const details = document.getElementById(id);
    if (details) details.open = true;
  });
  scrolled.forEach(([id, top, left]) => document.getElementById(id)?.scrollTo(left, top));

  document.querySelector("[data-flash-stack]")?.remove();
  const freshFlash = fresh.querySelector("[data-flash-stack]");
  if (freshFlash) {
    document.querySelector("main")?.prepend(freshFlash);
    initFlashMessages();
  }

  if (!push) {
    window.scrollTo(0, softPageScroll.get(softPageEntry) ?? 0);
  } else if (finalUrl.hash) {
    document.getElementById(decodeURIComponent(finalUrl.hash.slice(1)))?.scrollIntoView();
  } else if (!samePath) {
    window.scrollTo(0, 0);
  }

  // Page scripts first: they rebuild controls (icon dropdowns) that may get the focus back.
  document.dispatchEvent(new CustomEvent("lunora:soft-update"));
  document.dispatchEvent(new CustomEvent("lunora:soft-page"));
  window.YFComponents?.init();

  let focusTarget = findSoftPageFocus(page, focusKey);
  if (!focusTarget && !samePath) {
    focusTarget = page.querySelector("h1");
    if (focusTarget) focusTarget.tabIndex = -1;
  }
  focusTarget?.focus({ preventScroll: true });
  if (!samePath) announceSoftPage(document.title);
}

// On the window, so page scripts that handle a click themselves (a lightbox, a menu) and call
// preventDefault() on the document come first.
window.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0) return;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = softPageLink(event.target);
  if (!link) return;
  event.preventDefault();
  markSoftPagePending(link);
  softPageNavigate(link.href, { push: true });
});

window.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !(form instanceof HTMLFormElement) || form.method !== "get") return;
  if (!form.closest(SOFT_PAGE) || form.target || form.hasAttribute("data-no-soft")) return;
  const url = new URL(form.action, window.location.href);
  if (!softPageAllows(url)) return;
  const fields = [...new FormData(form, event.submitter)].filter(([, value]) => typeof value === "string");
  url.search = new URLSearchParams(fields).toString();
  url.hash = "";
  event.preventDefault();
  softPageNavigate(url.href, { push: true });
});

// Filters and checkboxes that submit their form as soon as they change. Delegated, because the
// Content-Security-Policy forbids inline handlers and live updates swap some of these controls.
// requestSubmit() (unlike submit()) fires the submit event, which soft forms need.
document.addEventListener("change", (event) => {
  const form = event.target.matches?.("[data-auto-submit]") && event.target.form;
  if (!form) return;
  // A GET form on a soft page (filters) is fetched as well, which needs the submit event too.
  if (isSoftForm(form) || (form.method === "get" && form.closest(SOFT_PAGE))) form.requestSubmit();
  else form.submit();
});

// Remember the last visited app sections in this browser, newest first, so the dashboard's
// "Zuletzt genutzt" widget (home.js) can order its tiles without any server-side tracking.
const RECENT_SECTIONS_STORAGE_KEY = "lunora-recent-sections";

function rememberRecentSection() {
  const section = window.location.pathname.split("/")[1];
  if (!isAuthenticated || !section || section === "home") return;
  try {
    const path = `/${section}/`;
    const stored = JSON.parse(localStorage.getItem(RECENT_SECTIONS_STORAGE_KEY) || "[]");
    const recent = Array.isArray(stored) ? stored.filter((entry) => typeof entry === "string" && entry !== path) : [];
    localStorage.setItem(RECENT_SECTIONS_STORAGE_KEY, JSON.stringify([path, ...recent].slice(0, 12)));
  } catch {
    // Storage can be unavailable (private mode, blocked site data); the widget then keeps its default order.
  }
}

rememberRecentSection();

// Mirror the unread inbox count onto the installed app's icon (Badging API, where the browser has
// it). The nav count is a soft region, so it is re-read after every in-place update; signed-out
// pages clear the badge so it doesn't outlive the session.
function syncAppBadge() {
  if (!("setAppBadge" in navigator)) return;
  const region = document.getElementById("nav-notification-count");
  const count = isAuthenticated && region ? Number(region.dataset.unreadCount) || 0 : 0;
  (count ? navigator.setAppBadge(count) : navigator.clearAppBadge()).catch(() => {});
}

syncAppBadge();
document.addEventListener("lunora:soft-update", syncAppBadge);

// Header notification dropdown: loads the inbox fragment on demand so normal page loads stay
// materialization-free, and handles filter switches and read/unread toggles without leaving the page.
function updateNavNotificationCount(unreadCount) {
  const region = document.getElementById("nav-notification-count");
  if (!region) return;
  const count = Math.max(0, Number(unreadCount) || 0);
  region.dataset.unreadCount = String(count);
  if (count > 0) {
    const srText = document.createElement("span");
    srText.className = "visually-hidden";
    srText.textContent = `${count} ungelesen`;
    const badge = document.createElement("span");
    badge.className = "nav-notification-badge";
    badge.setAttribute("aria-hidden", "true");
    badge.textContent = count > 99 ? "99+" : String(count);
    region.replaceChildren(srText, badge);
  } else {
    region.replaceChildren();
  }
  syncAppBadge();
}

function initNotificationMenu() {
  const menu = document.querySelector("[data-notification-menu]");
  const panel = menu?.querySelector("[data-notification-panel]");
  const popupUrl = menu?.dataset.popupUrl;
  if (!menu || !panel || !popupUrl) return;

  const accountMenu = document.querySelector(".account-menu");
  let currentStatus = "unread";
  let requestSequence = 0;

  function renderPopupHtml(html) {
    const active = document.activeElement;
    const focusInsidePanel = Boolean(active && panel.contains(active));
    const focusedFilter = focusInsidePanel
      ? active.closest?.("[data-notification-filter]")?.dataset.notificationFilter
      : null;

    const parsed = new DOMParser().parseFromString(html, "text/html");
    const popup = parsed.querySelector("[data-notification-popup]");
    if (!popup) return false;
    currentStatus = popup.dataset.status === "all" ? "all" : "unread";
    panel.replaceChildren(popup);
    updateNavNotificationCount(popup.dataset.unreadCount);

    if (focusInsidePanel) {
      const target =
        (focusedFilter && panel.querySelector(`[data-notification-filter="${focusedFilter}"]`)) ||
        panel.querySelector(".notification-popup__filter.is-active") ||
        panel.querySelector("button:not(:disabled), a[href]");
      target?.focus({ preventScroll: true });
    }
    return true;
  }

  async function loadPopup(status = currentStatus) {
    const sequence = ++requestSequence;
    panel.setAttribute("aria-busy", "true");
    try {
      const url = `${popupUrl}?${new URLSearchParams({ status })}`;
      const response = await fetch(url, {
        credentials: "same-origin",
        headers: { Accept: "text/html" },
      });
      if (!response.ok || sequence !== requestSequence) return;
      const html = await response.text();
      if (sequence !== requestSequence) return;
      if (!renderPopupHtml(html) && response.redirected) {
        window.location.assign(response.url);
      }
    } catch (_error) {
      // Keep the fallback link to /notifications/ usable when offline or temporarily unreachable.
    } finally {
      if (sequence === requestSequence) {
        panel.removeAttribute("aria-busy");
      }
    }
  }

  async function refreshPageNotificationRegions() {
    if (!document.getElementById("dashboard-body-notifications") && !document.getElementById("notification-panel")) {
      return;
    }
    try {
      const response = await fetch(window.location.href, {
        credentials: "same-origin",
        headers: { Accept: "text/html" },
      });
      if (!response.ok) return;
      const freshDocument = new DOMParser().parseFromString(await response.text(), "text/html");
      swapSoftRegions(freshDocument);
    } catch (_error) {
      // The popup itself is already up to date; ignore background sync errors.
    }
  }

  menu.addEventListener("toggle", () => {
    if (menu.open) {
      if (accountMenu?.open) accountMenu.open = false;
      loadPopup(currentStatus);
    }
  });

  document.addEventListener("click", (event) => {
    if (menu.open && !menu.contains(event.target)) {
      menu.open = false;
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && menu.open) {
      menu.open = false;
      menu.querySelector("summary")?.focus();
    }
  });

  panel.addEventListener("click", (event) => {
    const filterButton = event.target.closest("[data-notification-filter]");
    if (!filterButton) return;
    event.preventDefault();
    const nextStatus = filterButton.dataset.notificationFilter === "all" ? "all" : "unread";
    currentStatus = nextStatus;
    loadPopup(nextStatus);
  });

  panel.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-notification-popup-form]")) return;
    event.preventDefault();
    if (form.getAttribute("aria-busy") === "true") return;

    const sequence = ++requestSequence;
    form.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form, event.submitter),
        credentials: "same-origin",
        headers: { Accept: "text/html" },
      });
      if (!response.ok) {
        nativeSubmit(form, event.submitter);
        return;
      }
      const html = await response.text();
      if (sequence !== requestSequence) return;
      if (renderPopupHtml(html)) {
        refreshPageNotificationRegions();
      } else if (response.redirected) {
        window.location.assign(response.url);
      }
    } catch (_error) {
      nativeSubmit(form, event.submitter);
    } finally {
      form.removeAttribute("aria-busy");
    }
  });
}

initNotificationMenu();

// base.css locks the page while a modal dialog is open. Only a page that actually scrolls keeps its
// scrollbar's room then (scrollbar-gutter), so neither scrolling nor short pages shift sideways.
function trackPageOverflow() {
  const root = document.documentElement;
  const update = () => {
    if (root.matches(":has(dialog:modal)")) return;
    root.toggleAttribute("data-page-scrolls", root.scrollHeight > root.clientHeight);
  };
  update();
  window.addEventListener("resize", update);
  if ("ResizeObserver" in window) new ResizeObserver(update).observe(document.body);
}

trackPageOverflow();

// Popover menus anchored to their button's right edge (`data-menu-keep-in-view` on the
// <details>) flip to the left edge when that would push them past the left side of the screen,
// e.g. when a wrapping toolbar puts the button at the start of a row.
function initKeepMenusInView() {
  document.addEventListener(
    "toggle",
    (event) => {
      const menu = event.target;
      if (!(menu instanceof HTMLDetailsElement) || !menu.matches("[data-menu-keep-in-view]")) {
        return;
      }
      menu.classList.remove("is-menu-start");
      if (!menu.open) {
        return;
      }
      const list = menu.querySelector("summary + *");
      if (list && list.getBoundingClientRect().left < 8) {
        menu.classList.add("is-menu-start");
      }
    },
    true,
  );
}

initKeepMenusInView();

// Sideways-scrolling rows (`data-scroll-hint`) get `can-scroll-start`/`can-scroll-end` while
// content lies past that edge, so their CSS can fade the edge as a hint that there is more.
function initScrollHints() {
  const update = (row) => {
    const max = row.scrollWidth - row.clientWidth;
    row.classList.toggle("can-scroll-start", max > 1 && row.scrollLeft > 1);
    row.classList.toggle("can-scroll-end", max > 1 && row.scrollLeft < max - 1);
  };
  const updateAll = () => document.querySelectorAll("[data-scroll-hint]").forEach(update);
  document.addEventListener(
    "scroll",
    (event) => {
      if (event.target instanceof Element && event.target.matches("[data-scroll-hint]")) {
        update(event.target);
      }
    },
    { capture: true, passive: true },
  );
  window.addEventListener("resize", updateAll);
  document.addEventListener("lunora:soft-update", updateAll);
  if ("ResizeObserver" in window) {
    const observer = new ResizeObserver((entries) => entries.forEach((entry) => update(entry.target)));
    document.querySelectorAll("[data-scroll-hint]").forEach((row) => observer.observe(row));
  }
  // Switching a toolbar tab or showing a group changes the content width, not the row's.
  const contentChanged = new MutationObserver((records) => {
    new Set(records.map((record) => record.target.closest("[data-scroll-hint]"))).forEach((row) => row && update(row));
  });
  document
    .querySelectorAll("[data-scroll-hint]")
    .forEach((row) => contentChanged.observe(row, { attributes: true, attributeFilter: ["hidden"], subtree: true }));
  updateAll();
}

initScrollHints();

// Custom person-picker dropdown (LUNORA-76): progressively enhances select[data-person-select]
// into a searchable ARIA combobox/listbox with avatars, display names and @handles.
(() => {
  let pickerSeq = 0;

  function buildAvatar(data) {
    if (data.avatar) {
      const img = document.createElement("img");
      img.className = "person-picker-avatar";
      img.src = data.avatar;
      img.alt = "";
      return img;
    }
    const badge = document.createElement("span");
    badge.className = "person-picker-avatar is-initials";
    badge.setAttribute("aria-hidden", "true");
    badge.textContent = data.initials || "?";
    return badge;
  }

  function optionMeta(option) {
    return {
      value: option.value,
      name: option.dataset.personName || option.textContent.trim(),
      initials: option.dataset.personInitials || "",
      avatar: option.dataset.personAvatar || "",
      subtitle: option.dataset.personSubtitle || "",
      isEmpty: option.value === "",
    };
  }

  function accessibleLabelFor(select) {
    const aria = select.getAttribute("aria-label");
    if (aria) return aria;
    if (select.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(select.id)}"]`);
      if (explicit) return explicit.textContent.trim();
    }
    const parentLabel = select.closest("label");
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll("select, input, textarea, .person-picker").forEach((el) => el.remove());
      const text = clone.textContent.trim();
      if (text) return text;
    }
    return "Person auswählen";
  }

  function enhancePersonSelect(select) {
    if (select.dataset.personPickerReady === "1") return;
    select.dataset.personPickerReady = "1";
    select.classList.add("visually-hidden");
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");

    const isMultiple = select.multiple;
    const emptyOption = Array.from(select.options).find((opt) => opt.value === "");
    const uid = `person-picker-${++pickerSeq}`;
    const listboxId = `${uid}-list`;

    const root = document.createElement("div");
    root.className = "person-picker";
    if (isMultiple) root.classList.add("is-multiple");

    const control = document.createElement("div");
    control.className = "person-picker-control";

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "person-picker-trigger";
    trigger.setAttribute("role", "combobox");
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", listboxId);
    trigger.setAttribute("aria-label", accessibleLabelFor(select));

    const triggerContent = document.createElement("span");
    triggerContent.className = "person-picker-value";

    const chevron = document.createElement("i");
    chevron.className = "fa-solid fa-chevron-down person-picker-chevron";
    chevron.setAttribute("aria-hidden", "true");
    trigger.append(triggerContent, chevron);

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "person-picker-clear";
    clearBtn.setAttribute("aria-label", "Auswahl aufheben");
    clearBtn.title = "Auswahl aufheben";
    clearBtn.innerHTML = '<i class="fa-solid fa-xmark" aria-hidden="true"></i>';
    clearBtn.hidden = true;

    control.append(trigger, clearBtn);

    const menu = document.createElement("div");
    menu.className = "person-picker-menu";
    menu.hidden = true;

    const searchWrap = document.createElement("div");
    searchWrap.className = "person-picker-search-wrap";
    const searchInput = document.createElement("input");
    searchInput.type = "search";
    searchInput.className = "yf-input is-sm person-picker-search";
    searchInput.placeholder = "Person suchen …";
    searchInput.setAttribute("aria-label", "Person suchen");
    searchInput.autocomplete = "off";
    searchWrap.append(searchInput);

    const selfId = select.dataset.personSelf || "";
    const selfBtn = document.createElement("button");
    selfBtn.type = "button";
    selfBtn.className = "person-picker-self";
    selfBtn.hidden = true;
    selfBtn.addEventListener("mousedown", (event) => {
      event.preventDefault();
      if (selfId) chooseValue(selfId);
    });

    const list = document.createElement("ul");
    list.id = listboxId;
    list.className = "person-picker-list";
    list.setAttribute("role", "listbox");
    if (isMultiple) list.setAttribute("aria-multiselectable", "true");

    const emptyNotice = document.createElement("p");
    emptyNotice.className = "person-picker-empty";
    emptyNotice.textContent = "Keine Person gefunden.";
    emptyNotice.hidden = true;

    menu.append(searchWrap, selfBtn, list, emptyNotice);
    root.append(control, menu);
    select.insertAdjacentElement("afterend", root);

    let activeIndex = -1;

    function visibleItems() {
      return Array.from(list.querySelectorAll('[role="option"]:not([hidden])'));
    }

    function setActive(index) {
      const items = visibleItems();
      items.forEach((item) => item.classList.remove("is-active"));
      if (!items.length || index < 0) {
        activeIndex = -1;
        trigger.removeAttribute("aria-activedescendant");
        return;
      }
      activeIndex = (index + items.length) % items.length;
      const target = items[activeIndex];
      target.classList.add("is-active");
      trigger.setAttribute("aria-activedescendant", target.id);
      target.scrollIntoView({ block: "nearest" });
    }

    function renderOptions() {
      list.innerHTML = "";
      Array.from(select.options).forEach((opt, idx) => {
        const meta = optionMeta(opt);
        const li = document.createElement("li");
        li.id = `${uid}-opt-${idx}`;
        li.className = "person-picker-option";
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", opt.selected ? "true" : "false");
        li.dataset.value = meta.value;
        li.dataset.search = normalizeCommandText(`${meta.name} ${meta.subtitle}`);

        if (meta.isEmpty) {
          const icon = document.createElement("span");
          icon.className = "person-picker-avatar is-empty";
          icon.setAttribute("aria-hidden", "true");
          icon.innerHTML = '<i class="fa-solid fa-user-slash"></i>';
          const copy = document.createElement("span");
          copy.className = "person-picker-copy";
          const title = document.createElement("strong");
          title.textContent = meta.name || "Nicht zugewiesen";
          copy.append(title);
          li.append(icon, copy);
        } else {
          const copy = document.createElement("span");
          copy.className = "person-picker-copy";
          const title = document.createElement("strong");
          title.textContent = meta.name;
          copy.append(title);
          if (meta.subtitle) {
            const sub = document.createElement("small");
            sub.textContent = meta.subtitle;
            copy.append(sub);
          }
          li.append(buildAvatar(meta), copy);
        }

        const check = document.createElement("i");
        check.className = "fa-solid fa-check person-picker-check";
        check.setAttribute("aria-hidden", "true");
        li.append(check);

        li.addEventListener("mousedown", (event) => {
          event.preventDefault();
          chooseValue(meta.value);
        });
        list.append(li);
      });
    }

    function renderTrigger() {
      triggerContent.innerHTML = "";
      const selected = Array.from(select.selectedOptions);
      if (isMultiple) {
        const people = selected.filter((opt) => opt.value !== "");
        if (!people.length) {
          const placeholder = document.createElement("span");
          placeholder.className = "person-picker-placeholder";
          placeholder.textContent = emptyOption?.textContent.trim() || "Personen wählen …";
          triggerContent.append(placeholder);
        } else {
          people.forEach((opt) => {
            const meta = optionMeta(opt);
            const chip = document.createElement("span");
            chip.className = "person-picker-chip";
            const label = document.createElement("span");
            label.textContent = meta.name;
            const rm = document.createElement("button");
            rm.type = "button";
            rm.className = "person-picker-chip-remove";
            rm.setAttribute("aria-label", `${meta.name} entfernen`);
            rm.innerHTML = '<i class="fa-solid fa-xmark" aria-hidden="true"></i>';
            rm.addEventListener("click", (event) => {
              event.stopPropagation();
              opt.selected = false;
              select.dispatchEvent(new Event("change", { bubbles: true }));
              renderTrigger();
              renderOptions();
            });
            chip.append(buildAvatar(meta), label, rm);
            triggerContent.append(chip);
          });
        }
        clearBtn.hidden = true;
      } else {
        const current = selected[0] || select.options[0];
        if (!current || current.value === "") {
          const placeholder = document.createElement("span");
          placeholder.className = "person-picker-placeholder";
          placeholder.textContent = current?.textContent.trim() || "Nicht zugewiesen";
          triggerContent.append(placeholder);
          clearBtn.hidden = true;
        } else {
          const meta = optionMeta(current);
          const nameSpan = document.createElement("span");
          nameSpan.className = "person-picker-name";
          nameSpan.textContent = meta.name;
          triggerContent.append(buildAvatar(meta), nameSpan);
          clearBtn.hidden = !emptyOption;
        }
      }
    }

    function filterOptions(query) {
      const needle = normalizeCommandText(query.trim());
      let shown = 0;
      list.querySelectorAll('[role="option"]').forEach((li) => {
        const matches = !needle || (li.dataset.search || "").includes(needle);
        li.hidden = !matches;
        if (matches) shown += 1;
      });
      emptyNotice.hidden = shown > 0;
      setActive(shown > 0 ? 0 : -1);
    }

    function renderSelfShortcut() {
      const selfOpt = selfId ? Array.from(select.options).find((opt) => opt.value === selfId) : null;
      if (!selfOpt || selfOpt.selected || isMultiple) {
        selfBtn.hidden = true;
        return;
      }
      const meta = optionMeta(selfOpt);
      selfBtn.innerHTML = "";
      const text = document.createElement("span");
      text.textContent = "Mir zuweisen";
      selfBtn.append(buildAvatar(meta), text);
      selfBtn.hidden = false;
    }

    function openMenu() {
      if (!menu.hidden) return;
      document.querySelectorAll(".person-picker.is-open").forEach((other) => {
        if (other !== root) other.dispatchEvent(new CustomEvent("person-picker:close"));
      });
      renderOptions();
      renderSelfShortcut();
      searchInput.value = "";
      filterOptions("");
      menu.hidden = false;
      root.classList.add("is-open");
      root.dataset.refreshPaused = "";
      trigger.setAttribute("aria-expanded", "true");
      window.requestAnimationFrame(() => searchInput.focus());
    }

    function closeMenu(returnFocus = false) {
      if (menu.hidden) return;
      menu.hidden = true;
      root.classList.remove("is-open");
      delete root.dataset.refreshPaused;
      trigger.setAttribute("aria-expanded", "false");
      trigger.removeAttribute("aria-activedescendant");
      activeIndex = -1;
      if (returnFocus) trigger.focus();
    }

    function chooseValue(value) {
      if (isMultiple) {
        const opt = Array.from(select.options).find((item) => item.value === value);
        if (opt) opt.selected = !opt.selected;
        renderTrigger();
        renderOptions();
        filterOptions(searchInput.value);
        select.dispatchEvent(new Event("change", { bubbles: true }));
      } else {
        const changed = select.value !== value;
        select.value = value;
        renderTrigger();
        closeMenu(true);
        if (changed) {
          select.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }
    }

    root.addEventListener("person-picker:close", () => closeMenu(false));

    trigger.addEventListener("click", () => {
      if (menu.hidden) openMenu();
      else closeMenu(false);
    });

    trigger.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openMenu();
      }
    });

    clearBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      if (!emptyOption) return;
      chooseValue("");
    });

    searchInput.addEventListener("input", () => filterOptions(searchInput.value));

    searchInput.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setActive(activeIndex + 1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        setActive(activeIndex - 1);
      } else if (event.key === "Enter") {
        event.preventDefault();
        const items = visibleItems();
        if (items[activeIndex]) chooseValue(items[activeIndex].dataset.value);
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeMenu(true);
      }
    });

    renderTrigger();
  }

  function initPersonPickers() {
    document.querySelectorAll("select[data-person-select]").forEach(enhancePersonSelect);
  }

  document.addEventListener("click", (event) => {
    document.querySelectorAll(".person-picker.is-open").forEach((picker) => {
      if (!picker.contains(event.target)) {
        picker.dispatchEvent(new CustomEvent("person-picker:close"));
      }
    });
  });

  document.addEventListener("lunora:soft-update", initPersonPickers);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initPersonPickers);
  } else {
    initPersonPickers();
  }
})();

// Icon dropdowns (LUNORA-82): progressively enhance select[data-icon-select] (ticket type,
// priority, status, label color) into a select-only ARIA combobox whose options and closed
// control show each option's colored mark (data-icon-wrap/data-icon, app/services/ticket_icons.py).
// The <select> stays the form field: choosing sets its value and fires "change", so filter forms
// and data-submit-on-change keep submitting themselves.
(() => {
  let seq = 0;
  // The select whose choice a soft update may re-render: its new control gets the focus back.
  let refocusId = "";

  function labelFor(select) {
    const aria = select.getAttribute("aria-label");
    if (aria) return aria;
    if (select.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(select.id)}"]`);
      if (explicit) return explicit.textContent.trim();
    }
    const parentLabel = select.closest("label");
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll("select, .icon-select").forEach((el) => el.remove());
      const text = clone.textContent.trim();
      if (text) return text;
    }
    return "Auswahl";
  }

  function buildMark(option, withPlaceholder) {
    const mark = document.createElement("span");
    mark.className = "icon-select-mark";
    mark.setAttribute("aria-hidden", "true");
    const wrapClass = option?.dataset.iconWrap;
    if (wrapClass) {
      const wrap = document.createElement("span");
      wrap.className = wrapClass;
      if (option.dataset.icon) {
        const icon = document.createElement("i");
        icon.className = option.dataset.icon;
        wrap.append(icon);
      }
      mark.append(wrap);
    } else if (!withPlaceholder) {
      return null;
    }
    return mark;
  }

  function enhance(select) {
    if (select.dataset.iconSelectReady === "1" || select.multiple) return;
    select.dataset.iconSelectReady = "1";
    const uid = `icon-select-${++seq}`;
    const hasMarks = [...select.options].some((option) => option.dataset.iconWrap);

    const root = document.createElement("div");
    root.className = "icon-select";
    if (select.classList.contains("is-auto")) root.classList.add("is-auto");

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.id = select.id ? `${select.id}-control` : `${uid}-control`;
    trigger.className = "icon-select-trigger";
    ["yf-select", "is-sm"].forEach((name) => {
      if (select.classList.contains(name)) trigger.classList.add(name);
    });
    trigger.setAttribute("role", "combobox");
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", `${uid}-list`);
    trigger.setAttribute("aria-label", labelFor(select));
    trigger.disabled = select.disabled;
    const value = document.createElement("span");
    value.className = "icon-select-value";
    const chevron = document.createElement("i");
    chevron.className = "fa-solid fa-chevron-down icon-select-chevron";
    chevron.setAttribute("aria-hidden", "true");
    trigger.append(value, chevron);

    const list = document.createElement("ul");
    list.id = `${uid}-list`;
    list.className = "icon-select-menu";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", labelFor(select));
    list.tabIndex = -1;
    list.hidden = true;

    root.append(trigger, list);
    select.insertAdjacentElement("afterend", root);
    select.classList.add("visually-hidden");
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");

    let active = -1;
    let typed = "";
    let typedAt = 0;

    const options = () => [...select.options];
    const items = () => [...list.children];

    function renderValue() {
      const current = select.selectedOptions[0] || select.options[0];
      value.replaceChildren();
      const mark = buildMark(current, false);
      if (mark) value.append(mark);
      const text = document.createElement("span");
      text.className = "icon-select-text";
      text.textContent = current ? current.textContent.trim() : "";
      value.append(text);
      trigger.disabled = select.disabled;
    }

    function renderList() {
      list.replaceChildren(
        ...options().map((option, index) => {
          const item = document.createElement("li");
          item.id = `${uid}-opt-${index}`;
          item.className = "icon-select-option";
          item.setAttribute("role", "option");
          item.setAttribute("aria-selected", option.selected ? "true" : "false");
          if (option.disabled) item.setAttribute("aria-disabled", "true");
          const mark = buildMark(option, hasMarks);
          if (mark) item.append(mark);
          const text = document.createElement("span");
          text.className = "icon-select-text";
          text.textContent = option.textContent.trim();
          const check = document.createElement("i");
          check.className = "fa-solid fa-check icon-select-check";
          check.setAttribute("aria-hidden", "true");
          item.append(text, check);
          return item;
        }),
      );
    }

    function setActive(index) {
      const all = items();
      if (!all.length) return;
      active = Math.max(0, Math.min(all.length - 1, index));
      all.forEach((item, i) => item.classList.toggle("is-active", i === active));
      trigger.setAttribute("aria-activedescendant", all[active].id);
      all[active].scrollIntoView({ block: "nearest" });
    }

    function place() {
      root.classList.remove("is-above", "is-end");
      const rect = trigger.getBoundingClientRect();
      const menu = list.getBoundingClientRect();
      if (rect.bottom + menu.height + 8 > window.innerHeight && rect.top > menu.height + 8) {
        root.classList.add("is-above");
      }
      if (rect.left + menu.width > window.innerWidth - 8) root.classList.add("is-end");
    }

    function open() {
      if (!list.hidden || trigger.disabled) return;
      document.dispatchEvent(new CustomEvent("icon-select:close-others", { detail: root }));
      renderList();
      list.hidden = false;
      root.classList.add("is-open");
      root.dataset.refreshPaused = "";
      trigger.setAttribute("aria-expanded", "true");
      place();
      setActive(Math.max(0, select.selectedIndex));
    }

    function close() {
      if (list.hidden) return;
      list.hidden = true;
      root.classList.remove("is-open");
      delete root.dataset.refreshPaused;
      trigger.setAttribute("aria-expanded", "false");
      trigger.removeAttribute("aria-activedescendant");
      active = -1;
    }

    function choose(index) {
      const option = options()[index];
      if (!option || option.disabled) return;
      close();
      trigger.focus();
      if (select.selectedIndex === index) return;
      select.selectedIndex = index;
      renderValue();
      refocusId = trigger.id;
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    // First option starting with the typed letters, searching on from the active one.
    function typeahead(key) {
      const now = Date.now();
      typed = now - typedAt > 700 ? key : typed + key;
      typedAt = now;
      const needle = normalizeCommandText(typed);
      const all = options();
      const start = typed.length === 1 ? active + 1 : Math.max(active, 0);
      for (let step = 0; step < all.length; step += 1) {
        const index = (start + step) % all.length;
        if (normalizeCommandText(all[index].textContent.trim()).startsWith(needle)) return index;
      }
      return -1;
    }

    trigger.addEventListener("click", () => {
      if (list.hidden) open();
      else close();
    });

    trigger.addEventListener("keydown", (event) => {
      const isOpen = !list.hidden;
      const count = select.options.length;
      if (!isOpen) {
        if (["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) {
          event.preventDefault();
          open();
        } else if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          open();
          setActive(event.key === "Home" ? 0 : count - 1);
        } else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
          const match = typeahead(event.key);
          if (match >= 0) {
            event.preventDefault();
            open();
            setActive(match);
          }
        }
        return;
      }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setActive(active + 1);
      } else if (event.key === "ArrowUp" && event.altKey) {
        event.preventDefault();
        choose(active);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        setActive(active - 1);
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        setActive(event.key === "Home" ? 0 : count - 1);
      } else if (event.key === "PageDown" || event.key === "PageUp") {
        event.preventDefault();
        setActive(active + (event.key === "PageDown" ? 10 : -10));
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(active);
      } else if (event.key === "Escape") {
        // Only the listbox closes, not a dialog around it.
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === "Tab") {
        close();
      } else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const match = typeahead(event.key);
        if (match >= 0) setActive(match);
      }
    });

    trigger.addEventListener("blur", () => close());
    // Keep the focus on the control while an option is clicked.
    list.addEventListener("mousedown", (event) => event.preventDefault());
    list.addEventListener("click", (event) => {
      const item = event.target.closest('[role="option"]');
      if (item) choose(items().indexOf(item));
    });

    // A label around or for the select focuses the control instead of the hidden select.
    const label =
      select.closest("label") || (select.id ? document.querySelector(`label[for="${CSS.escape(select.id)}"]`) : null);
    label?.addEventListener("click", (event) => {
      if (root.contains(event.target)) return;
      event.preventDefault();
      trigger.focus();
    });

    // Scripts and form resets that change the select directly.
    select.addEventListener("change", renderValue);
    select.form?.addEventListener("reset", () => setTimeout(renderValue, 0));
    document.addEventListener("icon-select:close-others", (event) => {
      if (event.detail !== root) close();
    });

    renderValue();
  }

  function init() {
    document.querySelectorAll("select[data-icon-select]").forEach(enhance);
    if (refocusId) {
      const control = document.getElementById(refocusId);
      const lost =
        !document.activeElement ||
        document.activeElement === document.body ||
        document.activeElement.matches("[data-soft-region]");
      if (control && lost) control.focus({ preventScroll: true });
    }
  }

  document.addEventListener("lunora:soft-update", () => {
    init();
    refocusId = "";
  });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
