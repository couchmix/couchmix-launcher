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
  for (const btn of document.querySelectorAll(".copy-btn")) {
    btn.addEventListener("click", async () => {
      const pre = btn.closest(".code-block")?.querySelector("pre");
      if (!pre) return;
      const text = (pre.dataset.copy || pre.innerText).trim();
      try {
        await navigator.clipboard.writeText(text);
        const orig = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => { btn.textContent = orig; }, 1600);
      } catch {
        btn.textContent = "Select & copy";
        setTimeout(() => { btn.textContent = "Copy"; }, 1800);
      }
    });
  }
})();
