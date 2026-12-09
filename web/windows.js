(() => {
  "use strict";

  const views = {
    mixer: { label: "Mischpult", width: 920, height: 478 },
    patchbay: { label: "Patchbay", width: 920, height: 365 },
  };
  const requested = new URLSearchParams(location.search).get("view");
  const view = Object.hasOwn(views, requested) ? requested : "main";
  const native = window.webkit?.messageHandlers?.klangpultWindow;
  const panels = [...document.querySelectorAll("[data-window-panel]")];
  const children = new Map();
  let detached = new Set();
  let childCheck;

  document.body.dataset.view = view;
  if (view !== "main") document.title = `TASCAM RackMixer – ${views[view].label}`;
  if (view === "mixer") {
    document.querySelector("[data-detached-status]").append(document.getElementById("audio-overview"));
  }

  function renderWindows(openViews) {
    detached = new Set(openViews);
    for (const panel of panels) {
      const key = panel.dataset.windowPanel;
      const open = panel.querySelector("[data-window-open]");
      const dock = panel.querySelector("[data-window-dock]");
      const focusedDock = document.activeElement === dock;
      const outside = view === "main" && detached.has(key);
      panel.hidden = view !== "main" && key !== view;
      panel.querySelector("[data-window-content]").hidden = outside;
      panel.querySelector("[data-window-placeholder]").hidden = !outside;
      panel.querySelector("[data-window-tools]").hidden = outside;
      open.hidden = view !== "main";
      dock.hidden = view === "main" && !outside;
      open.querySelector("span").textContent = outside ? "Zum Fenster" : "Auskoppeln";
      open.setAttribute("aria-label", `${views[key].label} ${outside ? "als Fenster anzeigen" : "auskoppeln"}`);
      dock.setAttribute("aria-label", `${views[key].label} andocken`);
      if (dock.hidden && focusedDock) open.focus();
    }
  }

  function send(command, panel) {
    native.postMessage(JSON.stringify({ command, panel }));
  }

  function checkChildren() {
    for (const [panel, child] of children) {
      if (child.closed) children.delete(panel);
    }
    if (children.size !== detached.size) renderWindows(children.keys());
    if (!children.size) {
      clearInterval(childCheck);
      childCheck = undefined;
    }
  }

  function openPanel(panel) {
    if (native) {
      send("open", panel);
      return;
    }
    const existing = children.get(panel);
    if (existing && !existing.closed) {
      existing.focus();
      return;
    }
    const target = new URL(location.pathname, location.origin);
    target.searchParams.set("view", panel);
    const { width, height } = views[panel];
    const child = window.open(target.href, `klangpult-${panel}`,
      `popup,resizable,scrollbars,width=${width},height=${height}`);
    if (!child) {
      document.dispatchEvent(new CustomEvent("klangpult-window-error", {
        detail: "Der Browser hat das Fenster blockiert. Erlaube Pop-ups für TASCAM RackMixer.",
      }));
      return;
    }
    children.set(panel, child);
    renderWindows(children.keys());
    child.focus();
    childCheck ??= setInterval(checkChildren, 250);
  }

  function dockPanel(panel) {
    if (native) {
      send("dock", panel);
    } else if (view === "main") {
      children.get(panel)?.close();
      checkChildren();
    } else if (window.opener && !window.opener.closed) {
      window.opener.focus();
      window.close();
    } else {
      location.assign(location.pathname);
    }
  }

  for (const panel of panels) {
    const key = panel.dataset.windowPanel;
    panel.querySelector("[data-window-open]").addEventListener("click", () => openPanel(key));
    panel.querySelector("[data-window-dock]").addEventListener("click", () => dockPanel(key));
  }
  if (native) {
    const patchichi = document.getElementById("open-patchichi");
    patchichi.title = "Aktuelle Verkabelung als Offline-Szene in Patchichi öffnen";
    patchichi.addEventListener("click", event => {
      event.preventDefault();
      send("open-patchichi", "patchbay");
    });
  }
  document.querySelectorAll(".primary-nav a, .brand").forEach(link => {
    link.addEventListener("click", event => {
      const key = link.hash === "#patchbay" ? "patchbay" : "mixer";
      if (view === "main" && detached.has(key)) {
        event.preventDefault();
        openPanel(key);
      }
    });
  });
  renderWindows([]);
  if (native && view === "main") {
    document.addEventListener("klangpult-window-state", event => renderWindows(event.detail));
    send("status");
  }
})();
