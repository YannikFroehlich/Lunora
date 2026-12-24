// The AI chat page (LUNORA-185): sends a message and appends the answer. The answer's HTML comes
// from the server's own Markdown renderer, which escapes everything the model wrote.
(() => {
  const chat = document.querySelector("[data-ai-chat]");
  if (!chat) return;
  const log = chat.querySelector("[data-ai-chat-log]");
  const form = chat.querySelector("[data-ai-chat-form]");
  const input = chat.querySelector("[data-ai-chat-input]");
  const button = form.querySelector("button");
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
    if (busy || !text) return;
    busy = true;
    button.disabled = true;
    chat.querySelector("[data-ai-chat-empty]").hidden = true;
    log.querySelectorAll(".is-error").forEach((node) => node.remove());
    const question = addMessage("user", "Du:");
    question.append(element("p", "", text));
    input.value = "";
    fitInput();
    const waiting = element("div", "ai-chat__waiting", "Denkt nach …");
    log.append(waiting);
    scrollToEnd();

    let error = "Keine Verbindung. Versuch es gleich noch einmal.";
    let data;
    try {
      const response = await fetch(chat.dataset.sendUrl, {
        method: "POST",
        headers: {
          "X-CSRFToken": document.querySelector("meta[name='csrf-token']").content,
          Accept: "application/json",
        },
        body: new URLSearchParams({ message: text }),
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
  chat.querySelectorAll("[data-ai-chat-example]").forEach((example) => {
    example.addEventListener("click", () => send(example.textContent.trim()));
  });

  scrollToEnd();
})();
