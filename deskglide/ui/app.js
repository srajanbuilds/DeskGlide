(() => {
  let state = {
    providers: [],
    settings: {},
    running: false,
    paused: false,
    liveActive: false,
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

  function updateProviderMeta() {
    const pid = $("providerSelect").value;
    const p = state.providers.find((x) => x.id === pid);
    if (!p) return;
    $("providerBadge").textContent = `${p.label} · ${$("modelInput").value || p.default_model}`;
    $("keyStatus").textContent = p.needs_key
      ? p.has_key ? "Key saved in Windows Credential Manager." : "No key saved yet."
