function createLocaleMenu(trigger, menu, label, onSelect) {
  const wrapper = trigger.parentElement;
  const options = [...menu.querySelectorAll("[data-language]")];

  function close(focus = false) {
    if (focus) trigger.focus();
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
  }

  function open(index) {
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    options[index]?.focus();
  }

  trigger.addEventListener("click", () => {
    if (menu.hidden) open(options.findIndex((option) => option.getAttribute("aria-checked") === "true"));
    else close();
  });
  trigger.addEventListener("keydown", (event) => {
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    open(event.key === "ArrowUp" ? options.length - 1 : 0);
  });

  menu.addEventListener("keydown", (event) => {
    const current = options.indexOf(event.target);
    if (event.key === "Escape") {
      event.preventDefault();
      close(true);
      return;
    }
    const movements = {
      ArrowDown: (current + 1) % options.length,
      ArrowUp: (current + options.length - 1) % options.length,
      Home: 0,
      End: options.length - 1,
    };
    if (Object.hasOwn(movements, event.key)) {
      event.preventDefault();
      options[movements[event.key]].focus();
    }
  });
  for (const option of options) {
    option.addEventListener("click", () => {
      onSelect(option.dataset.language);
      close(true);
    });
  }
  wrapper.addEventListener("focusout", (event) => {
    if (!wrapper.contains(event.relatedTarget)) close();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!event.composedPath().includes(wrapper)) close();
  });

  return (locale, accessibleName) => {
    const selected = options.find((option) => option.dataset.language === locale);
    label.textContent = selected.textContent;
    label.lang = locale;
    trigger.setAttribute("aria-label", accessibleName + " · " + selected.textContent);
    for (const option of options) option.setAttribute("aria-checked", String(option === selected));
  };
}
