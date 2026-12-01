function mountBench() {
  const host = document.getElementById("bench-top");
  const template = host?.querySelector("#bench-template");
  if (!template) return false;
  const shadow = host.attachShadow({mode: "open"});
  const style = document.createElement("style");
  style.textContent = config.style;
  shadow.append(style, template.content);
  template.remove();
  const root = shadow.getElementById("tax-bench");

  const get = (id) => root.querySelector("#" + id);
  const language = get("bench-language");
  const form = get("bench-form");
  const question = get("tax-question");
  const submit = get("research-submit");
  const results = get("bench-results");
  const content = get("research-answer");
  const count = get("results-count");
  const searchStatus = get("search-status");
  const dialog = get("bench-policy");
  const voice = get("bench-voice");
  const voiceStatus = get("voice-status");
  const storageKey = "swedish-tax-bench-language";
  const translations = config.copy;
  let locale = "en";
  let lastQuestion = "";
  let request = null;
  let busy = false;
  let payload = null;
  let activePolicy = null;
  let draftExample = null;

  const knownLocale = (value) => Object.hasOwn(translations, value);
  const copy = () => translations[locale];
  const text = (key) => copy()[key] || "";
  const el = (tag, value, css) => {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    if (css) node.className = css;
    return node;
  };

  function formatDate(value) {
    const date = new Date(value + "T00:00:00Z");
    return Number.isNaN(date.valueOf()) ? value : new Intl.DateTimeFormat(locale, {
      dateStyle: "medium", timeZone: "UTC"
    }).format(date);
  }

  function renderResults() {
    count.textContent = "";
    content.replaceChildren();
    if (busy) {
      searchStatus.textContent = text("searching");
      return;
    }
    searchStatus.textContent = "";
    if (!payload) {
      const empty = el("div", "", "results-empty");
      const mark = el("div", "§", "empty-mark");
      mark.setAttribute("aria-hidden", "true");
      empty.append(mark, el("h3", text("emptyTitle")), el("p", text("emptyText")));
      content.append(empty);
      return;
    }
    if (payload.status !== "answered") {
      const warning = el("div", text(payload.status) || text("serviceError"), "result-message");
      warning.setAttribute("role", "status");
      content.append(warning);
      return;
    }
    count.textContent = new Intl.NumberFormat(locale).format(payload.results.length) + " · " + text("resultCount");
    for (const item of payload.results) {
      const card = el("article", "", "provision-card");
      const headline = [item.title, item.provision].filter(Boolean).join(" · ");
      if (headline) card.append(el("h3", headline));
      card.append(el("p", text(item.translated ? "translated" : "original"), "translation-label"));
      card.append(el("p", item.text || text("translationMissing"), item.text ? "provision-text" : "translation-unavailable"));

      const dates = el("dl", "", "provision-dates");
      const addDate = (key, value) => {
        const group = el("div");
        group.append(el("dt", text(key)), el("dd", value));
        dates.append(group);
      };
      if (item.as_of) {
        const [start, end] = item.as_of.map(formatDate);
        if (start === end) addDate("asOf", start);
        else addDate("period", start + " – " + end);
      }
      if (item.valid_from) addDate("effectiveFrom", formatDate(item.valid_from));
      if (item.valid_until) addDate("effectiveBefore", formatDate(item.valid_until));
      if (item.snapshot_date) addDate("snapshot", formatDate(item.snapshot_date));
      if (dates.childElementCount) card.append(dates);

      const link = el("a", text("officialText") + " ↗", "official-link");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      card.append(link);
      content.append(card);
    }
  }

  function renderPolicy() {
    get("policy-title").textContent = text(activePolicy);
    const body = get("policy-body");
    body.replaceChildren(...copy().policies[activePolicy].map((paragraph) => el("p", paragraph)));
    if (config.operator) body.append(el("p", text("operator") + " · " + config.operator));
    if (activePolicy === "terms") {
      const details = el("details", "", "emblem-policies");
      const list = el("ul");
      for (const policy of config.emblemPolicies) {
        const item = el("li");
        const link = el("a", text(policy.nameKey));
        link.href = policy.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        item.append(link);
        list.append(item);
      }
      details.append(el("summary", text("emblemRules")), list);
      body.append(details);
    }
    if (activePolicy === "privacy") {
      body.append(el("p", config.privacyContact ?
        text("privacyContact") + " · " + config.privacyContact : text("privacyContactMissing")));
      const rights = el("a", text("rights"));
      rights.href = "https://www.imy.se/en/individuals/data-protection/your-rights-as-a-data-subject/";
      rights.target = "_blank";
      rights.rel = "noopener noreferrer";
      body.append(rights);
    }
  }

  const updateMenu = createLocaleMenu(language, get("bench-language-options"), get("bench-language-value"),
    (next) => { if (next !== locale) applyLocale(next, true); });
  const dictation = createDictation(voice, question, voiceStatus, text, () => busy, (listening) => {
    root.dataset.state = busy ? "searching" : listening ? "listening" : "idle";
    results.setAttribute("aria-busy", String(busy));
    submit.disabled = busy;
    submit.title = text(busy ? "searching" : "search");
    submit.setAttribute("aria-label", submit.title);
  });

  async function search(value, moveFocus) {
    if (request) request.abort();
    dictation.reset();
    const selected = locale;
    const controller = new AbortController();
    request = controller;
    busy = true;
    payload = null;
    dictation.refresh();
    renderResults();
    try {
      const answer = await callResearch(value, selected, config.jurisdiction, controller.signal);
      if (request === controller) payload = answer;
    } catch {
      if (request === controller) payload = {status: "serviceError"};
    } finally {
      if (request === controller) {
        request = null;
        busy = false;
        dictation.refresh();
        renderResults();
        if (moveFocus) {
          const heading = get("results-title");
          heading.focus({preventScroll: true});
          heading.scrollIntoView({block: "nearest"});
        }
      }
    }
  }

  function applyLocale(next, reload) {
    if (!knownLocale(next)) return;
    locale = next;
    dictation.reset();
    root.lang = next;
    document.documentElement.lang = next;
    document.title = text("brand");
    updateMenu(next, text("language"));
    try { localStorage.setItem(storageKey, next); } catch { /* Settings storage is optional. */ }
    root.querySelectorAll("[data-copy]").forEach((node) => {
      node.textContent = text(node.dataset.copy);
    });
    question.placeholder = text("placeholder");
    if (draftExample) question.value = copy().examples[draftExample];
    dictation.refresh();
    if (activePolicy) renderPolicy();
    if (reload && lastQuestion) search(lastQuestion, false);
    else renderResults();
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (busy) return;
    const value = question.value.trim();
    if (value.length < 5) {
      lastQuestion = "";
      payload = {status: "invalid"};
      dictation.notice("invalid");
      renderResults();
      question.focus();
      return;
    }
    lastQuestion = value;
    search(value, true);
  });
  question.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  question.addEventListener("input", () => { draftExample = null; });
  root.querySelectorAll("[data-example]").forEach((button) => {
    button.addEventListener("click", () => {
      dictation.reset();
      draftExample = button.dataset.example;
      question.value = copy().examples[draftExample];
      question.focus();
    });
  });
  root.querySelectorAll("[data-scroll]").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      const target = get(link.dataset.scroll);
      target.focus({preventScroll: true});
      target.scrollIntoView();
    });
  });
  root.querySelectorAll("[data-policy]").forEach((button) => {
    button.addEventListener("click", () => {
      activePolicy = button.dataset.policy;
      renderPolicy();
      dialog.showModal();
    });
  });
  dialog.addEventListener("close", () => { activePolicy = null; });
  let preferred = (navigator.language || "en").split("-")[0].toLowerCase();
  try { preferred = localStorage.getItem(storageKey) || preferred; } catch { /* Use the browser language. */ }
  applyLocale(knownLocale(preferred) ? preferred : "en", false);
  return true;
}

if (!mountBench()) {
  const ready = new MutationObserver(() => {
    if (mountBench()) ready.disconnect();
  });
  ready.observe(document.documentElement, {childList: true, subtree: true});
}
