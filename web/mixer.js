(() => {
  "use strict";

  const MIN_GAIN = -60;
  const MAX_GAIN = 6;
  const SILENCE = -60;
  const CLIP_HOLD_MS = 850;
  const MIN_STRIP_WIDTH = 64;
  const MAX_STRIP_WIDTH = 260;

  const AUX_COUNT = 3;

  const meterMarkup = side => `
    <div class="meter-lane">
      <div class="meter-track" role="meter" aria-label="Pegel ${side}" aria-valuemin="-60" aria-valuemax="6" aria-valuenow="-60">
        <span class="meter-fill"></span>
      </div>
      <span class="meter-label" aria-hidden="true">${side}</span>
    </div>
  `;

  const tickMarkup = [0, -12, -30, -60].map(gain => `
    <span class="gain-tick${gain === 0 ? " is-unity" : ""}" style="--tick-position: ${(gain - MIN_GAIN) / (MAX_GAIN - MIN_GAIN) * 100}%">
      <span>${gainText(gain)}</span>
    </span>
  `).join("");

  const dialMarkup = (kind, label, min, max, step, value) => `
    <div class="rotary ${kind}-knob">
      <div class="rotary-control">
        <span class="rotary-face" aria-hidden="true"></span>
        <input class="${kind}-input" type="range" min="${min}" max="${max}" step="${step}" value="${value}">
      </div>
      <span class="rotary-caption" aria-hidden="true">
        <span class="rotary-label">${label}</span>
        <span class="rotary-value"></span>
      </span>
    </div>`;
  const panMarkup = dialMarkup("pan", "PAN", -1, 1, 0.01, 0);
  const sendsMarkup = `<div class="aux-knobs" role="group" aria-label="Aux-Sends">
    ${Array.from({ length: AUX_COUNT }, (_, index) =>
    dialMarkup("aux", `A${index + 1}`, MIN_GAIN, MAX_GAIN, 0.5, MIN_GAIN)).join("")}
    </div>`;

  const outputMarkup = '<button type="button" class="output-route-button" aria-haspopup="dialog">Q</button>';

  const eqBands = [
    { key: "high", mark: "HF", name: "Höhen", hz: [2000, 16000, 8000] },
    { key: "highMid", mark: "HMF", name: "Obere Mitten", hz: [600, 8000, 2500], q: true },
    { key: "lowMid", mark: "LMF", name: "Untere Mitten", hz: [100, 2200, 400], q: true },
    { key: "low", mark: "LF", name: "Tiefen", hz: [35, 450, 80] },
  ];
  const eqControls = {
    cutoff: { label: "High-Pass Frequenz", unit: "Hz", scale: [20, 400, 75] },
  };
  for (const { key, name, hz, q } of eqBands) {
    eqControls[`${key}Db`] = { label: `${name} Gain`, unit: "dB", scale: [-15, 15, 0] };
    eqControls[`${key}Hz`] = { label: `${name} Frequenz`, unit: "Hz", scale: hz };
    if (q) eqControls[`${key}Q`] = { label: `${name} Güte`, unit: "Q", scale: [0.4, 5, 1.2] };
  }
  const eqDefaults = { enabled: true, highpass: false };
  for (const [key, spec] of Object.entries(eqControls)) eqDefaults[key] = spec.scale[2];
  const EQ_STEPS = 60;

  function frequencyPosition(hz, min, max) {
    return Math.round(EQ_STEPS * Math.log(hz / min) / Math.log(max / min));
  }

  function eqDialMarkup(key, label) {
    const { unit, scale: [min, max, initial] } = eqControls[key];
    if (unit === "Hz") return dialMarkup(`eq ${key}`, label, 0, EQ_STEPS, 1, frequencyPosition(initial, min, max));
    return dialMarkup(`eq ${key}`, label, min, max, unit === "Q" ? 0.1 : 0.5, initial);
  }

  const eqMarkup = `<div class="eq-module" role="group">
    <div class="eq-switches">
      <button type="button" class="eq-switch" data-eq-toggle="enabled"><i aria-hidden="true"></i> EQ</button>
      <button type="button" class="eq-reset">↺</button>
    </div>
    <div class="eq-band eq-highpass">
      <button type="button" class="eq-switch" data-eq-toggle="highpass"><i aria-hidden="true"></i> HPF</button>
      ${eqDialMarkup("cutoff", "Hz")}
      <span class="eq-slope" aria-hidden="true">12 dB</span>
    </div>
    ${eqBands.map(({ key, mark, name, q }) => `<div class="eq-band eq-${key}" aria-label="${name}" role="group">
      ${eqDialMarkup(`${key}Db`, mark)}
      ${eqDialMarkup(`${key}Hz`, "Hz")}
      ${q ? eqDialMarkup(`${key}Q`, "Q") : ""}
    </div>`).join("")}
  </div>`;

  function gainText(value) {
    return `${value > 0 ? "+" : value < 0 ? "−" : ""}${String(Math.abs(value)).replace(".", ",")}`;
  }

  function bounded(value, min, max, fallback = min) {
    return Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback;
  }

  function makeStrip(id, mono) {
    const master = id === "master";
    const aux = id.startsWith("aux");
    const output = id.startsWith("out");
    const input = !master && !output && !aux;
    const tools = aux ? '<span class="aux-return">Return L/R</span>' : sendsMarkup;
    const strip = document.createElement("section");
    strip.className = "channel-strip";
    if (input) strip.classList.add("input-strip");
    if (master) strip.classList.add("master-strip");
    if (output) strip.classList.add("output-strip");
    if (aux) strip.classList.add("aux-strip");
    if (mono) strip.classList.add("is-mono");
    strip.dataset.channel = id;
    strip.id = `strip-${id}`;
    strip.setAttribute("role", "group");
    strip.innerHTML = `
      <div class="channel-move" role="slider" aria-orientation="horizontal" aria-valuemin="1" tabindex="0"
        title="Kanalzug verschieben (Ziehen oder Pfeiltasten)"><span aria-hidden="true"></span></div>
      <header class="channel-header">
        <div class="channel-heading">
          ${master ? '<span class="channel-name"></span>' : '<button type="button" class="channel-name"></button>'}
          <div class="channel-meta">
            <button type="button" class="channel-color" aria-haspopup="dialog"><i aria-hidden="true"></i></button>
            <span class="channel-ports"></span>
          </div>
        </div>
        ${input ? panMarkup : output ? outputMarkup : ""}
      </header>
      ${input ? eqMarkup : ""}
      <div class="channel-tools">${tools}</div>
      <div class="level-control">
        <div class="gain-scale" aria-hidden="true">${tickMarkup}</div>
        <div class="fader-control" style="--gain-position: 90.91%">
          <span class="fader-visual" aria-hidden="true">
            <span class="fader-track"></span>
            <span class="fader-fill"></span>
            <span class="fader-thumb"></span>
          </span>
          <input class="fader-input" type="range" min="${MIN_GAIN}" max="${MAX_GAIN}" step="0.1" value="0" aria-orientation="vertical">
        </div>
        <div class="meter-pair">${layoutMeters(mono)}</div>
      </div>
      <div class="channel-footer">
        ${input ? `<button type="button" class="pre-route-button" aria-haspopup="dialog">PRE OUT</button>
        <div class="meter-mode">
          <button type="button" class="meter-pre" aria-pressed="false" title="Pegelmessung vor dem Fader">PRE</button>
          <span class="meter-readout" aria-hidden="true" title="Spitzenpegel in dBFS" hidden><strong></strong><small>dBFS</small></span>
        </div>` : ""}
        <div class="channel-readout">
          <div class="gain-readout" aria-hidden="true"><strong>0</strong><small>dB</small></div>
          <button type="button" class="fx-button" aria-haspopup="dialog">FX</button>
        </div>
        <div class="channel-buttons">
          <button type="button" class="channel-button" data-control="mute" aria-pressed="false">M</button>
          ${input ? '<button type="button" class="channel-button" data-control="solo" aria-pressed="false">S</button>' : ""}
          ${master || aux ? "" : '<button type="button" class="channel-remove" aria-haspopup="dialog"><span aria-hidden="true">×</span></button>'}
        </div>
      </div>
      <div class="channel-resize" role="separator" aria-orientation="vertical" aria-controls="${strip.id}"
        aria-valuemin="${MIN_STRIP_WIDTH}" aria-valuemax="${MAX_STRIP_WIDTH}" tabindex="0">
        <span aria-hidden="true"></span>
      </div>`;

    return {
      id,
      master,
      input,
      mono,
      strip,
      move: strip.querySelector(".channel-move"),
      name: strip.querySelector(".channel-name"),
      color: strip.querySelector(".channel-color"),
      resize: strip.querySelector(".channel-resize"),
      resizeValue: strip.querySelector(".channel-resize span"),
      portLabel: strip.querySelector(".channel-ports"),
      fader: strip.querySelector(".fader-input"),
      faderControl: strip.querySelector(".fader-control"),
      faderTrack: strip.querySelector(".fader-visual"),
      readout: strip.querySelector(".gain-readout strong"),
      eqModule: strip.querySelector(".eq-module"),
      eqDials: input ? Object.fromEntries(Object.keys(eqControls).map(key =>
        [key, getDial(strip.querySelector(`.eq-module .${key}-knob`))])) : null,
      eqSwitches: [...strip.querySelectorAll("[data-eq-toggle]")],
      eqReset: strip.querySelector(".eq-reset"),
      fx: strip.querySelector(".fx-button"),
      pan: input ? getDial(strip.querySelector(".pan-knob")) : null,
      mute: strip.querySelector('[data-control="mute"]'),
      solo: strip.querySelector('[data-control="solo"]'),
      preRoute: strip.querySelector(".pre-route-button"),
      pre: strip.querySelector(".meter-pre"),
      meterReadout: strip.querySelector(".meter-readout"),
      meterPeak: strip.querySelector(".meter-readout strong"),
      route: strip.querySelector(".output-route-button"),
      sends: [...strip.querySelectorAll(".aux-knob")].map(getDial),
      remove: strip.querySelector(".channel-remove"),
      meterPair: strip.querySelector(".meter-pair"),
      meters: [...strip.querySelectorAll(".meter-track")],
      clipUntil: [0, 0],
      preClipUntil: [0, 0],
      state: null,
    };
  }

  function getDial(knob) {
    return { knob, input: knob.querySelector("input"), value: knob.querySelector(".rotary-value") };
  }

  function layoutMeters(mono) {
    return (mono ? ["M"] : ["L", "R"]).map(meterMarkup).join("");
  }

  function setMeterNames(view, name) {
    const tap = view.state.meterPre ? " vor dem Fader" : "";
    view.meters.forEach((meter, index) => {
      const side = view.mono ? "mono" : index === 0 ? "links" : "rechts";
      meter.setAttribute("aria-label", `Aussteuerung ${name} ${side}${tap}`);
    });
  }

  function setFormat(view, mono, name) {
    if (view.mono !== mono) {
      view.mono = mono;
      view.strip.classList.toggle("is-mono", mono);
      view.meterPair.innerHTML = layoutMeters(mono);
      view.meters = [...view.meterPair.querySelectorAll(".meter-track")];
      view.clipUntil = [0, 0];
      view.preClipUntil = [0, 0];
      setMeterNames(view, name);
    }
    const portLabel = mono ? "MONO" : "STEREO";
    if (view.portLabel.textContent !== portLabel) {
      view.portLabel.textContent = portLabel;
      view.portLabel.title = `${mono ? "Mono" : "Stereo"}-${view.input ? "Eingang" : "Ausgang"}`;
    }
  }

  function setName(view, name) {
    if (view.name.textContent === name) return;
    view.name.textContent = name;
    view.strip.setAttribute("aria-label", name);
    view.move.setAttribute("aria-label", `Position für ${name}`);
    view.color.setAttribute("aria-label", `Farbe für ${name} ändern`);
    view.color.title = `Farbe für ${name} ändern`;
    view.resize.setAttribute("aria-label", `Breite für ${name}`);
    view.resize.title = "Breite ändern (Ziehen oder Pfeiltasten, Doppelklick für Automatisch)";
    view.fader.setAttribute("aria-label", `Pegel ${name}`);
    view.faderControl.title = `Pegel ${name} (Ziehen, Umschalt für Feineinstellung, Doppelklick für 0 dB)`;
    view.mute.setAttribute("aria-label", `${name} stumm`);
    view.mute.title = `${name} stummschalten`;
    setMeterNames(view, name);
    if (!view.master) {
      view.name.setAttribute("aria-label", `${name} umbenennen`);
      view.name.title = `${name} umbenennen`;
      if (view.remove) {
        view.remove.setAttribute("aria-label", `${name} entfernen`);
        view.remove.title = `${name} entfernen`;
      }
    }
    if (view.route) {
      view.route.setAttribute("aria-label", `Quellen für ${name} auswählen`);
      view.route.title = `Quellen für ${name} auswählen`;
    }
    if (view.input) {
      view.pan.input.setAttribute("aria-label", `Panorama ${name}`);
      view.pan.input.title = `Panorama ${name} (Ziehen oder Pfeiltasten)`;
      view.solo.setAttribute("aria-label", `${name} solo`);
      view.solo.title = `${name} solo schalten`;
      view.preRoute.setAttribute("aria-label", `Pre-Fader-Routing für ${name}`);
      view.pre.setAttribute("aria-label", `Pre-Fader-Pegel für ${name}`);
    }
  }

  function showDial(dial, value, ratio, display, spoken) {
    dial.input.value = String(value);
    dial.input.setAttribute("aria-valuetext", spoken);
    dial.knob.style.setProperty("--dial-angle", `${ratio * 270 - 135}deg`);
    dial.knob.style.setProperty("--dial-sweep", `${ratio * 270}deg`);
    dial.value.textContent = display;
  }

  function updateEq(view, name) {
    const eq = view.state.eq ?? eqDefaults;
    const signature = JSON.stringify([name, eq]);
    if (signature === view.eqSignature) return;
    view.eqSignature = signature;
    view.eqModule.setAttribute("aria-label", `Equalizer für ${name}`);
    view.eqModule.classList.toggle("is-bypassed", !eq.enabled);
    view.eqReset.setAttribute("aria-label", `EQ für ${name} zurücksetzen`);
    view.eqReset.title = `EQ für ${name} zurücksetzen`;
    for (const button of view.eqSwitches) {
      const key = button.dataset.eqToggle;
      const label = `${key === "enabled" ? "EQ" : "High-Pass"} für ${name}`;
      button.setAttribute("aria-label", label);
      button.setAttribute("aria-pressed", String(eq[key]));
      button.title = label;
    }
    for (const [key, dial] of Object.entries(view.eqDials)) {
      const { unit, label, scale: [min, max, initial] } = eqControls[key];
      const value = bounded(eq[key], min, max, initial);
      const logScale = unit === "Hz";
      const position = logScale ? frequencyPosition(value, min, max) : value;
      const ratio = logScale ? position / EQ_STEPS : (position - min) / (max - min);
      const frequency = value < 1000 ? String(value) : `${String(Number((value / 1000).toFixed(2))).replace(".", ",")}k`;
      const display = logScale ? frequency : unit === "dB" ? gainText(value) : String(value).replace(".", ",");
      const spoken = unit === "dB" ? `${display} dB` : unit === "Hz" ? `${value} Hz` : `Q ${display}`;
      dial.input.setAttribute("aria-label", `${label} für ${name}`);
      dial.input.title = `${label} · ${spoken}`;
      showDial(dial, position, ratio, display, spoken);
      if (logScale) dial.knob.querySelector(".rotary-label").textContent = display;
    }
  }

  function connectEq(view, commit) {
    for (const button of view.eqSwitches) {
      const key = button.dataset.eqToggle;
      button.addEventListener("click", () => commit(view, { eq: { [key]: !(view.state.eq ?? eqDefaults)[key] } }));
    }
    view.eqReset.addEventListener("click", () => commit(view, { eq: { ...eqDefaults } }));
    for (const [key, dial] of Object.entries(view.eqDials)) {
      const { unit, scale: [min, max, initial] } = eqControls[key];
      const logScale = unit === "Hz";
      const reset = logScale ? frequencyPosition(initial, min, max) : initial;
      connectDial(dial.input, position => {
        const value = position === reset ? initial
          : logScale ? Math.round(min * Math.pow(max / min, position / EQ_STEPS)) : position;
        commit(view, { eq: { [key]: value } });
      }, reset, logScale ? 0.55 : unit === "dB" ? 0.22 : 0.04);
    }
  }

  function showStripWidth(view) {
    const width = view.drag?.width ?? view.state?.width;
    const value = width == null ? "" : `${width}px`;
    if (view.strip.style.getPropertyValue("--strip-width") !== value) {
      view.strip.style.setProperty("--strip-width", value);
      describeStripWidth(view, width ?? view.strip.getBoundingClientRect().width);
    }
  }

  function describeStripWidth(view, width) {
    const pixels = Math.round(width);
    const fixed = view.drag?.width != null || view.state?.width != null;
    const value = fixed ? `${pixels} Pixel` : `Automatisch, ${pixels} Pixel`;
    view.resize.setAttribute("aria-valuenow", String(bounded(pixels, MIN_STRIP_WIDTH, MAX_STRIP_WIDTH)));
    view.resize.setAttribute("aria-valuetext", value);
    view.resizeValue.textContent = fixed ? `${pixels} px` : `Auto · ${pixels} px`;
  }

  function connectResize(view, commit) {
    const { resize, strip } = view;
    resize.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !event.isPrimary) return;
      event.preventDefault();
      resize.focus({ preventScroll: true });
      resize.setPointerCapture(event.pointerId);
      view.drag = { id: event.pointerId, x: event.clientX, start: strip.getBoundingClientRect().width };
    });
    resize.addEventListener("pointermove", event => {
      if (view.drag?.id !== event.pointerId || event.clientX === view.drag.x && view.drag.width == null) return;
      const width = Math.round(bounded(view.drag.start + event.clientX - view.drag.x, MIN_STRIP_WIDTH, MAX_STRIP_WIDTH));
      if (width === view.drag.width) return;
      view.drag.width = width;
      resize.classList.add("is-dragging");
      showStripWidth(view);
    });
    resize.addEventListener("pointerup", event => {
      if (view.drag?.id !== event.pointerId) return;
      const { width } = view.drag;
      view.drag = null;
      resize.classList.remove("is-dragging");
      if (width != null) commit(view, { width });
    });
    resize.addEventListener("lostpointercapture", () => {
      if (!view.drag) return;
      view.drag = null;
      resize.classList.remove("is-dragging");
      showStripWidth(view);
    });
    resize.addEventListener("dblclick", () => commit(view, { width: null }));
    resize.addEventListener("keydown", event => {
      const current = Math.round(strip.getBoundingClientRect().width);
      const step = event.shiftKey ? 16 : 4;
      const choices = {
        ArrowLeft: current - step, ArrowRight: current + step,
        Home: MIN_STRIP_WIDTH, End: MAX_STRIP_WIDTH, Delete: null,
      };
      if (!Object.hasOwn(choices, event.key)) return;
      event.preventDefault();
      const next = choices[event.key];
      commit(view, { width: next === null ? null : bounded(next, MIN_STRIP_WIDTH, MAX_STRIP_WIDTH) });
    });
  }

  function stripPlacement(strips, source, index) {
    const current = strips.indexOf(source);
    if (current < 0 || current === index) return null;
    return { target: strips[index], side: index < current ? "before" : "after" };
  }

  function connectStripReordering(container, onMove) {
    const scroll = container.parentElement;
    let drag;
    let marker;
    let saving = false;

    function markPlacement(next) {
      if (marker?.target === next?.target && marker?.side === next?.side) return;
      if (marker) marker.target.classList.remove(`drop-${marker.side}`);
      marker = next;
      if (marker) marker.target.classList.add(`drop-${marker.side}`);
    }

    async function moveStrip(source, placement) {
      if (!placement || saving) return;
      saving = true;
      try {
        const saved = await onMove(source.dataset.channel, placement.target.dataset.channel, placement.side);
        if (saved && document.activeElement === source.querySelector(".channel-move")) {
          document.activeElement.scrollIntoView({ block: "nearest", inline: "nearest" });
        }
      } finally {
        saving = false;
      }
    }

    function previewDrag(x, y, autoScroll) {
      const { left, top } = scroll.getBoundingClientRect();
      const width = scroll.clientWidth;
      const offset = x - left;
      if (offset < 0 || offset >= width || y < top || y >= top + scroll.clientHeight || !drag.source.isConnected) {
        markPlacement(null);
        return;
      }
      if (autoScroll) {
        const edge = Math.min(42, width / 3);
        const distance = edge - Math.min(offset, width - offset);
        if (distance > 0) scroll.scrollLeft += Math.sign(offset - width / 2) * distance * 0.4;
      }

      const strips = [...container.children];
      let index = 0;
      for (const strip of strips) {
        if (strip === drag.source) continue;
        const box = strip.getBoundingClientRect();
        if (x < box.left + box.width / 2) break;
        index += 1;
      }
      markPlacement(stripPlacement(strips, drag.source, index));
    }

    function trackDrag() {
      previewDrag(drag.x, drag.y, true);
      drag.frame = requestAnimationFrame(trackDrag);
    }

    function finishDrag(drop = false) {
      if (!drag) return;
      const { id, source, frame } = drag;
      const placement = marker;
      drag = null;
      if (frame !== null) cancelAnimationFrame(frame);
      markPlacement(null);
      source.classList.remove("is-moving-strip");
      if (container.hasPointerCapture(id)) container.releasePointerCapture(id);
      if (drop) moveStrip(source, placement);
    }

    container.addEventListener("pointerdown", event => {
      const grip = event.target.closest(".channel-move");
      if (!grip || drag || saving || event.button !== 0 || !event.isPrimary) return;
      event.preventDefault();
      grip.focus({ preventScroll: true });
      drag = { id: event.pointerId, source: grip.closest(".channel-strip"), start: event.clientX, frame: null };
      container.setPointerCapture(event.pointerId);
    });
    container.addEventListener("pointermove", event => {
      if (drag?.id !== event.pointerId) return;
      drag.x = event.clientX;
      drag.y = event.clientY;
      if (drag.frame !== null || Math.abs(drag.x - drag.start) < 4) return;
      drag.source.classList.add("is-moving-strip");
      trackDrag();
    });
    container.addEventListener("pointerup", event => {
      if (drag?.id !== event.pointerId) return;
      if (drag.frame !== null) previewDrag(event.clientX, event.clientY, false);
      finishDrag(true);
    });
    for (const type of ["pointercancel", "lostpointercapture"]) {
      container.addEventListener(type, event => {
        if (drag?.id === event.pointerId) finishDrag();
      });
    }
    container.addEventListener("keydown", event => {
      if (drag && event.key === "Escape") {
        event.preventDefault();
        finishDrag();
        return;
      }
      if (drag || !event.target.matches(".channel-move") || event.altKey || event.ctrlKey || event.metaKey) return;
      const source = event.target.closest(".channel-strip");
      const strips = [...container.children];
      const current = strips.indexOf(source);
      const choices = {
        ArrowLeft: current - 1, ArrowDown: current - 1, ArrowRight: current + 1, ArrowUp: current + 1,
        Home: 0, End: strips.length - 1,
      };
      if (!Object.hasOwn(choices, event.key)) return;
      event.preventDefault();
      moveStrip(source, stripPlacement(strips, source, bounded(choices[event.key], 0, strips.length - 1)));
    });
    window.addEventListener("blur", () => finishDrag());
  }

  function describeStripPosition(view, index, length) {
    const position = index + 1;
    const value = `Position ${position} von ${length}`;
    if (view.move.getAttribute("aria-valuetext") === value) return;
    view.move.setAttribute("aria-valuemax", String(length));
    view.move.setAttribute("aria-valuenow", String(position));
    view.move.setAttribute("aria-valuetext", value);
  }

  function updateFader(view) {
    const gain = bounded(view.state.gain, MIN_GAIN, MAX_GAIN, 0);
    const gainLabel = gainText(gain);
    view.fader.value = String(gain);
    view.fader.setAttribute("aria-valuetext", `${gainLabel} Dezibel`);
    view.faderControl.style.setProperty("--gain-position", `${(gain - MIN_GAIN) / (MAX_GAIN - MIN_GAIN) * 100}%`);
    view.readout.textContent = gainLabel;
  }

  function updateControls(view, soloed, auxNames) {
    const { state, master, input } = view;
    const mute = Boolean(state.mute);
    const solo = input && Boolean(state.solo);
    const name = master ? "Master" : state.name || view.id;
    setName(view, name);
    showStripWidth(view);
    const color = state.color ?? "";
    if (view.strip.style.getPropertyValue("--strip-tint") !== color) {
      view.strip.style.setProperty("--strip-tint", color);
      view.strip.classList.toggle("has-strip-color", Boolean(color));
    }
    setFormat(view, !master && state.format === "mono", name);
    updateFader(view);
    view.mute.setAttribute("aria-pressed", String(mute));
    view.mute.classList.toggle("is-active", mute);
    view.strip.classList.toggle("is-muted", mute || (input && soloed && !solo));
    view.strip.classList.toggle("is-solo", solo);
    if (input) {
      const pan = bounded(state.pan, -1, 1, 0);
      const percent = Math.round(Math.abs(pan) * 100);
      const side = pan < 0 ? "links" : "rechts";
      showDial(view.pan, pan, (pan + 1) / 2,
        percent ? `${pan < 0 ? "L" : "R"}${percent}` : "C", percent ? `${percent} Prozent ${side}` : "Mitte");
      view.solo.setAttribute("aria-pressed", String(solo));
      view.solo.classList.toggle("is-active", solo);
      const count = state.preOutputCount;
      const targets = count === 1 ? "1 Pre-Fader-Ausgang" : `${count} Pre-Fader-Ausgänge`;
      view.preRoute.classList.toggle("is-active", count > 0);
      view.preRoute.title = `Pre-Fader-Routing · ${targets}`;
      const pre = Boolean(state.meterPre);
      if (view.pre.getAttribute("aria-pressed") !== String(pre)) {
        view.pre.setAttribute("aria-pressed", String(pre));
        view.meterReadout.hidden = !pre;
        setMeterNames(view, name);
      }
      updateEq(view, name);
    }
    view.sends.forEach((dial, index) => {
      const level = bounded(state.sends?.[index], MIN_GAIN, MAX_GAIN);
      const active = level > MIN_GAIN;
      const display = active ? gainText(level) : "Aus";
      const spoken = active ? `${display} dB` : display;
      const label = `Send-Pegel ${auxNames[index] ?? `Aux ${index + 1}`} für ${name}`;
      dial.input.setAttribute("aria-label", label);
      dial.input.title = `${label} · ${spoken} (Ziehen oder Pfeiltasten)`;
      dial.knob.classList.toggle("is-active", active);
      showDial(dial, level, (level - MIN_GAIN) / (MAX_GAIN - MIN_GAIN), display, spoken);
    });
    const effectCount = state.effect?.plugins.length ?? 0;
    view.fx.classList.toggle("is-active", effectCount > 0 && !state.effect.bypass && !state.effect.error);
    view.fx.classList.toggle("has-error", Boolean(state.effect?.error));
    view.fx.setAttribute("aria-label", `Effekte für ${name}`);
    view.fx.title = `Effekte für ${name} · ${effectCount} ${effectCount === 1 ? "Insert" : "Inserts"}`;
    if (view.route) {
      const count = state.inputs?.length ?? 0;
      const sources = count === 1 ? "1 Quelle" : `${count} Quellen`;
      view.route.setAttribute("aria-label", `Quellen für ${name} bearbeiten`);
      view.route.title = sources;
    }
  }

  function updateMeters(view, moment) {
    const pre = view.input && Boolean(view.state.meterPre);
    const clip = pre ? view.preClipUntil : view.clipUntil;
    let highest = SILENCE;
    view.meters.forEach((meter, index) => {
      const postPeak = bounded(view.state.peak?.[index], SILENCE, MAX_GAIN);
      const prePeak = bounded(view.state.prePeak?.[index], SILENCE, MAX_GAIN);
      if (postPeak >= 0) view.clipUntil[index] = moment + CLIP_HOLD_MS;
      if (prePeak >= 0) view.preClipUntil[index] = moment + CLIP_HOLD_MS;
      const peak = pre ? prePeak : postPeak;
      highest = Math.max(highest, peak);
      meter.classList.toggle("is-clipping", moment < clip[index]);
      meter.style.setProperty("--meter-level", `${(Math.min(0, peak) - SILENCE) / -SILENCE * 100}%`);
      meter.setAttribute("aria-valuenow", String(Math.round(peak)));
      meter.setAttribute("aria-valuetext", `${gainText(peak)} dBFS`);
    });
    if (pre) {
      const readout = gainText(highest);
      if (view.meterPeak.textContent !== readout) view.meterPeak.textContent = readout;
    }
  }

  function connectFader(view, commitGain) {
    const { fader, faderControl, faderTrack } = view;
    let drag;
    let previousPressMoved = false;
    let pressMoved = false;

    function setGain(value) {
      const gain = Number(bounded(value, MIN_GAIN, MAX_GAIN).toFixed(1));
      if (gain !== view.state.gain) commitGain(view, gain);
    }

    fader.addEventListener("input", () => setGain(Number(fader.value)));
    fader.addEventListener("keydown", event => {
      const directions = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 };
      if (!Object.hasOwn(directions, event.key) || event.altKey || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      const step = event.shiftKey ? 0.1 : 0.5;
      setGain(Number(fader.value) + directions[event.key] * step);
    });

    faderControl.addEventListener("pointerdown", event => {
      if (drag || event.button !== 0 || !event.isPrimary) return;
      const travel = faderTrack.getBoundingClientRect().height;
      if (travel <= 0) return;
      event.preventDefault();
      fader.focus({ preventScroll: true });
      faderControl.setPointerCapture(event.pointerId);
      drag = { id: event.pointerId, y: event.clientY, gain: view.state.gain, scale: (MAX_GAIN - MIN_GAIN) / travel };
      previousPressMoved = pressMoved;
      pressMoved = false;
      faderControl.classList.add("is-dragging");
    });

    function move(event) {
      if (drag?.id !== event.pointerId) return;
      const distance = drag.y - event.clientY;
      if (distance === 0 || (!pressMoved && Math.abs(distance) < 1)) return;
      pressMoved = true;
      const scale = event.shiftKey ? drag.scale / 5 : drag.scale;
      drag.gain = bounded(drag.gain + distance * scale, MIN_GAIN, MAX_GAIN);
      drag.y = event.clientY;
      setGain(drag.gain);
    }

    function finish(event) {
      if (drag?.id !== event.pointerId) return;
      drag = undefined;
      faderControl.classList.remove("is-dragging");
    }

    faderControl.addEventListener("pointermove", move);
    faderControl.addEventListener("pointerup", event => {
      move(event);
      finish(event);
    });
    faderControl.addEventListener("pointercancel", finish);
    faderControl.addEventListener("lostpointercapture", finish);
    faderControl.addEventListener("dblclick", () => {
      if (!previousPressMoved && !pressMoved) setGain(0);
    });
  }

  function connectControls(view, commit, onRoute, onRemove, onEffects, onColor) {
    view.mute.addEventListener("click", () => commit(view, { mute: !view.state.mute }));
    view.color.addEventListener("click", () => onColor(view.id, view.state.color));
    connectResize(view, commit);
    if (view.input) {
      view.preRoute.addEventListener("click", () => onRoute?.(view.id));
      view.pre.addEventListener("click", () => commit(view, { meterPre: !view.state.meterPre }));
      view.solo.addEventListener("click", () => commit(view, { solo: !view.state.solo }));
      connectDial(view.pan.input, pan => commit(view, { pan }), 0, 0.01);
      connectEq(view, commit);
    }
    view.sends.forEach((dial, index) => {
      connectDial(dial.input, level => {
        const sends = view.sends.map(({ input }, bus) => bus === index ? level : Number(input.value));
        commit(view, { sends });
      }, MIN_GAIN, 0.5);
    });
    view.fx.addEventListener("click", () => onEffects(view.id));
    if (view.route) view.route.addEventListener("click", () => onRoute?.(view.id, view.route));
    if (!view.master) {
      connectRename(view, commit);
      view.remove?.addEventListener("click", () => onRemove?.(view.id, view.remove));
    }
  }

  function connectDial(input, change, reset, unitsPerPixel) {
    input.addEventListener("input", () => change(Number(input.value)));
    input.addEventListener("dblclick", () => change(reset));
    let drag;
    input.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !event.isPrimary) return;
      event.preventDefault();
      input.focus({ preventScroll: true });
      input.setPointerCapture(event.pointerId);
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY, value: Number(input.value) };
    });
    input.addEventListener("pointermove", event => {
      if (drag?.id !== event.pointerId) return;
      const delta = event.clientX - drag.x + drag.y - event.clientY;
      const step = Number(input.step);
      const rounded = Math.round((drag.value + delta * unitsPerPixel) / step) * step;
      const value = bounded(Number(rounded.toFixed(2)), Number(input.min), Number(input.max));
      if (value !== Number(input.value)) change(value);
    });
    input.addEventListener("lostpointercapture", () => { drag = undefined; });
  }

  function connectRename(view, commit) {
    view.name.addEventListener("click", () => {
      const input = document.createElement("input");
      let finished = false;
      input.className = "channel-name-input";
      input.type = "text";
      input.value = view.state.name || view.id;
      input.maxLength = 40;
      input.setAttribute("aria-label", "Kanalname");
      view.name.hidden = true;
      view.name.after(input);
      input.focus();
      input.select();

      function finish(save, restoreFocus) {
        if (finished) return;
        finished = true;
        const name = input.value.trim();
        input.remove();
        view.name.hidden = false;
        if (save && name && name !== view.state.name) commit(view, { name });
        if (restoreFocus) view.name.focus();
      }

      input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          finish(true, true);
        }
        if (event.key === "Escape") {
          event.preventDefault();
          finish(false, true);
        }
      });
      input.addEventListener("blur", () => finish(true, false));
    });
  }

  window.createMixer = function createMixer(container, onControl, onRoute, onRemove, onEffects, onColor, onMove) {
    const strips = new Map();
    let auxNames = [];
    connectStripReordering(container, onMove);
    const observeWidths = new ResizeObserver(entries => {
      for (const { target } of entries) {
        const view = strips.get(target.dataset.channel);
        if (view) describeStripWidth(view, target.getBoundingClientRect().width);
      }
    });

    function anySolo() {
      return [...strips.values()].some(view => view.input && view.state?.solo);
    }

    function commitGain(view, gain) {
      view.state.gain = gain;
      updateFader(view);
      onControl(view.id, { gain });
    }

    function commit(view, patch) {
      const previousEq = view.state.eq ?? eqDefaults;
      view.state = { ...view.state, ...patch };
      if (patch.eq) view.state.eq = { ...previousEq, ...patch.eq };
      const soloed = anySolo();
      if (Object.hasOwn(patch, "solo")) {
        strips.forEach(other => updateControls(other, soloed, auxNames));
      } else {
        updateControls(view, soloed, auxNames);
      }
      if (Object.hasOwn(patch, "meterPre")) updateMeters(view, performance.now());
      onControl(view.id, patch);
    }

    return {
      update(state) {
        if (!state?.master || !Array.isArray(state.channels)) return;
        const moment = performance.now();
        auxNames = (state.auxes ?? []).map(aux => aux.name);
        const preOutputs = new Map();
        for (const output of state.outputs ?? []) {
          for (const id of output.preInputs ?? []) preOutputs.set(id, (preOutputs.get(id) ?? 0) + 1);
        }
        const channels = [
          ...state.channels, { ...state.master, id: "master" }, ...(state.auxes ?? []), ...(state.outputs ?? []),
        ];
        const channelStates = new Map(channels.map(channel => [channel.id, channel]));
        const order = [...new Set([...(state.stripOrder ?? []), ...channelStates.keys()])]
          .filter(id => channelStates.has(id));
        const soloed = state.channels.some(channel => channel.solo);
        const focused = document.activeElement;
        strips.forEach((view, id) => {
          if (!channelStates.has(id)) {
            observeWidths.unobserve(view.strip);
            view.strip.remove();
            strips.delete(id);
          }
        });
        order.forEach((id, index) => {
          const channel = channelStates.get(id);
          let view = strips.get(id);
          if (!view) {
            view = makeStrip(id, id !== "master" && channel.format === "mono");
            connectFader(view, commitGain);
            connectControls(view, commit, onRoute, onRemove, onEffects, onColor);
            strips.set(id, view);
            observeWidths.observe(view.strip);
          }
          if (container.children[index] !== view.strip) {
            container.insertBefore(view.strip, container.children[index] ?? null);
          }
          view.state = { ...channel, effect: state.effects?.[id], preOutputCount: preOutputs.get(id) ?? 0 };
          describeStripPosition(view, index, order.length);
          updateControls(view, soloed, auxNames);
          updateMeters(view, moment);
        });
        if (document.activeElement !== focused && container.contains(focused)) focused.focus({ preventScroll: true });
      },
    };
  };
})();
