(() => {
  /* Interactive tab groups (OS switcher, flash method switcher) */
  for (const group of document.querySelectorAll("[data-tabs]")) {
    const tabs = Array.from(group.querySelectorAll('[role="tab"]'));
    const panels = Array.from(group.querySelectorAll('[role="tabpanel"]'));
    const activate = (id) => {
      for (const tab of tabs) {
        const on = tab.dataset.tab === id;
        tab.classList.toggle("is-active", on);
        tab.setAttribute("aria-selected", on ? "true" : "false");
        tab.tabIndex = on ? 0 : -1;
      }
      for (const panel of panels) {
        panel.hidden = panel.dataset.panel !== id;
      }
    };
    for (const tab of tabs) {
      tab.addEventListener("click", () => activate(tab.dataset.tab));
      tab.addEventListener("keydown", (event) => {
        const idx = tabs.indexOf(tab);
        if (event.key === "ArrowRight") {
          const next = tabs[(idx + 1) % tabs.length];
          activate(next.dataset.tab);
          next.focus();
        } else if (event.key === "ArrowLeft") {
          const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
          activate(prev.dataset.tab);
          prev.focus();
        }
      });
    }
  }

  /* Copy buttons on terminal command blocks */
  function copyOnHttp(text, button) {
    const field = document.createElement("textarea");
    field.value = text;
    field.readOnly = true;
    field.style.cssText = "position: fixed; inset: 0 auto auto 0; opacity: 0";
    document.body.append(field);
    try {
      field.select();
      return document.execCommand("copy");
    } finally {
      field.remove();
      button.focus({ preventScroll: true });
    }
  }

  for (const btn of document.querySelectorAll(".copy-btn")) {
    const status = btn.nextElementSibling;
    let resetTimer;
    btn.addEventListener("click", async () => {
      const pre = btn.closest(".code-block")?.querySelector("pre");
      if (!pre) return;
      const text = (pre.dataset.copy || pre.innerText).trim();
      try {
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(text);
        } else if (!copyOnHttp(text, btn)) {
          throw new Error("Clipboard unavailable");
        }
        btn.classList.add("is-copied");
        status.classList.add("sr-only");
        status.textContent = "Copied";
      } catch {
        btn.classList.remove("is-copied");
        status.classList.remove("sr-only");
        status.textContent = "Select the command to copy it.";
      }
      clearTimeout(resetTimer);
      resetTimer = setTimeout(() => {
        btn.classList.remove("is-copied");
        status.textContent = "";
        status.classList.add("sr-only");
      }, 2200);
    });
  }
})();
