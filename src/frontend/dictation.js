function createDictation(button, question, status, text, isBusy, onStateChange) {
  let recognizer = null;
  let epoch = 0;
  let timer;
  let message = "";
  let action = "speak";
  let checking = false;

  function refresh() {
    button.disabled = isBusy() || checking;
    button.setAttribute("aria-pressed", String(Boolean(recognizer)));
    const label = text(recognizer ? "stop" : action);
    button.title = label;
    button.setAttribute("aria-label", label);
    button.dataset.action = action === "downloadVoice" ? "download" : "speak";
    status.textContent = text(message);
    onStateChange(Boolean(recognizer));
  }

  function reset() {
    epoch += 1;
    checking = false;
    message = "";
    action = "speak";
    clearTimeout(timer);
    const active = recognizer;
    recognizer = null;
    if (active) {
      try { active.abort(); } catch { /* The browser may have ended recognition. */ }
    }
    refresh();
  }

  function stop() {
    try { recognizer?.stop(); } catch { reset(); }
  }

  async function activate() {
    if (recognizer) {
      stop();
      return;
    }
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!window.isSecureContext || !Recognition || typeof Recognition.available !== "function") {
      message = "voiceUnsupported";
      refresh();
      return;
    }
    const candidate = new Recognition();
    if (!("processLocally" in candidate)) {
      message = "voiceUnsupported";
      refresh();
      return;
    }
    const requested = ++epoch;
    const options = {langs: [text("speechLocale")], processLocally: true};
    const installing = action === "downloadVoice";
    checking = true;
    message = installing ? "voiceDownloading" : "checkingVoice";
    refresh();
    try {
      if (installing) {
        const installed = typeof Recognition.install === "function" && await Recognition.install(options);
        if (requested !== epoch) return;
        action = installed ? "speak" : "downloadVoice";
        message = installed ? "voiceDownloaded" : "voiceUnsupported";
        return;
      }
      const availability = await Recognition.available(options);
      if (requested !== epoch) return;
      if (availability !== "available") {
        if (["downloadable", "downloading"].includes(availability) && typeof Recognition.install === "function") {
          action = "downloadVoice";
          message = "voicePackNeeded";
        } else message = "voiceUnsupported";
        return;
      }

      let transcript = "";
      recognizer = candidate;
      candidate.lang = options.langs[0];
      candidate.processLocally = true;
      candidate.continuous = false;
      candidate.interimResults = false;
      message = "starting";
      candidate.onstart = () => {
        if (requested !== epoch) return;
        message = "listening";
        refresh();
      };
      candidate.onresult = (event) => {
        if (requested !== epoch) return;
        transcript = Array.from(event.results)
          .filter((item) => item.isFinal).map((item) => item[0].transcript.trim()).join(" ");
      };
      candidate.onerror = (event) => {
        if (requested !== epoch) return;
        message = ["not-allowed", "service-not-allowed"].includes(event.error) ? "voiceDenied" : "voiceFailed";
        refresh();
      };
      candidate.onend = () => {
        if (requested !== epoch) return;
        clearTimeout(timer);
        recognizer = null;
        if (transcript) {
          question.value = [question.value.trimEnd(), transcript].filter(Boolean).join(" ");
          question.dispatchEvent(new Event("input"));
          message = "voiceReview";
          question.focus();
        } else if (!["voiceDenied", "voiceFailed"].includes(message)) {
          message = "voiceFailed";
        }
        refresh();
      };
      candidate.start();
      timer = setTimeout(stop, 45000);
    } catch {
      if (requested !== epoch) return;
      recognizer = null;
      message = "voiceFailed";
    } finally {
      if (requested === epoch) {
        checking = false;
        refresh();
      }
    }
  }

  button.addEventListener("click", activate);
  window.addEventListener("pagehide", reset);
  return {
    refresh,
    reset,
    notice(key) {
      message = key;
      refresh();
    },
  };
}
