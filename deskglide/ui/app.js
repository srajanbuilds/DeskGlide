(() => {
  let state = {
    providers: [],
    settings: {},
    running: false,
    paused: false,
    liveActive: false,
    wakeActive: false,
    wakeState: "off",
  };

  const $ = (id) => document.getElementById(id);

  function addFeedItem(text, cls = "info", meta = "") {
    const feed = $("feed");
    const empty = feed.querySelector(".empty");
    if (empty) empty.remove();
    const div = document.createElement("div");
    div.className = `item ${cls}`;
    div.textContent = text;
    if (meta) {
      const s = document.createElement("small");
      s.textContent = meta;
      div.appendChild(s);
    }
    feed.prepend(div);
  }

  function setStatus(label, cls = "") {
    const pill = $("statusPill");
    pill.textContent = label;
    pill.className = `status-pill ${cls}`;
  }

  function syncRunButtons() {
    $("stopBtn").hidden = !state.running;
    $("pauseBtn").hidden = !state.running;
    $("pauseBtn").textContent = state.paused ? "Resume" : "Pause";
    $("runBtn").textContent = state.running ? "Steer" : "Run";
  }

  function syncWakeUI() {
    const enabled = !!state.settings.wake_word_enabled || state.wakeActive;
    const isPhrase = ($("wakeTriggerSelect")?.value || state.settings.wake_trigger || "double_snap") === "phrase";
    const btn = $("wakeBtn");
    if (btn) {
      btn.classList.toggle("wake-on", enabled);
      btn.classList.toggle("recording", state.wakeState === "listening");
      if (state.wakeState === "listening") {
        btn.textContent = "Listening...";
      } else if (enabled) {
        btn.textContent = isPhrase ? "Phrase Wake: On" : "Snap Wake: On";
      } else {
        btn.textContent = isPhrase ? "Phrase Wake: Off" : "Snap Wake: Off";
      }
    }
    const phraseWrap = $("wakePhraseWrap");
    const sensWrap = $("wakeSensitivityWrap");
    const phraseMsg = $("wakePhraseMsg");
    if (phraseWrap) phraseWrap.hidden = !isPhrase;
    if (sensWrap) sensWrap.style.opacity = isPhrase ? "0.5" : "1";
    if (phraseMsg) phraseMsg.hidden = !isPhrase;
  }

  function updateProviderMeta() {
    const pid = $("providerSelect").value;
    const p = state.providers.find((x) => x.id === pid);
    if (!p) return;
    $("providerBadge").textContent = `${p.label} · ${$("modelInput").value || p.default_model}`;
    $("keyStatus").textContent = p.needs_key
      ? p.has_key ? "Key saved in Windows Credential Manager." : "No key saved yet."
      : "No API key needed for local provider.";
    $("getKeyLink").style.display = p.key_url ? "inline" : "none";
    $("getKeyLink").dataset.url = p.key_url || "";
    const dl = $("modelOptions");
    if (dl) {
      dl.innerHTML = "";
      (p.models || [p.default_model]).forEach((m) => {
        const o = document.createElement("option");
        o.value = m;
        dl.appendChild(o);
      });
    }
  }

  function renderMemory(facts) {
    const ul = $("memList");
    ul.innerHTML = "";
    if (!facts || !facts.length) {
      const li = document.createElement("li");
      li.textContent = "No saved facts yet.";
      li.style.color = "#94a3b8";
      ul.appendChild(li);
      return;
    }
    facts.forEach((f) => {
      const li = document.createElement("li");
      li.textContent = f;
      ul.appendChild(li);
    });
  }

  function renderPinned(tasks) {
    state.settings.pinned_tasks = tasks || [];
    const bar = $("pinnedBar");
    if (!bar) return;
    bar.innerHTML = "";
    if (!state.settings.pinned_tasks.length) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    state.settings.pinned_tasks.forEach((task) => {
      const chip = document.createElement("span");
      chip.className = "pin-chip";
      const lbl = document.createElement("span");
      lbl.textContent = task.length > 32 ? task.slice(0, 31) + "..." : task;
      lbl.title = task;
      lbl.onclick = () => { $("goalInput").value = task; runTask(false); };
      const x = document.createElement("span");
      x.className = "pin-x";
      x.textContent = "x";
      x.title = "Unpin";
      x.onclick = async (e) => {
        e.stopPropagation();
        renderPinned(await window.pywebview.api.toggle_pin_task(task));
      };
      chip.append(lbl, x);
      bar.appendChild(chip);
    });
  }

  async function refreshWindows() {
    const sel = $("windowPickerSelect");
    if (!sel) return;
    try {
      const wins = await window.pywebview.api.list_windows();
      sel.innerHTML = '<option value="">Pick an open window...</option>';
      const seen = new Set();
      (wins || []).forEach((w) => {
        const proc = (w.process_name || "").replace(/\.exe$/i, "");
        const key = proc || w.title;
        if (!key || seen.has(key.toLowerCase())) return;
        seen.add(key.toLowerCase());
        const opt = document.createElement("option");
        opt.value = key;
        opt.textContent = `${w.title.slice(0, 42)} (${w.process_name || "app"})`;
        sel.appendChild(opt);
      });
    } catch (_) {}
  }

  function renderRuns(runs) {
    const box = $("runsList");
    box.innerHTML = "";
    if (!runs || !runs.length) {
      box.innerHTML = `<div class="empty">No task history yet.</div>`;
      return;
    }
    runs.forEach((r) => {
      const card = document.createElement("div");
      card.className = "run-card";
      const top = document.createElement("div");
      top.className = "row";
      const title = document.createElement("b");
      title.textContent = r.goal || "(untitled)";
      const actions = document.createElement("div");
      actions.className = "run-actions";
      const pinBtn = document.createElement("button");
      pinBtn.className = "link-btn";
      const isPinned = (state.settings.pinned_tasks || []).includes(r.goal || "");
      pinBtn.textContent = isPinned ? "Unpin" : "Pin";
      pinBtn.onclick = async () => {
        if (!r.goal) return;
        const updated = await window.pywebview.api.toggle_pin_task(r.goal);
        renderPinned(updated);
        pinBtn.textContent = updated.includes(r.goal) ? "Unpin" : "Pin";
      };
      const rerun = document.createElement("button");
      rerun.className = "link-btn";
      rerun.textContent = "Run again";
      rerun.onclick = () => {
        $("goalInput").value = r.goal || "";
        switchTab("run");
        runTask(false);
      };
      actions.append(pinBtn, rerun);
      top.append(title, actions);
      const meta = document.createElement("small");
      meta.className = "muted";
      meta.textContent = `${r.provider || ""} · ${r.mode || ""} · ${r.duration_s ?? 0}s · ${r.ok ? "OK" : "Stopped"}`;
      card.append(top, meta);
      if (r.message) {
        const msg = document.createElement("div");
        msg.style.fontSize = "11.5px";
        msg.textContent = r.message;
        card.append(msg);
      }
      box.appendChild(card);
    });
  }

  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    if (name === "history") {
      window.pywebview.api.get_runs().then(renderRuns);
    } else if (name === "privacy") {
      refreshWindows();
    }
  }

  async function runTask(demo = false) {
    const goal = $("goalInput").value.trim() || (demo ? "Show me how DeskGlide works" : "");
    if (!goal) return;
    if (demo) {
      await window.pywebview.api.run_task(goal, true);
    } else {
      await window.pywebview.api.run_task(goal, false);
    }
    if (!state.running) {
      state.running = true;
      state.paused = false;
      setStatus("Running", "running");
      syncRunButtons();
    } else {
      $("goalInput").value = "";
    }
  }

  window.__deskglideEvent = (ev) => {
    switch (ev.type) {
      case "status":
        setStatus(
          ev.status === "running" ? "Running" :
          ev.status === "paused" ? "Paused" :
          ev.status === "transcribing" ? "Listening..." :
          ev.status === "stopping" ? "Stopping..." : "Ready",
          ev.status
        );
        if (ev.status === "paused") state.paused = true;
        if (ev.status === "running") { state.running = true; state.paused = false; }
        syncRunButtons();
        if (ev.message) addFeedItem(ev.message, ev.status === "paused" ? "warn" : "info");
        break;
      case "step":
        addFeedItem(ev.step?.summary || "Step", "info", ev.step?.ms ? `${ev.step.ms} ms` : "");
        break;
      case "transcript":
        $("goalInput").value = ev.text || "";
        addFeedItem(`Heard: "${ev.text}"`, "ok");
        break;
      case "mic_state":
        $("micBtn").classList.toggle("recording", !!ev.recording);
        $("micBtn").textContent = ev.recording ? "Stop Mic" : "Mic";
        if (ev.recording) setStatus("Listening...", "recording");
        break;
      case "live_state":
        state.liveActive = !!ev.active;
        $("liveBtn").classList.toggle("active", state.liveActive);
        $("liveBtn").textContent = state.liveActive ? "End Live Mode" : "Start Live Mode";
        $("muteBtn").disabled = !state.liveActive;
        $("muteBtn").textContent = ev.muted ? "Unmute" : "Mute";
        break;
      case "live_text":
        addFeedItem(ev.text, "info", "Live");
        break;
      case "wake_state":
        state.wakeActive = !!ev.active;
        state.wakeState = ev.state || (ev.active ? "armed" : "off");
        if (ev.trigger) state.settings.wake_trigger = ev.trigger;
        state.settings.wake_word_enabled = !!ev.active;
        if ($("wakeEnabledChk")) $("wakeEnabledChk").checked = !!ev.active;
        if (ev.state === "listening") {
          setStatus("Listening...", "recording");
        } else if (ev.state === "loading") {
          setStatus("Loading Wake...", "running");
        } else if (ev.state === "armed" && !state.running) {
          setStatus("Ready", "");
        }
        syncWakeUI();
        if (ev.message) addFeedItem(ev.message, ev.state === "error" ? "warn" : "info");
        break;
      case "confirm":
        $("confirmText").textContent = ev.reason || "Approve this action?";
        $("confirmModal").hidden = false;
        break;
      case "done":
        state.running = false;
        state.paused = false;
        setStatus(ev.status === "ok" ? "Done" : "Ready", ev.status === "ok" ? "" : "warn");
        syncRunButtons();
        addFeedItem(ev.message || "Finished.", ev.status === "ok" ? "ok" : "warn");
        break;
      case "error":
        state.running = false;
        state.paused = false;
        setStatus("Error", "error");
        syncRunButtons();
        addFeedItem(ev.message || "Error", "err");
        break;
    }
  };

  async function init() {
    const data = await window.pywebview.api.get_bootstrap();
    state.providers = data.providers || [];
    state.settings = data.settings || {};
    state.running = !!data.running;
    state.paused = !!data.paused;

    const sel = $("providerSelect");
    sel.innerHTML = "";
    state.providers.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.label;
      sel.appendChild(opt);
    });

    sel.value = state.settings.provider || "gemini";
    $("modelInput").value = state.settings.model || "";
    $("customUrlInput").value = state.settings.custom_base_url || "";
    $("modeSelect").value = state.settings.mode || "act";
    $("sttModeSelect").value = state.settings.stt_mode || "provider";
    $("langSelect").value = state.settings.language || "auto";
    $("whisperUrlInput").value = state.settings.whisper_url || "http://127.0.0.1:8178/v1";
    $("wakeEnabledChk").checked = !!state.settings.wake_word_enabled;
    $("wakeTriggerSelect").value = state.settings.wake_trigger || "double_snap";
    $("wakeSensitivitySelect").value = state.settings.wake_sensitivity || "balanced";
    $("wakePhraseInput").value = state.settings.wake_phrase || "hey glide";
    $("wakeLangSelect").value = state.settings.wake_model_lang || "en-us";
    state.wakeActive = !!data.wake_active;
    state.wakeState = data.wake_active ? "armed" : "off";
    state.liveActive = !!data.live_active;
    $("liveBtn").classList.toggle("active", state.liveActive);
    $("liveBtn").textContent = state.liveActive ? "End Live Mode" : "Start Live Mode";
    $("muteBtn").disabled = !state.liveActive;
    $("confirmRiskyChk").checked = state.settings.confirm_risky !== false;
    $("pauseMouseChk").checked = state.settings.pause_on_mouse !== false;
    $("overlayChk").checked = state.settings.show_overlay !== false;
    $("ttsChk").checked = state.settings.tts_enabled !== false;

    $("sharedAppInput").value = state.settings.shared_app || "";
    $("blockedAppsInput").value = (state.settings.blocked_apps || []).join(", ");
    $("mcpEnabledChk").checked = !!state.settings.mcp_http_enabled;
    $("mcpPortInput").value = state.settings.mcp_http_port || 47821;
    $("mcpTokenInput").value = state.settings.mcp_token || "";

    renderMemory(data.memory || []);
    renderRuns(data.runs || []);
    renderPinned(state.settings.pinned_tasks || []);
    updateProviderMeta();
    syncRunButtons();
    syncWakeUI();
  }

  // Events
  document.querySelectorAll(".tab").forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
  $("runBtn").onclick = () => runTask(false);
  $("demoBtn").onclick = () => runTask(true);
  $("stopBtn").onclick = () => window.pywebview.api.stop_task();
  $("pauseBtn").onclick = () => window.pywebview.api.pause_or_resume();
  $("micBtn").onclick = () => window.pywebview.api.toggle_mic();
  $("liveBtn").onclick = () => window.pywebview.api.toggle_live();
  $("muteBtn").onclick = () => window.pywebview.api.toggle_live_mute();
  $("wakeBtn").onclick = async () => {
    const res = await window.pywebview.api.toggle_wake_word();
    state.settings.wake_word_enabled = !!res.enabled;
    state.wakeActive = !!res.active;
    state.wakeState = res.enabled ? "armed" : "off";
    if ($("wakeEnabledChk")) $("wakeEnabledChk").checked = !!res.enabled;
    syncWakeUI();
  };
  $("wakeTriggerSelect").onchange = () => syncWakeUI();
  $("wakePhraseInput").onblur = async () => {
    if ($("wakeTriggerSelect").value !== "phrase") return;
    const v = await window.pywebview.api.validate_wake_phrase($("wakePhraseInput").value, $("wakeLangSelect").value);
    $("wakePhraseMsg").textContent = v.message || "";
  };
  $("clearFeedBtn").onclick = () => { $("feed").innerHTML = `<div class="empty">Cleared.</div>`; };
  $("approveBtn").onclick = () => { $("confirmModal").hidden = true; window.pywebview.api.respond_confirm(true); };
  $("denyBtn").onclick = () => { $("confirmModal").hidden = true; window.pywebview.api.respond_confirm(false); };
  $("goalInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runTask(false); }
  });
  $("modeSelect").onchange = () => {
    window.pywebview.api.save_settings({ mode: $("modeSelect").value });
  };
  $("providerSelect").onchange = () => {
    const p = state.providers.find((x) => x.id === $("providerSelect").value);
    if (p) { $("modelInput").value = p.default_model; $("customUrlInput").value = ""; }
    updateProviderMeta();
  };
  $("getKeyLink").onclick = (e) => {
    e.preventDefault();
    if (e.currentTarget.dataset.url) window.pywebview.api.open_url(e.currentTarget.dataset.url);
  };
  async function saveApiKeyValue(pid, rawValue) {
    const res = await window.pywebview.api.save_api_key(pid, rawValue);
    $("apiKeyInput").value = "";
    const p = state.providers.find((x) => x.id === pid);
    if (p) p.has_key = !!res.has_key;
    updateProviderMeta();
    if (!res.ok) {
      $("keyStatus").textContent = "Failed to save key to Windows Credential Manager.";
    }
    return res;
  }

  $("saveKeyBtn").onclick = async () => {
    const pid = $("providerSelect").value;
    await saveApiKeyValue(pid, $("apiKeyInput").value);
  };
  $("saveSettingsBtn").onclick = async () => {
    const pid = $("providerSelect").value;
    if ($("apiKeyInput").value.trim()) {
      await saveApiKeyValue(pid, $("apiKeyInput").value);
    }
    const patch = {
      provider: pid,
      model: $("modelInput").value.trim(),
      custom_base_url: $("customUrlInput").value.trim(),
      stt_mode: $("sttModeSelect").value,
      language: $("langSelect").value,
      whisper_url: $("whisperUrlInput").value.trim(),
      wake_word_enabled: $("wakeEnabledChk").checked,
      wake_trigger: $("wakeTriggerSelect").value,
      wake_sensitivity: $("wakeSensitivitySelect").value,
      wake_phrase: $("wakePhraseInput").value.trim() || "hey glide",
      wake_model_lang: $("wakeLangSelect").value,
      confirm_risky: $("confirmRiskyChk").checked,
      pause_on_mouse: $("pauseMouseChk").checked,
      show_overlay: $("overlayChk").checked,
      tts_enabled: $("ttsChk").checked,
    };
    if (patch.wake_trigger === "phrase") {
      const v = await window.pywebview.api.validate_wake_phrase(patch.wake_phrase, patch.wake_model_lang);
      $("wakePhraseMsg").textContent = v.message || "";
    }
    const res = await window.pywebview.api.save_settings(patch);
    if (res && res.settings) state.settings = res.settings;
    state.wakeActive = !!state.settings.wake_word_enabled;
    updateProviderMeta();
    syncWakeUI();
    $("settingsMsg").textContent = "Saved!";
    setTimeout(() => ($("settingsMsg").textContent = ""), 2000);
  };
  $("testConnBtn").onclick = async () => {
    const pid = $("providerSelect").value;
    if ($("apiKeyInput").value.trim()) {
      await saveApiKeyValue(pid, $("apiKeyInput").value);
    }
    $("settingsMsg").textContent = "Testing...";
    const res = await window.pywebview.api.test_connection(
      pid,
      $("modelInput").value.trim(),
      $("customUrlInput").value.trim()
    );
    $("settingsMsg").textContent = res.ok
      ? `OK · ${res.latency_ms} ms`
      : `Failed: ${res.error || "check key/model"}`;
  };
  $("savePrivacyBtn").onclick = async () => {
    const blocked = $("blockedAppsInput").value.split(",").map((s) => s.trim()).filter(Boolean);
    const res = await window.pywebview.api.save_settings({
      shared_app: $("sharedAppInput").value.trim(),
      blocked_apps: blocked,
      mcp_http_enabled: $("mcpEnabledChk").checked,
      mcp_http_port: parseInt($("mcpPortInput").value, 10) || 47821,
    });
    if (res && res.settings) {
      state.settings = res.settings;
      $("mcpPortInput").value = state.settings.mcp_http_port;
    }
    $("privacyMsg").textContent = "Saved!";
    setTimeout(() => ($("privacyMsg").textContent = ""), 2000);
  };
  $("addMemBtn").onclick = async () => {
    const v = $("memInput").value.trim();
    if (!v) return;
    $("memInput").value = "";
    renderMemory(await window.pywebview.api.add_memory(v));
  };
  $("clearMemBtn").onclick = async () => renderMemory(await window.pywebview.api.clear_memory());
  $("clearRunsBtn").onclick = async () => renderRuns(await window.pywebview.api.clear_runs());

  if ($("refreshWindowsBtn")) $("refreshWindowsBtn").onclick = refreshWindows;
  if ($("windowPickerSelect")) {
    $("windowPickerSelect").onchange = () => {
      if ($("windowPickerSelect").value) $("sharedAppInput").value = $("windowPickerSelect").value;
    };
  }

  window.addEventListener("pywebviewready", init);
})();
