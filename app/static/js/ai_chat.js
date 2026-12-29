// The AI chat page (LUNORA-185): sends a message and shows the answer. The HTML of a turn (question and
// answer) comes from the server, whose Markdown renderer escapes everything the model wrote. The server
// keeps the question before it asks the model, so an answer that got lost on the way here (page left,
// phone locked, no network) is asked for again until it is there.
(() => {
  const chat = document.querySelector("[data-ai-chat]");
  if (!chat) return;
  const log = chat.querySelector("[data-ai-chat-log]");
  const form = chat.querySelector("[data-ai-chat-form]");
  const input = chat.querySelector("[data-ai-chat-input]");
  const button = form.querySelector("button[type='submit']");
  const status = chat.querySelector("[data-ai-chat-status]");
  let busy = false;

  const element = (tag, className, text = "") => {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  };
  const scrollToEnd = () => {
    log.scrollTop = log.scrollHeight;
  };
  const fitInput = () => {
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight + input.offsetHeight - input.clientHeight}px`;
  };

  // Pictures waiting to be sent, with the object URLs of their previews.
  const previews = chat.querySelector("[data-ai-chat-previews]");
  const fileInput = chat.querySelector("[data-ai-chat-files]");
  const maxImages = Number(chat.dataset.maxImages);
  let pictures = [];

  const showPictures = () => {
    previews.replaceChildren(
      ...pictures.map((picture, index) => {
        const item = document.createElement("li");
        const image = document.createElement("img");
        image.src = picture.url;
        image.alt = `Bild ${index + 1}`;
        const remove = element("button", "ai-chat__remove");
        remove.type = "button";
        remove.setAttribute("aria-label", `Bild ${index + 1} entfernen`);
        remove.append(element("i", "fa-solid fa-xmark"));
        remove.addEventListener("click", () => {
          URL.revokeObjectURL(picture.url);
          pictures = pictures.filter((other) => other !== picture);
          showPictures();
          input.focus();
        });
        item.append(image, remove);
        return item;
      }),
    );
    previews.hidden = !pictures.length;
  };

  const addPictures = (files) => {
    status.textContent = "";
    [...files].forEach((file) => {
      if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
        status.textContent = "Nur Bilder als JPG, PNG oder WebP gehen.";
      } else if (file.size > Number(chat.dataset.imageBytes)) {
        status.textContent = "Das Bild ist zu groß, höchstens 8 MB gehen.";
      } else if (pictures.length >= maxImages) {
        status.textContent = `Mehr als ${maxImages} Bilder auf einmal gehen nicht.`;
      } else {
        pictures.push({ file, url: URL.createObjectURL(file) });
      }
    });
    showPictures();
    input.focus();
  };

  // What is left today comes along with every answer, also with a refusal; empty with an own API key.
  const quota = chat.querySelector("[data-ai-chat-quota]");
  const showQuota = (data) => {
    if (quota && data?.quota?.trim()) quota.innerHTML = data.quota;
  };

  const setBusy = (value) => {
    busy = value;
    button.disabled = value;
  };

  const waiting = () => element("div", "ai-chat__waiting", "Denkt nach …");

  // Shown at once, until the server's markup of the turn replaces it.
  const showQuestion = (text, sent) => {
    const turn = element("div", "ai-chat__turn");
    const question = element("div", "ai-chat__message is-user");
    question.append(element("span", "visually-hidden", "Du:"));
    if (sent.length) {
      const images = element("div", "ai-chat__images");
      sent.forEach((picture) => {
        const image = document.createElement("img");
        image.src = picture.url;
        image.alt = "Mitgeschicktes Bild";
        images.append(image);
      });
      question.append(images);
    }
    if (text) question.append(element("p", "", text));
    turn.append(question, waiting());
    log.append(turn);
    return turn;
  };

  const request = async (url, options = {}) => {
    const response = await fetch(url, {
      ...options,
      headers: {
        "X-CSRFToken": document.querySelector("meta[name='csrf-token']").content,
        Accept: "application/json",
      },
    });
    if (response.redirected || response.status === 404) {
      // Signed out, or the chat was deleted meanwhile: the reload leads to the right page.
      window.location.reload();
      return new Promise(() => {});
    }
    return response.json();
  };
  const loadState = () => request(`${chat.dataset.stateUrl}?chat=${chat.dataset.chat}`).catch(() => null);
  const pause = (milliseconds) => new Promise((resolve) => window.setTimeout(resolve, milliseconds));

  // A chat gets its address with its first question; the list and the menu then know it, too.
  const openChat = async (data) => {
    if (chat.dataset.chat === String(data.chat)) return;
    chat.dataset.chat = data.chat;
    window.history.replaceState(window.history.state, "", data.url);
    try {
      const page = await (await fetch(data.url)).text();
      window.lunoraSwapSoftRegions(new DOMParser().parseFromString(page, "text/html"), { keepFlash: true });
    } catch (_error) {
      // The list is up to date again on the next page.
    }
  };

  // Puts the server's markup of a turn in place and waits on while its answer is on the way.
  const showTurn = async (data, node) => {
    openChat(data);
    let state = data;
    while (state.pending) {
      await pause(2000);
      if (!chat.isConnected) return;
      const next = await loadState();
      if (next?.turn) state = next;
    }
    const template = document.createElement("template");
    template.innerHTML = state.html;
    node.replaceWith(template.content.firstElementChild);
    showQuota(state);
    setBusy(false);
    scrollToEnd();
  };

  const send = async (text, retried = null) => {
    if (busy || (!retried && !text && !pictures.length)) return;
    setBusy(true);
    status.textContent = "";
    chat.querySelector("[data-ai-chat-empty]").hidden = true;
    const retryButton = retried?.querySelector("[data-ai-chat-retry]");
    log.querySelectorAll("[data-ai-chat-retry], .is-refused").forEach((node) => node.remove());
    const body = new FormData();
    body.append("chat", chat.dataset.chat);
    const known = log.querySelector(".ai-chat__turn:last-child")?.dataset.turn;
    let sent = [];
    let node = retried;
    if (retried) {
      body.append("retry", "1");
      retried.querySelector(".is-error").replaceWith(waiting());
    } else {
      sent = pictures;
      pictures = [];
      showPictures();
      body.append("message", text);
      sent.forEach((picture) => body.append("images", picture.file));
      node = showQuestion(text, sent);
      input.value = "";
      fitInput();
    }
    scrollToEnd();

    let data = await request(chat.dataset.sendUrl, { method: "POST", body }).catch(() => null);
    // No readable answer: the question may have arrived all the same.
    for (let attempt = 0; !data && attempt < 3; attempt += 1) {
      await pause(1500);
      const state = await loadState();
      const isOurs = retried
        ? String(state?.turn) === known
        : String(state?.turn) !== known && state?.question?.replaceAll("\r\n", "\n") === text;
      if (state?.turn && isOurs) data = state;
      else if (state) break;
    }
    if (!chat.isConnected) return;
    if (data?.html) {
      await showTurn(data, node);
      if (!retried) input.focus();
      return;
    }

    // Nothing was kept, so the question goes back into the field.
    showQuota(data);
    const refused = element(
      "div",
      `ai-chat__message is-error${retried ? "" : " is-refused"}`,
      data?.error || "Keine Verbindung. Versuch es gleich noch einmal.",
    );
    refused.setAttribute("role", "alert");
    if (retried) {
      refused.append(element("br", ""), retryButton);
      node.querySelector(".ai-chat__waiting").replaceWith(refused);
    } else {
      node.replaceWith(refused);
      if (!input.value) input.value = text;
      pictures = [...sent, ...pictures].slice(0, maxImages);
      showPictures();
      fitInput();
      input.focus();
    }
    setBusy(false);
    scrollToEnd();
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    send(input.value.trim());
  });
  input.addEventListener("input", fitInput);
  input.addEventListener("keydown", (event) => {
    // Enter sends, Shift+Enter breaks the line; touch keyboards keep Enter for line breaks.
    const isTouch = window.matchMedia("(pointer: coarse)").matches;
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || isTouch) return;
    event.preventDefault();
    form.requestSubmit();
  });
  chat.querySelector("[data-ai-chat-add-image]").addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    addPictures(fileInput.files);
    fileInput.value = "";
  });
  input.addEventListener("paste", (event) => {
    // Text copied from office apps brings a picture of itself along: then the text counts.
    if (!event.clipboardData.files.length || event.clipboardData.types.includes("text/plain")) return;
    event.preventDefault();
    addPictures(event.clipboardData.files);
  });
  const hasFiles = (event) => event.dataTransfer?.types.includes("Files");
  chat.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    chat.classList.add("is-dropping");
  });
  chat.addEventListener("dragleave", (event) => {
    if (!chat.contains(event.relatedTarget)) chat.classList.remove("is-dropping");
  });
  chat.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    chat.classList.remove("is-dropping");
    addPictures(event.dataTransfer.files);
  });

  // Speech input: the recording is written down on the server and only fills the field, so a
  // misheard word can be corrected before sending. The formats are those of the voice messages.
  const voiceButton = chat.querySelector("[data-ai-chat-voice]");
  const voiceFormat =
    navigator.mediaDevices?.getUserMedia && typeof window.MediaRecorder === "function"
      ? [
          ["audio/webm;codecs=opus", "webm"],
          ["audio/webm", "webm"],
          ["audio/ogg;codecs=opus", "ogg"],
          ["audio/mp4", "m4a"],
        ].find(([type]) => MediaRecorder.isTypeSupported(type))
      : null;
  const maxSeconds = Number(chat.dataset.speechSeconds);
  let recorder = null;
  let discard = false;

  const transcribe = async (blob, extension) => {
    status.textContent = "Schreibt mit …";
    voiceButton.disabled = true;
    const body = new FormData();
    body.append("audio", blob, `aufnahme.${extension}`);
    const data = await request(chat.dataset.transcribeUrl, { method: "POST", body }).catch(() => null);
    voiceButton.disabled = false;
    showQuota(data);
    if (!data?.ok) {
      status.textContent = data?.error || "Das hat nicht geklappt. Versuch es noch einmal.";
      return;
    }
    status.textContent = "";
    input.value = [input.value.trimEnd(), data.text].filter(Boolean).join(" ").slice(0, input.maxLength);
    fitInput();
    input.focus();
  };

  const record = async () => {
    voiceButton.disabled = true;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (_error) {
      status.textContent = "Ohne Zugriff auf das Mikrofon geht die Spracheingabe nicht.";
      return;
    } finally {
      voiceButton.disabled = false;
    }
    const [mimeType, extension] = voiceFormat;
    const chunks = [];
    const startedAt = Date.now();
    recorder = new MediaRecorder(stream, { mimeType, audioBitsPerSecond: 32000 });
    discard = false;
    const showTime = () => {
      const seconds = Math.floor((Date.now() - startedAt) / 1000);
      const time = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
      voiceButton.dataset.time = time;
      if (seconds >= maxSeconds) recorder?.stop();
    };
    const timer = window.setInterval(showTime, 250);
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data.size) chunks.push(event.data);
    });
    recorder.addEventListener("stop", () => {
      window.clearInterval(timer);
      stream.getTracks().forEach((track) => track.stop());
      recorder = null;
      voiceButton.setAttribute("aria-pressed", "false");
      status.textContent = "";
      if (!discard && chunks.length) transcribe(new Blob(chunks, { type: mimeType.split(";")[0] }), extension);
    });
    recorder.start();
    showTime();
    voiceButton.setAttribute("aria-pressed", "true");
    status.textContent = "Hört zu. Zum Beenden noch einmal tippen.";
  };

  if (voiceButton && voiceFormat) {
    voiceButton.hidden = false;
    voiceButton.addEventListener("click", () => (recorder ? recorder.stop() : record()));
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !recorder) return;
      discard = true;
      recorder.stop();
    });
  }

  chat.querySelectorAll("[data-ai-chat-example]").forEach((example) => {
    example.addEventListener("click", () => send(example.textContent.trim()));
  });
  log.addEventListener("click", (event) => {
    const retry = event.target.closest("[data-ai-chat-retry]");
    if (retry) send("", retry.closest(".ai-chat__turn"));
  });

  // Back on a page whose question is still being answered.
  const pending = log.querySelector("[data-pending]");
  if (pending) {
    setBusy(true);
    showTurn({ chat: chat.dataset.chat, pending: true }, pending);
  }

  scrollToEnd();
})();
