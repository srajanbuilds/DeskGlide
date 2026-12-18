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
