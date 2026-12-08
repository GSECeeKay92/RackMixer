(() => {
  "use strict";

  const connectionKey = (source, destination) => JSON.stringify([source, destination]);
  const portName = ({ id, label, group }) => [group, label].filter(Boolean).join(" · ") || id;

  const makeElement = (tag, className, label) => {
    const element = document.createElement(tag);
    element.className = className;
    if (label) element.textContent = label;
    return element;
  };

  window.createPatchbay = (container, onPatch) => {
    let sources = [];
    let destinations = [];
    let connections = new Set();
    let scope = "all";
    let layout = "";
    let buttons = new Map();
    let buttonRows = [];
    let activeKey = "";
    const pending = new Map();

    function isConnected(key) {
      return pending.get(key) ?? connections.has(key);
    }

    function describeButton(button, connected) {
      const { sourceName, destinationName } = button.dataset;
      button.classList.toggle("is-connected", connected);
      button.setAttribute("aria-pressed", String(connected));
      button.title = `${sourceName} → ${destinationName} · ${connected ? "Verbunden" : "Frei"}`;
    }

    function refreshButton(key) {
      const button = buttons.get(key);
      if (!button) return;

      describeButton(button, isConnected(key));
      if (pending.has(key)) {
        button.setAttribute("aria-busy", "true");
      } else {
        button.removeAttribute("aria-busy");
      }
    }

    function rememberFocus(button) {
      const previous = buttons.get(activeKey);
      if (previous) previous.tabIndex = -1;
      activeKey = button.dataset.key;
      button.tabIndex = 0;
    }

    function moveFocus(event) {
      const button = event.target.closest(".patch-toggle");
      if (!button) return;

      let row = Number(button.dataset.row);
      let column = Number(button.dataset.column);
      const lastRow = buttonRows.length - 1;
      const lastColumn = buttonRows[row].length - 1;

      switch (event.key) {
        case "ArrowUp": row = Math.max(0, row - 1); break;
        case "ArrowDown": row = Math.min(lastRow, row + 1); break;
        case "ArrowLeft": column = Math.max(0, column - 1); break;
        case "ArrowRight": column = Math.min(lastColumn, column + 1); break;
        case "Home":
          column = 0;
          if (event.ctrlKey) row = 0;
          break;
        case "End":
          column = lastColumn;
          if (event.ctrlKey) row = lastRow;
          break;
        default: return;
      }

      event.preventDefault();
      buttonRows[row][column].focus();
    }

    function visiblePorts() {
      if (scope === "aux") {
        const rank = port => port.physical ? 0 : port.auxPort !== undefined ? 1 : 2;
        return [
          sources.filter(port => port.auxPort !== undefined),
          [...destinations].sort((a, b) => rank(a) - rank(b)),
        ];
      }
      if (scope !== "connected") return [sources, destinations];

      const linkedSources = new Set();
      const linkedDestinations = new Set();
      for (const key of new Set([...connections, ...pending.keys()])) {
        // Keep a pending disconnect in view until the server confirms the result.
        if (connections.has(key) || pending.get(key)) {
          const [source, destination] = JSON.parse(key);
          linkedSources.add(source);
          linkedDestinations.add(destination);
        }
      }
      return [
        sources.filter((source) => linkedSources.has(source.id)),
        destinations.filter((destination) => linkedDestinations.has(destination.id)),
      ];
    }

    function makePortHeader(port, className, headingScope) {
      const header = makeElement("th", className);
      header.scope = headingScope;
      header.title = `${portName(port)} (${port.id})`;
      if (port.group) header.append(makeElement("span", "patch-port-group", port.group));
      header.append(makeElement("span", "patch-port-label", port.label || port.id));
      return header;
    }

    function render(changedKeys = []) {
      const [visibleSources, visibleDestinations] = visiblePorts();
      const describePorts = (ports) => ports.map(({ id, label, group }) => [id, label, group]);
      const nextLayout = JSON.stringify([scope, describePorts(visibleSources), describePorts(visibleDestinations)]);
      if (layout === nextLayout) {
        changedKeys.forEach(refreshButton);
        return;
      }

      layout = nextLayout;
      const restoreFocus = container.contains(document.activeElement);
      buttons = new Map();
      buttonRows = [];

      if (!visibleSources.length || !visibleDestinations.length) {
        const label = scope === "connected"
          ? "Keine aktiven Verbindungen."
          : "Für diese Ansicht sind keine Audioports verfügbar.";
        const empty = makeElement("p", "patch-empty", label);
        empty.tabIndex = -1;
        container.replaceChildren(empty);
        if (restoreFocus) empty.focus();
        return;
      }

      const table = makeElement("table", "patch-table");
      table.setAttribute("aria-label", "Patchbay für Audioverbindungen");
      const heading = table.createTHead().insertRow();
      heading.append(makeElement("th", "patch-corner", "Quelle → Ziel"));

      for (const destination of visibleDestinations) {
        heading.append(makePortHeader(destination, "patch-dest", "col"));
      }

      const body = table.createTBody();
      for (const [rowIndex, source] of visibleSources.entries()) {
        const row = body.insertRow();
        row.append(makePortHeader(source, "patch-source", "row"));
        const rowButtons = [];
        buttonRows.push(rowButtons);

        for (const [columnIndex, destination] of visibleDestinations.entries()) {
          const cell = row.insertCell();
          cell.className = "patch-cell";

          const button = makeElement("button", "patch-toggle");
          button.type = "button";
          button.tabIndex = -1;
          const key = connectionKey(source.id, destination.id);
          Object.assign(button.dataset, {
            key,
            sourceName: portName(source),
            destinationName: portName(destination),
            row: rowIndex,
            column: columnIndex,
          });
          button.setAttribute("aria-label", `${portName(source)} → ${portName(destination)}`);
          const dot = makeElement("span", "patch-dot");
          dot.setAttribute("aria-hidden", "true");
          button.append(dot);
          buttons.set(key, button);
          rowButtons.push(button);
          cell.append(button);
        }
      }

      buttons.forEach((button, key) => refreshButton(key));
      const focusButton = buttons.get(activeKey) || buttonRows[0][0];
      rememberFocus(focusButton);
      container.replaceChildren(table);
      if (restoreFocus) focusButton.focus();
    }

    container.addEventListener("focusin", ({ target }) => {
      const button = target.closest(".patch-toggle");
      if (button) rememberFocus(button);
    });

    container.addEventListener("keydown", moveFocus);

    container.addEventListener("click", async ({ target }) => {
      const button = target.closest(".patch-toggle");
      if (!button) return;

      const key = button.dataset.key;
      if (pending.has(key)) return;

      const [source, destination] = JSON.parse(key);
      const connect = !connections.has(key);
      pending.set(key, connect);
      render([key]);

      try {
        await onPatch(source, destination, connect);
        if (connect) connections.add(key);
        else connections.delete(key);
      } catch {
        // The application displays the server error. Keep the last confirmed state.
      } finally {
        pending.delete(key);
        render([key]);
      }
    });

    return {
      update(state) {
        sources = state.sources;
        destinations = state.destinations;
        const nextConnections = new Set(state.connections.map(({ source, destination }) => connectionKey(source, destination)));
        const changedKeys = [...connections].filter((key) => !nextConnections.has(key));
        for (const key of nextConnections) {
          if (!connections.has(key)) changedKeys.push(key);
        }
        connections = nextConnections;
        render(changedKeys);
      },
      setScope(nextScope) {
        scope = nextScope;
        render();
      },
    };
  };
})();
