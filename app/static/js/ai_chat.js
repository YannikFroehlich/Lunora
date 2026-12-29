// The AI chat page (LUNORA-185): sends a message and appends the answer. The answer's HTML comes
// from the server's own Markdown renderer, which escapes everything the model wrote.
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

  const addMessage = (role, speaker) => {
    const message = element("div", `ai-chat__message is-${role}`);
    message.append(element("span", "visually-hidden", speaker));
    log.append(message);
    return message;
  };

  const addAnswer = (data) => {
    const message = addMessage("assistant", "Assistent:");
    const text = element("div", "ai-chat__text");
    text.innerHTML = data.html;
    message.append(text);
    if (data.actions.length) {
      const list = element("ul", "ai-chat__actions");
      list.setAttribute("aria-label", "Erledigt");
      data.actions.forEach((action) => {
        const item = document.createElement("li");
        item.innerHTML = action;
        list.append(item);
      });
      message.append(list);
    }
  };

  const send = async (text) => {
    if (busy || (!text && !pictures.length)) return;
    busy = true;
    button.disabled = true;
    chat.querySelector("[data-ai-chat-empty]").hidden = true;
    log.querySelectorAll(".is-error").forEach((node) => node.remove());
    const question = addMessage("user", "Du:");
    const sent = pictures;
    pictures = [];
    showPictures();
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
    status.textContent = "";
    input.value = "";
    fitInput();
    const waiting = element("div", "ai-chat__waiting", "Denkt nach …");
    log.append(waiting);
    scrollToEnd();

    const body = new FormData();
    body.append("message", text);
    sent.forEach((picture) => body.append("images", picture.file));
    let error = "Keine Verbindung. Versuch es gleich noch einmal.";
    let data;
    try {
      const response = await fetch(chat.dataset.sendUrl, {
        method: "POST",
        headers: {
          "X-CSRFToken": document.querySelector("meta[name='csrf-token']").content,
          Accept: "application/json",
        },
        body,
      });
      if (response.redirected) {
        // Signed out meanwhile: the reload leads to the login page.
        window.location.reload();
        return;
      }
      error = "Das hat nicht geklappt. Versuch es gleich noch einmal.";
      data = await response.json();
    } catch (_error) {
      data = null;
    }

    waiting.remove();
    showQuota(data);
    if (data?.ok) {
      addAnswer(data);
      chat.querySelector("[data-ai-chat-clear]").hidden = false;
    } else {
      // The question goes back into the field, so nothing typed is lost.
      question.remove();
      const failed = element("div", "ai-chat__message is-error", data?.error || error);
      failed.setAttribute("role", "alert");
      log.append(failed);
      if (!input.value) input.value = text;
      pictures = [...sent, ...pictures].slice(0, maxImages);
      showPictures();
      fitInput();
    }
    busy = false;
    button.disabled = false;
    scrollToEnd();
    input.focus();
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
    let data = null;
    try {
      const response = await fetch(chat.dataset.transcribeUrl, {
        method: "POST",
        headers: {
          "X-CSRFToken": document.querySelector("meta[name='csrf-token']").content,
          Accept: "application/json",
        },
        body,
      });
      if (response.redirected) {
        window.location.reload();
        return;
      }
      data = await response.json();
    } catch (_error) {
      // Reported below.
    }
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

  scrollToEnd();
})();
