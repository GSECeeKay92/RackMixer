(() => {
  "use strict";

  const elements = Object.fromEntries([
    "mixer-grid", "patch-matrix", "audio-status", "audio-mode", "connection-heading", "backend-message",
    "live-dsp", "live-xruns", "live-rate", "live-buffer", "live-cycle",
    "status-rate", "status-buffer", "mixer-summary", "signal-format", "linux-download", "installer-download",
    "source-download-label", "patch-summary", "app-notice",
    "add-input", "add-output", "add-dialog", "add-form", "add-heading", "channel-name", "add-error",
    "route-dialog", "route-form", "route-heading", "route-options", "route-error", "route-description", "route-empty",
    "pre-route-dialog", "pre-route-form", "pre-route-heading", "pre-route-options", "pre-route-error",
    "pre-route-empty", "pre-route-add",
    "remove-dialog", "remove-form", "remove-channel-name", "remove-error", "console", "console-empty",
    "audio-rate-button", "audio-rate-dialog", "audio-rate-form", "audio-rate-current", "audio-rate-forced",
    "audio-rate-select", "audio-rate-select-field", "audio-rate-scope", "audio-rate-message", "audio-rate-devices",
    "audio-rate-devices-heading", "audio-rate-error",
    "effects-dialog", "effects-heading", "effects-context", "effects-bypass", "effects-bypass-label",
    "effects-reload", "effects-slots", "effects-empty", "effects-form", "effects-search",
    "effects-plugin", "effects-status", "effects-error", "effects-scan", "effects-close", "effects-add",
    "eq-view",
    "color-dialog", "color-form", "color-heading", "color-error", "custom-color",
  ].map(id => [id, document.getElementById(id)]));
  const scopeInputs = [...document.querySelectorAll('input[name="patch-scope"]')];
  const navigation = [...document.querySelectorAll(".primary-nav a")];
  const mixer = window.createMixer(
    elements["mixer-grid"], queueControl, openRoutes, openRemove, openEffects, openColor, moveMixerStrip,
  );
  const patchbay = window.createPatchbay(elements["patch-matrix"], changeConnection);
  const pendingControls = new Map();
  const formatter = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 2 });
  const audioRateForm = elements["audio-rate-form"];
  const audioRateSelect = elements["audio-rate-select"];
  const audioRateSubmit = audioRateForm.querySelector('button[type="submit"]');
  const audioRateDismiss = audioRateForm.querySelector("[data-dismiss]");
  let confirmed;
  let stateRevision = 0;
  let noticeTimeout;
  let audioOffline = false;
  let resettingXruns = false;
  let scopeChosen = false;
  let addType;
  let routeOutputId;
  let preRoute;
  let resumePreRoute;
  let newStrip;
  let removalTarget;
  let removedStrip;
  let audioRateSettings;
  let audioRateEpoch = 0;
  let audioRateSaving = false;
  let deviceReadRevision = 0;
  let awaitingRate;
  const fxDialog = elements["effects-dialog"];
  const fxSelect = elements["effects-plugin"];
  const fxSearch = elements["effects-search"];
  const colorChoices = [...elements["color-form"].querySelectorAll("[data-color]")];
  const customColor = elements["custom-color"];
  let colorTarget;
  let colorDraft;
  let fxTarget;
  let fxBusy = false;
  let fxCatalog;
  let fxCatalogRevision = 0;
  let fxRack;
  let showEq = true;
  try { showEq = localStorage.getItem("klangpult-eq-view") !== "hidden"; } catch {}

  function setText(element, content) {
    if (element.textContent !== content) element.textContent = content;
  }

  function selectPatchScope(scope) {
    scopeInputs.forEach(input => { input.checked = input.value === scope; });
    patchbay.setScope(scope);
  }

  function refreshNavigation() {
    const section = location.hash === "#patchbay" ? "#patchbay" : "#mischpult";
    navigation.forEach(link => {
      if (link.hash === section) {
        link.setAttribute("aria-current", "location");
      } else {
        link.removeAttribute("aria-current");
      }
    });
  }

  function showNotice(message, success = false) {
    const notice = elements["app-notice"];
    clearTimeout(noticeTimeout);
    notice.classList.toggle("is-success", success);
    notice.hidden = false;
    setText(notice, message);
    noticeTimeout = setTimeout(() => { notice.hidden = true; }, 5400);
  }

  async function request(url, data, timeout = 4500) {
    const options = { cache: "no-store", signal: AbortSignal.timeout(timeout) };
    if (data) {
      options.method = "POST";
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(data);
    }
    let response;
    let result;
    try {
      response = await fetch(url, options);
      result = await response.json();
    } catch {
      throw new Error("Der lokale Dienst von TASCAM RackMixer ist nicht erreichbar.");
    }
    if (!response.ok) throw new Error(result.error || "Die Aktion ist fehlgeschlagen.");
    return result;
  }

  function renderMixer() {
    if (!confirmed || document.body.dataset.view === "patchbay") return;
    function withPending(channel, id) {
      const updates = pendingControls.get(id);
      return updates ? mergeControls(mergeControls(channel, updates.active), updates.next) : channel;
    }
    const outputs = confirmed.outputs ?? [];
    const auxes = confirmed.auxes ?? [];
    const grid = elements["mixer-grid"];
    const noInputs = confirmed.channels.length === 0;
    elements["console"].classList.toggle("has-no-inputs", noInputs);
    elements["console-empty"].hidden = !noInputs;
    grid.classList.toggle("show-eq", showEq && !noInputs);
    elements["eq-view"].disabled = noInputs;
    elements["eq-view"].setAttribute("aria-pressed", String(showEq));
    grid.style.setProperty("--input-count", confirmed.channels.length);
    grid.style.setProperty("--output-count", outputs.length);
    grid.style.setProperty("--aux-count", auxes.length);
    mixer.update({
      channels: confirmed.channels.map(channel => withPending(channel, channel.id)),
      master: withPending(confirmed.master, "master"),
      outputs: outputs.map(output => withPending(output, output.id)),
      auxes: auxes.map(aux => withPending(aux, aux.id)),
      effects: confirmed.effects,
      stripOrder: confirmed.stripOrder,
    });
    revealNewStrip();
    resumeRoutingAfterAdd();
    reportRemoval();
  }

  function findStrip(id) {
    return elements["mixer-grid"].querySelector(`[data-channel="${CSS.escape(id)}"]`);
  }

  function revealNewStrip() {
    if (!newStrip) return;
    const { id, warning } = newStrip;
    const strip = findStrip(id);
    if (!strip) return;
    newStrip = undefined;
    strip.tabIndex = -1;
    const focusTarget = strip.querySelector(".output-route-button") ?? strip;
    focusTarget.focus({ preventScroll: true });
    strip.scrollIntoView({ block: "nearest", inline: "nearest" });
    const output = strip.classList.contains("output-strip");
    showNotice(warning || `${output ? "Ausgang" : "Eingang"} hinzugefügt. Die neuen Ports stehen in der Patchbay unter „Alle Ports“.`, !warning);
  }

  function renderPatchbay() {
    if (!confirmed || document.body.dataset.view === "mixer") return;
    patchbay.update(confirmed);
    const count = confirmed.connections.length;
    const verb = count === 1 ? "aktive Verbindung" : "aktive Verbindungen";
    setText(elements["patch-summary"], `${count} ${verb}`);
  }

  function renderStatus() {
    const mode = audioOffline ? "offline" : confirmed?.mode;
    const live = mode === "jack" || mode === "pipewire";
    renderLiveStatus(live ? confirmed : undefined);
    const status = elements["audio-status"];
    status.classList.toggle("is-live", live);
    status.classList.toggle("is-offline", audioOffline);
    const label = live ? "JACK verbunden" : mode === "demo" ? "Demo-Modus" : "Offline";
    setText(elements["audio-mode"], label);
    setText(elements["connection-heading"], label);
    const explanation = live
      ? "TASCAM RackMixer ist über die JACK-Schnittstelle mit dem Audio-Server verbunden."
      : "Pegel und Patch-Verbindungen werden in der Demo simuliert.";
    setText(elements["backend-message"], audioOffline
      ? "Verbindung zum lokalen Dienst unterbrochen. Der Verbindungsversuch wird wiederholt."
      : [confirmed?.backendMessage, explanation].filter(Boolean).join(" "));
    const rate = formatRate(audioOffline ? undefined : confirmed?.sampleRate);
    if (!audioOffline) updateCurrentRate(confirmed?.sampleRate);
    const buffer = !audioOffline && confirmed?.bufferSize > 0 ? `${formatter.format(confirmed.bufferSize)} Frames` : "–";
    setText(elements["status-rate"], rate);
    setText(elements["status-buffer"], buffer);
    const signalFormat = elements["signal-format"];
    signalFormat.hidden = audioOffline || !confirmed;
    setText(signalFormat, `${rate}  /  ${buffer}`);
    const inputCount = confirmed?.channels.length ?? 0;
    const outputCount = confirmed?.outputs?.length ?? 0;
    const inputLimit = confirmed?.limits?.channels ?? 24;
    const outputLimit = confirmed?.limits?.outputs ?? 8;
    elements["add-input"].disabled = !confirmed || audioOffline || inputCount >= inputLimit;
    elements["add-output"].disabled = !confirmed || audioOffline || outputCount >= outputLimit;
    elements["add-input"].title = inputCount >= inputLimit ? `Maximal ${inputLimit} Eingänge` : "";
    elements["add-output"].title = outputCount >= outputLimit ? `Maximal ${outputLimit} zusätzliche Ausgänge` : "";
    if (!confirmed) return;
    const inputs = !inputCount ? "Keine Eingänge" : `${inputCount} ${inputCount === 1 ? "Eingang" : "Eingänge"}`;
    const outputs = outputCount ? ` · ${outputCount} ${outputCount === 1 ? "weiterer Ausgang" : "weitere Ausgänge"}` : "";
    setText(elements["mixer-summary"], `${inputs} · Stereo-Master${outputs}`);
    const download = elements["linux-download"];
    download.hidden = !confirmed.downloadUrl;
    if (confirmed.downloadUrl && download.getAttribute("href") !== confirmed.downloadUrl) {
      download.href = confirmed.downloadUrl;
    }
    const installer = elements["installer-download"];
    installer.hidden = !confirmed.installerUrl;
    if (confirmed.installerUrl && installer.getAttribute("href") !== confirmed.installerUrl) {
      installer.href = confirmed.installerUrl;
    }
    setText(elements["source-download-label"], confirmed.installerUrl ? "Quellpaket" : "Linux-Download");
  }

  function renderLiveStatus(state) {
    const { dspLoad, xruns, sampleRate, bufferSize } = state ?? {};
    const reset = elements["live-xruns"];
    const cycle = sampleRate > 0 && bufferSize > 0 ? 1000 * bufferSize / sampleRate : undefined;
    setText(elements["live-dsp"], Number.isFinite(dspLoad) ? `DSP ${Math.round(dspLoad)} %` : "DSP –");
    reset.disabled = !Number.isFinite(xruns);
    const resetLabel = `XRuns ${reset.disabled ? "–" : formatter.format(resettingXruns ? 0 : xruns)}`;
    setText(reset, resetLabel);
    reset.setAttribute("aria-label", reset.disabled ? resetLabel : `${resetLabel} zurücksetzen`);
    reset.setAttribute("aria-disabled", String(resettingXruns || reset.disabled));
    setText(elements["live-rate"], formatRate(sampleRate));
    setText(elements["live-buffer"], bufferSize > 0 ? `${formatter.format(bufferSize)} Frames` : "–");
    setText(elements["live-cycle"], cycle ? `Zyklus ${formatter.format(cycle)} ms` : "Zyklus –");
  }

  async function resetXruns() {
    if (resettingXruns || elements["live-xruns"].disabled) return;
    resettingXruns = true;
    renderStatus();
    try {
      await request("/api/audio/xruns/reset", {});
      // Discard any state request that started before the reset was acknowledged.
      stateRevision += 1;
      if (confirmed?.xruns != null) confirmed.xruns = 0;
    } catch (error) {
      showNotice(error.message);
    } finally {
      resettingXruns = false;
      renderStatus();
    }
  }

  async function poll() {
    const revision = stateRevision;
    try {
      const state = await request("/api/state");
      if (!Array.isArray(state.channels) || !state.master || !Array.isArray(state.connections)) {
        throw new Error("Ungültiger Audio-Zustand.");
      }
      if (revision === stateRevision) {
        if (!confirmed && !scopeChosen && state.mode === "jack") selectPatchScope("all");
        confirmed = state;
        audioOffline = false;
        renderStatus();
        renderMixer();
        renderPatchbay();
        if (fxDialog.open && !fxBusy) renderEffects();
      }
    } catch {
      if (revision === stateRevision) {
        audioOffline = true;
        renderStatus();
      }
    } finally {
      window.setTimeout(poll, audioOffline ? 900 : 100);
    }
  }

  function formatRate(rate) {
    return Number.isFinite(rate) && rate > 0 ? `${formatter.format(rate / 1000)} kHz` : "–";
  }

  function updateCurrentRate(rate) {
    setText(elements["audio-rate-current"], formatRate(rate));
    if (awaitingRate && rate === awaitingRate.target && ["jack", "pipewire"].includes(confirmed?.mode)) {
      awaitingRate = undefined;
      setText(elements["audio-rate-message"], `Der Audiograph meldet jetzt ${formatRate(rate)}.`);
      if (elements["audio-rate-dialog"].open) refreshRateDevices();
    }
  }

  function refreshRateSubmit() {
    audioRateSubmit.disabled = !audioRateSettings?.canChange || audioRateSaving
      || audioRateSelect.value === "" || Number(audioRateSelect.value) === audioRateSettings.forcedRate;
  }

  function renderAudioRateSettings(settings) {
    const forced = settings?.forcedRate;
    const canChange = settings?.canChange === true;
    setText(elements["audio-rate-forced"], forced === 0 ? "Automatisch" : formatRate(forced));
    elements["audio-rate-select-field"].hidden = !canChange;
    audioRateSelect.disabled = !canChange;
    audioRateSubmit.hidden = !canChange;
    setText(audioRateDismiss, "Schließen");
    if (!canChange) {
      refreshRateSubmit();
      return;
    }
    const rates = new Set([0, ...settings.rates]);
    const options = [...rates].map(rate => new Option(rate === 0 ? "Automatisch" : formatRate(rate), rate));
    if (!rates.has(forced)) {
      const current = new Option(forced == null ? "Abtastrate wählen" : formatRate(forced), "");
      current.disabled = true;
      options.unshift(current);
    }
    audioRateSelect.replaceChildren(...options);
    audioRateSelect.value = rates.has(forced) ? String(forced) : "";
    const demo = settings.mode === "demo";
    elements["audio-rate-scope"].hidden = demo;
    if (demo) {
      audioRateSelect.removeAttribute("aria-describedby");
    } else {
      audioRateSelect.setAttribute("aria-describedby", "audio-rate-scope");
    }
    refreshRateSubmit();
  }

  function renderRateDevices(settings) {
    const list = elements["audio-rate-devices"];
    const rows = (settings?.devices ?? []).map(device => {
      const row = document.createElement("div");
      row.className = "audio-rate-device";
      const name = document.createElement("strong");
      name.className = "audio-rate-device-name";
      name.textContent = device.name;
      const value = document.createElement("span");
      value.className = "audio-rate-device-rate";
      const rates = [];
      if (device.captureRate > 0) rates.push(`Eingang ${formatRate(device.captureRate)}`);
      if (device.playbackRate > 0) rates.push(`Ausgang ${formatRate(device.playbackRate)}`);
      value.textContent = rates.join(" · ") || "Keine Abtastrate gemeldet";
      row.append(name, value);
      return row;
    });
    setText(elements["audio-rate-devices-heading"], settings?.mode === "demo" ? "Demo-Geräte" : "USB-Audiogeräte (ALSA)");
    list.replaceChildren(...rows);
    list.parentElement.hidden = rows.length === 0;
  }

  async function refreshRateDevices() {
    const epoch = audioRateEpoch;
    const revision = ++deviceReadRevision;
    try {
      const settings = await request("/api/audio/settings");
      if (epoch === audioRateEpoch && revision === deviceReadRevision) renderRateDevices(settings);
    } catch {
      if (epoch === audioRateEpoch && revision === deviceReadRevision) renderRateDevices();
    }
  }

  async function openAudioRate() {
    const epoch = ++audioRateEpoch;
    audioRateSettings = undefined;
    renderAudioRateSettings();
    renderRateDevices();
    setText(elements["audio-rate-message"], "Audio-Einstellungen werden ermittelt …");
    elements["audio-rate-error"].hidden = true;
    elements["audio-status"].open = false;
    elements["audio-rate-dialog"].showModal();
    try {
      const settings = await request("/api/audio/settings");
      if (epoch !== audioRateEpoch) return;
      audioRateSettings = settings;
      if (settings.mode !== "pipewire" || settings.forcedRate !== awaitingRate?.target) awaitingRate = undefined;
      const readonly = settings.canChange ? "" : "Der Audio-Server verwaltet die Abtastrate dieser Sitzung.";
      setText(elements["audio-rate-message"], awaitingRate?.message ?? settings.message ?? readonly);
      renderAudioRateSettings(settings);
      renderRateDevices(settings);
      updateCurrentRate(settings.sampleRate);
    } catch (error) {
      if (epoch !== audioRateEpoch) return;
      setText(elements["audio-rate-message"], "Die Audio-Einstellungen sind derzeit nicht verfügbar.");
      setText(elements["audio-rate-error"], error.message);
      elements["audio-rate-error"].hidden = false;
    }
  }

  async function applyAudioRate(event) {
    event.preventDefault();
    if (audioRateSubmit.disabled) return;
    const rate = Number(audioRateSelect.value);
    audioRateSaving = true;
    audioRateSelect.disabled = true;
    audioRateDismiss.disabled = true;
    elements["audio-rate-error"].hidden = true;
    setText(elements["audio-rate-message"], "Abtastrate wird übernommen …");
    refreshRateSubmit();
    try {
      const applied = await request("/api/audio/rate", { rate }, 8000);
      stateRevision += 1;
      audioRateSettings = { ...audioRateSettings, forcedRate: applied.forcedRate };
      if (confirmed) confirmed.sampleRate = applied.sampleRate;
      const message = applied.message || (applied.pending
        ? "Die Vorgabe ist gesetzt. Der Audiograph meldet noch die bisherige Abtastrate."
        : applied.forcedRate ? `Abtastrate auf ${formatRate(applied.sampleRate)} eingestellt.` : "Automatische Abtastrate gewählt.");
      awaitingRate = applied.pending && applied.forcedRate > 0 && applied.forcedRate !== applied.sampleRate
        ? { target: applied.forcedRate, message } : undefined;
      setText(elements["audio-rate-message"], message);
      renderAudioRateSettings(audioRateSettings);
      renderStatus();
      refreshRateDevices();
    } catch (error) {
      setText(elements["audio-rate-error"], error.message);
      elements["audio-rate-error"].hidden = false;
      setText(elements["audio-rate-message"], awaitingRate?.message ?? "");
    } finally {
      audioRateSaving = false;
      audioRateDismiss.disabled = false;
      audioRateSelect.disabled = !audioRateSettings?.canChange;
      refreshRateSubmit();
    }
  }

  function mergeControls(previous, patch) {
    const updated = { ...previous, ...patch };
    if (patch?.eq) updated.eq = { ...previous.eq, ...patch.eq };
    return updated;
  }

  function queueControl(id, patch) {
    let updates = pendingControls.get(id);
    if (!updates) {
      let finish;
      const finished = new Promise(resolve => { finish = resolve; });
      updates = { next: {}, active: null, timer: null, finished, finish };
      pendingControls.set(id, updates);
    }
    updates.next = mergeControls(updates.next, patch);
    if (!updates.timer && !updates.active) {
      updates.timer = window.setTimeout(() => flushControls(id, updates), 30);
    }
  }

  function channelState(id) {
    if (id === "master") return confirmed?.master;
    const key = id.startsWith("out") ? "outputs" : id.startsWith("aux") ? "auxes" : "channels";
    return confirmed?.[key]?.find(item => item.id === id);
  }

  async function sendControls(id, patch) {
    const master = id === "master";
    const endpoint = master ? "/api/master" : id.startsWith("aux") ? "/api/aux"
      : id.startsWith("out") ? "/api/output" : "/api/channel";
    await request(endpoint, master ? patch : { id, ...patch });
    stateRevision += 1;
    const channel = channelState(id);
    if (channel) Object.assign(channel, mergeControls(channel, patch));
  }

  async function flushControls(id, updates) {
    const patch = updates.next;
    updates.timer = null;
    updates.active = patch;
    updates.next = {};
    try {
      await sendControls(id, patch);
    } catch (error) {
      showNotice(error.message);
    } finally {
      updates.active = null;
      if (Object.keys(updates.next).length) {
        updates.timer = window.setTimeout(() => flushControls(id, updates), 30);
      } else {
        pendingControls.delete(id);
        updates.finish();
      }
      renderMixer();
    }
  }

  async function moveMixerStrip(id, target, side) {
    try {
      const { stripOrder } = await request("/api/mixer/order", { id, target, side });
      stateRevision += 1;
      confirmed.stripOrder = stripOrder;
      renderMixer();
      return true;
    } catch (error) {
      showNotice(error.message);
      return false;
    }
  }

  async function changeConnection(source, destination, connected) {
    try {
      await request("/api/patch", { source, destination, connected });
      stateRevision += 1;
      if (confirmed) {
        confirmed.connections = confirmed.connections.filter(item => item.source !== source || item.destination !== destination);
        if (connected) confirmed.connections.push({ source, destination });
        renderPatchbay();
      }
    } catch (error) {
      showNotice(error.message);
      throw error;
    }
  }

  function openAdd(type, format) {
    addType = type;
    const form = elements["add-form"];
    form.reset();
    if (format) form.elements.format.value = format;
    elements["add-error"].hidden = true;
    setText(elements["add-heading"], type === "input" ? "Eingang hinzufügen" : "Ausgang hinzufügen");
    elements["channel-name"].placeholder = type === "input" ? "z. B. Mikrofon" : "z. B. Monitor";
    elements["audio-status"].open = false;
    elements["add-dialog"].showModal();
  }

  function selectColor(color) {
    colorDraft = color || null;
    customColor.value = colorDraft ?? "#b7a3ff";
    for (const choice of colorChoices) {
      choice.setAttribute("aria-pressed", String(choice.dataset.color === (colorDraft ?? "")));
    }
  }

  function openColor(id, color) {
    colorTarget = id;
    const name = id === "master" ? "Master" : channelState(id)?.name ?? id;
    setText(elements["color-heading"], `Kanalfarbe · ${name}`);
    elements["color-error"].hidden = true;
    selectColor(color);
    elements["audio-status"].open = false;
    elements["color-dialog"].showModal();
  }

  function effectButton(label, title, action, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "dialog-secondary";
    button.textContent = label;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.disabled = disabled || fxBusy;
    button.addEventListener("click", action);
    return button;
  }

  function renderEffects(force = false) {
    const rack = confirmed.effects?.[fxTarget];
    const signature = JSON.stringify(rack);
    if (!force && signature === fxRack) return;
    fxRack = signature;
    const plugins = rack?.plugins ?? [];
    elements["effects-empty"].hidden = Boolean(plugins.length);
    elements["effects-bypass-label"].hidden = !plugins.length;
    elements["effects-bypass"].checked = Boolean(rack?.bypass);
    elements["effects-bypass"].disabled = fxBusy;
    elements["effects-reload"].hidden = !rack?.error;
    elements["effects-reload"].disabled = fxBusy;
    const slots = plugins.map((plugin, index) => {
      const slot = document.createElement("li");
      const title = document.createElement("span");
      title.textContent = `${plugin.name} · ${plugin.format.toUpperCase()}`;
      const commands = document.createElement("div");
      commands.className = "effect-commands";
      commands.append(
        effectButton("↑", `${plugin.name} nach oben verschieben`,
          () => editEffect("move", { index, position: index - 1 }), index === 0),
        effectButton("↓", `${plugin.name} nach unten verschieben`,
          () => editEffect("move", { index, position: index + 1 }), index === plugins.length - 1),
        effectButton("Editor", `Editor für ${plugin.name} öffnen`, () => editEffect("editor", { index }),
          confirmed.mode === "demo"),
        effectButton("×", `${plugin.name} entfernen`, () => editEffect("remove", { index })),
      );
      slot.append(title, commands);
      return slot;
    });
    elements["effects-slots"].replaceChildren(...slots);
    if (rack?.error) effectError(rack.error);
  }

  function effectError(message) {
    setText(elements["effects-error"], message);
    elements["effects-error"].hidden = !message;
  }

  function showEffectCatalog() {
    const selection = fxSelect.value;
    const query = fxSearch.value.trim().toLocaleLowerCase();
    const plugins = fxCatalog?.plugins ?? [];
    const filtered = plugins.filter(plugin =>
      `${plugin.name} ${plugin.format}`.toLocaleLowerCase().includes(query));
    const signature = JSON.stringify(filtered);
    if (fxSelect.dataset.plugins !== signature) {
      fxSelect.dataset.plugins = signature;
      const options = filtered.map(plugin => new Option(
        `${plugin.name} · ${plugin.format.toUpperCase()}`, plugin.pluginId
      ));
      fxSelect.replaceChildren(...options);
      if (filtered.some(plugin => plugin.pluginId === selection)) fxSelect.value = selection;
    }
    fxSelect.disabled = fxBusy || !filtered.length;
    elements["effects-add"].disabled = fxSelect.disabled;
    elements["effects-scan"].disabled = fxBusy || fxCatalog?.scanning || fxCatalog?.mode === "demo";
    let status = "";
    if (fxCatalog?.mode === "demo") status = "Demo-Plugins zur Vorschau. Die Audioverarbeitung erfolgt in der Desktop-Anwendung.";
    else if (fxCatalog?.mode === "unavailable") status = "Der Carla-Plugin-Host fehlt auf diesem System.";
    else if (!fxCatalog || fxCatalog.scanning) status = "VST-Plugins werden gesucht …";
    else if (!plugins.length) status = "Keine nativen Linux-VST2- oder VST3-Audioeffekte gefunden.";
    else if (!filtered.length) status = "Keine Plugins für diesen Suchbegriff.";
    setText(elements["effects-status"], status);
  }

  async function fetchEffectCatalog(refresh = false, revision = ++fxCatalogRevision) {
    try {
      const catalog = await request(`/api/effects/catalog${refresh ? "?refresh=1" : ""}`);
      if (!fxDialog.open || revision !== fxCatalogRevision) return;
      fxCatalog = catalog;
      showEffectCatalog();
      if (catalog.scanning) window.setTimeout(() => {
        if (fxDialog.open && revision === fxCatalogRevision) fetchEffectCatalog(false, revision);
      }, 850);
    } catch (error) {
      if (fxDialog.open && revision === fxCatalogRevision) effectError(error.message);
    }
  }

  function openEffects(id) {
    if (!confirmed) return;
    fxTarget = id;
    const groups = [...confirmed.channels, ...confirmed.auxes, ...confirmed.outputs];
    const name = id === "master" ? "Master" : groups.find(strip => strip.id === id)?.name;
    setText(elements["effects-heading"], `Inserts · ${name}`);
    setText(elements["effects-context"], id.startsWith("aux")
      ? "Die Sends zum Aux-Bus laufen gemeinsam durch diese Effektkette."
      : "Die Effektkette sitzt vor dem Kanalfader.");
    fxSearch.value = "";
    effectError("");
    renderEffects(true);
    showEffectCatalog();
    fxDialog.showModal();
    fetchEffectCatalog();
  }

  async function editEffect(action, fields = {}) {
    if (fxBusy) return;
    fxBusy = true;
    effectError("");
    renderEffects(true);
    showEffectCatalog();
    try {
      const result = await request("/api/effects", { id: fxTarget, action, ...fields }, 45000);
      if (result.effects) {
        stateRevision += 1;
        confirmed.effects = result.effects;
        renderMixer();
      }
      if (result.warning || result.message) showNotice(result.warning || result.message);
    } catch (error) {
      effectError(error.message);
    } finally {
      fxBusy = false;
      renderEffects(true);
      showEffectCatalog();
    }
  }

  async function createChannel(data) {
    const format = data.get("format");
    const name = data.get("name").trim();
    const channel = { type: addType, format };
    if (name) channel.name = name;
    const result = await request("/api/channels", channel);
    stateRevision += 1;
    newStrip = result;
    if (resumePreRoute) resumePreRoute.created = result.id;
    scopeChosen = true;
    selectPatchScope("all");
  }

  function openRoutes(id) {
    if (id.startsWith("ch")) {
      openPreRoutes(id);
      return;
    }
    const output = confirmed?.outputs?.find(item => item.id === id);
    if (!output) return;
    routeOutputId = id;
    elements["route-error"].hidden = true;
    setText(elements["route-heading"], `Quellen für ${output.name}`);
    const selection = new Set(output.inputs);
    const list = elements["route-options"];
    const labels = confirmed.channels.map(channel => {
      const label = document.createElement("label");
      label.className = "route-option";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "inputs";
      checkbox.value = channel.id;
      checkbox.checked = selection.has(channel.id);
      label.append(checkbox, channel.name);
      if (output.preInputs?.includes(channel.id)) {
        const mode = document.createElement("span");
        mode.className = "route-mode";
        mode.setAttribute("aria-hidden", "true");
        mode.textContent = "PRE";
        checkbox.setAttribute("aria-description", "Pre-Fader-Zuweisung");
        label.append(mode);
      }
      return label;
    });
    const noInputs = labels.length === 0;
    list.replaceChildren(list.querySelector("legend"), ...labels);
    list.hidden = noInputs;
    elements["route-description"].hidden = noInputs;
    elements["route-empty"].hidden = !noInputs;
    const routeForm = elements["route-form"];
    routeForm.querySelector('button[type="submit"]').hidden = noInputs;
    setText(routeForm.querySelector("[data-dismiss]"), noInputs ? "Schließen" : "Abbrechen");
    elements["audio-status"].open = false;
    elements["route-dialog"].showModal();
  }

  async function saveRoutes(data) {
    const inputs = data.getAll("inputs");
    const { preInputs } = await request("/api/output", { id: routeOutputId, inputs });
    stateRevision += 1;
    const output = confirmed?.outputs?.find(item => item.id === routeOutputId);
    if (output) Object.assign(output, { inputs, preInputs });
    renderMixer();
  }

  function openPreRoutes(id, draft = {}) {
    const source = channelState(id);
    if (!source) return;
    const outputs = confirmed.outputs ?? [];
    const list = elements["pre-route-options"];
    const modes = new Map();
    const rows = outputs.map(output => {
      let mode = "off";
      if (output.inputs.includes(id)) mode = output.preInputs?.includes(id) ? "pre" : "post";
      modes.set(output.id, mode);
      const label = document.createElement("label");
      label.className = "route-option pre-route-option";
      const name = document.createElement("span");
      name.textContent = `${output.name} · ${output.format === "mono" ? "Mono" : "Stereo"}`;
      const select = document.createElement("select");
      select.name = output.id;
      select.append(new Option("Aus", "off"), new Option("Pre-Fader", "pre"), new Option("Post-Fader", "post"));
      select.value = draft[output.id] ?? mode;
      label.append(name, select);
      return label;
    });

    preRoute = { id, modes };
    setText(elements["pre-route-heading"], `Pre-Fader-Routing · ${source.name}`);
    list.replaceChildren(list.querySelector("legend"), ...rows);
    list.hidden = !rows.length;
    elements["pre-route-empty"].hidden = Boolean(rows.length);
    elements["pre-route-error"].hidden = true;
    elements["pre-route-form"].querySelector('button[type="submit"]').hidden = !rows.length;
    elements["pre-route-add"].disabled = audioOffline || outputs.length >= (confirmed.limits?.outputs ?? 8);
    elements["audio-status"].open = false;
    elements["pre-route-dialog"].showModal();
  }

  function routingChanges(data) {
    return Object.fromEntries([...data].filter(([id, mode]) => preRoute.modes.get(id) !== mode));
  }

  async function savePreRoutes(data) {
    const routes = routingChanges(data);
    if (!Object.keys(routes).length) return;
    const add = elements["pre-route-add"];
    const wasDisabled = add.disabled;
    add.disabled = true;
    try {
      const { assignments } = await request("/api/routing/input", { id: preRoute.id, routes });
      stateRevision += 1;
      for (const output of confirmed.outputs ?? []) {
        if (assignments[output.id]) Object.assign(output, assignments[output.id]);
      }
      renderMixer();
    } finally {
      add.disabled = wasDisabled;
    }
  }

  function addRoutingOutput() {
    const source = channelState(preRoute.id);
    if (!source) return;
    resumePreRoute = { id: preRoute.id, draft: routingChanges(new FormData(elements["pre-route-form"])) };
    elements["pre-route-dialog"].close();
    openAdd("output", source.format);
  }

  function resumeRoutingAfterAdd() {
    if (!resumePreRoute || elements["add-dialog"].open) return;
    const { id, draft, created } = resumePreRoute;
    if (created && !channelState(created)) return;
    resumePreRoute = undefined;
    if (created) draft[created] = "pre";
    openPreRoutes(id, draft);
  }

  function openRemove(id, button) {
    const input = confirmed?.channels.find(item => item.id === id);
    const visibleStrip = input ?? confirmed?.outputs?.find(item => item.id === id);
    if (!visibleStrip) return;
    const updates = pendingControls.get(id);
    const name = updates?.next.name ?? updates?.active?.name ?? visibleStrip.name;
    const strip = button.closest(".channel-strip");
    const neighbors = [strip.nextElementSibling, strip.previousElementSibling].map(item => item?.dataset.channel);
    removalTarget = { id, name, input: Boolean(input), neighbors };
    setText(elements["remove-channel-name"], `„${name}“`);
    elements["remove-error"].hidden = true;
    elements["audio-status"].open = false;
    elements["remove-dialog"].showModal();
  }

  async function removeChannel() {
    const { id } = removalTarget;
    await pendingControls.get(id)?.finished;
    const result = await request("/api/channel/remove", { id });
    stateRevision += 1;
    removedStrip = { ...removalTarget, warning: result.warning };
  }

  function reportRemoval() {
    if (!removedStrip || elements["remove-dialog"].open || findStrip(removedStrip.id)) return;
    const { name, input, neighbors, warning } = removedStrip;
    removedStrip = undefined;
    if (document.activeElement === document.body) {
      const neighbor = neighbors.map(id => id && findStrip(id)).find(Boolean);
      const next = input && confirmed.channels.length === 0
        ? elements["add-input"]
        : neighbor?.querySelector(".fader-input") ?? elements["add-input"];
      next.focus();
    }
    showNotice(warning || `„${name}“ entfernt.`, !warning);
  }

  function bindDialog(prefix, save) {
    const dialog = elements[`${prefix}-dialog`];
    const form = elements[`${prefix}-form`];
    const error = elements[`${prefix}-error`];
    const dismiss = form.querySelector("[data-dismiss]");
    const submit = form.querySelector('button[type="submit"]');
    dismiss.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => {
      if (submit.disabled) event.preventDefault();
    });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      error.hidden = true;
      submit.disabled = true;
      dismiss.disabled = true;
      try {
        await save(new FormData(form));
        dialog.close();
      } catch (failure) {
        setText(error, failure.message);
        error.hidden = false;
      } finally {
        submit.disabled = false;
        dismiss.disabled = false;
      }
    });
  }

  elements["audio-rate-button"].addEventListener("click", openAudioRate);
  elements["live-xruns"].addEventListener("click", resetXruns);
  document.addEventListener("klangpult-window-error", event => showNotice(event.detail));
  audioRateSelect.addEventListener("change", refreshRateSubmit);
  audioRateForm.addEventListener("submit", applyAudioRate);
  elements["effects-close"].addEventListener("click", () => { if (!fxBusy) fxDialog.close(); });
  fxDialog.addEventListener("cancel", event => { if (fxBusy) event.preventDefault(); });
  fxSearch.addEventListener("input", showEffectCatalog);
  elements["effects-scan"].addEventListener("click", () => fetchEffectCatalog(true));
  elements["effects-reload"].addEventListener("click", () => editEffect("reload"));
  elements["effects-bypass"].addEventListener("change", event => editEffect("bypass", { bypass: event.target.checked }));
  elements["effects-form"].addEventListener("submit", event => {
    event.preventDefault();
    if (fxSelect.value) editEffect("add", { pluginId: fxSelect.value });
  });
  audioRateDismiss.addEventListener("click", () => elements["audio-rate-dialog"].close());
  elements["audio-rate-dialog"].addEventListener("cancel", event => {
    if (audioRateSaving) event.preventDefault();
  });
  elements["audio-rate-dialog"].addEventListener("close", () => {
    audioRateEpoch += 1;
    elements["audio-status"].querySelector("summary").focus();
  });
  bindDialog("add", createChannel);
  elements["add-dialog"].addEventListener("close", resumeRoutingAfterAdd);
  bindDialog("color", async () => {
    await sendControls(colorTarget, { color: colorDraft });
    renderMixer();
  });
  customColor.addEventListener("input", () => selectColor(customColor.value));
  colorChoices.forEach(choice => choice.addEventListener("click", () => selectColor(choice.dataset.color)));
  bindDialog("route", saveRoutes);
  bindDialog("pre-route", savePreRoutes);
  elements["pre-route-add"].addEventListener("click", addRoutingOutput);
  bindDialog("remove", removeChannel);
  elements["remove-dialog"].addEventListener("close", reportRemoval);
  elements["add-input"].addEventListener("click", () => openAdd("input"));
  elements["add-output"].addEventListener("click", () => openAdd("output"));
  elements["eq-view"].addEventListener("click", () => {
    showEq = !showEq;
    try { localStorage.setItem("klangpult-eq-view", showEq ? "shown" : "hidden"); } catch {}
    renderMixer();
  });
  window.addEventListener("storage", event => {
    if (event.key === "klangpult-eq-view") {
      showEq = event.newValue !== "hidden";
      renderMixer();
    }
  });
  scopeInputs.forEach(input => input.addEventListener("change", () => {
    scopeChosen = true;
    selectPatchScope(input.value);
  }));
  document.addEventListener("click", event => {
    const status = elements["audio-status"];
    if (status.open && !status.contains(event.target)) status.open = false;
  });
  document.addEventListener("keydown", event => {
    const status = elements["audio-status"];
    if (event.key === "Escape" && status.open) {
      status.open = false;
      status.querySelector("summary").focus();
    }
  });
  window.addEventListener("hashchange", refreshNavigation);
  refreshNavigation();
  selectPatchScope(scopeInputs.find(input => input.checked).value);
  poll();
})();
