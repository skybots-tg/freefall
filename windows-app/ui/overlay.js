/* On-screen companion: the droplet flies to each action's target, leaves a trail,
   ripples on clicks and shows what it types. Dry runs are replayed at a readable
   pace, because their commands arrive all at once. */
(function () {
  "use strict";
  const { invoke } = window.__TAURI__.core;
  const { listen } = window.__TAURI__.event;
  const FF = window.FF;
  const t = FF.t;
  const $ = (s) => document.querySelector(s);

  const buddy = $("#buddy");
  const pill = $("#pill");
  const pillText = $("#pill-text");
  const typing = $("#typing");
  const canvas = $("#trail");
  const ctx = canvas.getContext("2d");

  let geo = { x: 0, y: 0, width: 0, height: 0, scale: window.devicePixelRatio || 1, live: false };
  let pos = { x: innerWidth / 2, y: innerHeight / 2 };
  let task = null;
  let queue = [];
  let busy = false;
  let finished = null;
  let trail = [];
  let started = 0;
  let timer = null;
  let hideTimer = null;
  let generation = 0;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  /* ------------------------------------------------------------ drawing */
  function resize() {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(innerWidth * dpr);
    canvas.height = Math.round(innerHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", resize);
  resize();

  function frame() {
    const now = performance.now();
    trail = trail.filter((p) => now - p.t < 520);
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    if (trail.length > 1) {
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const live = document.body.classList.contains("live");
      for (let i = 1; i < trail.length; i++) {
        const a = trail[i - 1];
        const b = trail[i];
        const life = 1 - (now - b.t) / 520;
        ctx.strokeStyle = live ? `rgba(255, ${70 + 60 * life}, ${90 - 20 * life}, ${0.75 * life})` : `rgba(255, ${110 + 40 * life}, 69, ${0.7 * life})`;
        ctx.lineWidth = 1.5 + 9 * life * life;
        ctx.shadowColor = live ? "rgba(255,46,99,.6)" : "rgba(255,122,69,.6)";
        ctx.shadowBlur = 14 * life;
        ctx.beginPath();
        ctx.moveTo(a.x + 3, a.y + 3);
        ctx.lineTo(b.x + 3, b.y + 3);
        ctx.stroke();
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  /* ------------------------------------------------------------ buddy */
  function place(x, y) {
    pos = { x, y };
    buddy.style.transform = `translate(${x}px, ${y}px)`;
    buddy.classList.toggle("flip-x", x > innerWidth - 420);
    buddy.classList.toggle("flip-y", y > innerHeight - 140);
    trail.push({ x, y, t: performance.now() });
  }

  const ease = (k) => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2);

  function fly(to, ms) {
    const from = { ...pos };
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const dist = Math.hypot(dx, dy);
    if (dist < 1) return Promise.resolve();
    const dur = ms != null ? ms : Math.min(780, 260 + dist * 0.45);
    const bend = Math.min(90, dist * 0.14) * (dx >= 0 ? -1 : 1); // a gentle arc
    const nx = -dy / dist;
    const ny = dx / dist;
    const gen = generation;
    return new Promise((resolve) => {
      const t0 = performance.now();
      function step(now) {
        if (gen !== generation) return resolve();
        const k = Math.min(1, (now - t0) / dur);
        const e = ease(k);
        const arc = Math.sin(Math.PI * e) * bend;
        place(from.x + dx * e + nx * arc, from.y + dy * e + ny * arc);
        if (k < 1) requestAnimationFrame(step);
        else resolve();
      }
      requestAnimationFrame(step);
    });
  }

  function state(s) {
    if (buddy.dataset.state !== s) buddy.dataset.state = s;
  }

  function say(text, st) {
    if (st) state(st);
    if (pillText.textContent === text) return;
    pillText.textContent = text;
    pill.classList.remove("swap");
    void pill.offsetWidth;
    pill.classList.add("swap");
  }

  function ripple(x, y, double) {
    const box = $("#ripples");
    for (let i = 0; i < (double ? 3 : 2); i++) {
      const r = document.createElement("div");
      r.className = "ripple" + (i ? " second" : "");
      r.style.left = x + 3 + "px";
      r.style.top = y + 3 + "px";
      r.style.animationDelay = i * 0.12 + "s";
      box.appendChild(r);
      setTimeout(() => r.remove(), 1100);
    }
  }

  async function showTyping(text, fast) {
    typing.hidden = false;
    typing.textContent = "";
    const chars = [...text].slice(0, 64);
    const gen = generation;
    for (const ch of chars) {
      if (gen !== generation) return;
      typing.textContent += ch;
      await sleep(fast ? 6 : 26);
    }
    await sleep(fast ? 120 : 420);
    typing.hidden = true;
  }

  async function showKeys(label, fast) {
    typing.hidden = false;
    typing.textContent = label;
    await sleep(fast ? 150 : 520);
    typing.hidden = true;
  }

  function toCss(p) {
    return { x: (p[0] - geo.x) / geo.scale, y: (p[1] - geo.y) / geo.scale };
  }

  /* ------------------------------------------------------------ queue */
  function enqueue(job) {
    queue.push(job);
    pump();
  }

  async function pump() {
    if (busy) return;
    busy = true;
    const gen = generation;
    while (queue.length && gen === generation) {
      const job = queue.shift();
      try { await job(queue.length > 5); } catch (e) { /* keep going */ }
    }
    busy = false;
    if (finished && gen === generation) finish();
  }

  function quotedText(raw) {
    const m = String(raw).match(/"((?:[^"\\]|\\.)*)"/);
    return m ? m[1].replace(/\\"/g, '"').replace(/\\n/g, "⏎") : "";
  }

  function onAction(ev) {
    const d = FF.describe(ev.command);
    if (d.verb === "note" || d.verb === "task" || d.verb === "inspect") return;
    enqueue(async (fast) => {
      const dry = !geo.live;
      if (ev.verdict === "deny") {
        say(d.label, "error");
        await sleep(fast ? 200 : 900);
        return;
      }
      if (d.verb === "say") {
        say(d.label, "working");
        await sleep(fast ? 200 : 1300);
        return;
      }
      if (d.verb === "done") return; // the result shows the summary
      say(d.label, "working");
      const pts = (ev.points || []).map(toCss);
      for (const p of pts) await fly(p, fast ? 160 : null);
      if (d.verb === "click" || d.verb === "double" || d.verb === "drag") {
        const p = pts.length ? pts[pts.length - 1] : pos;
        ripple(p.x, p.y, d.verb === "double");
      }
      if (d.verb === "type") await showTyping(quotedText(ev.command), fast);
      else if (d.verb === "press" || d.verb === "hold") await showKeys(d.label.replace(/^\S+\s/, ""), fast);
      await sleep(fast ? 50 : dry ? 480 : 140);
    });
  }

  /* ------------------------------------------------------------ lifecycle */
  function reset() {
    generation += 1;
    queue = [];
    busy = false;
    finished = null;
    task = null;
    trail = [];
    typing.hidden = true;
    clearTimeout(hideTimer);
    document.body.classList.remove("done");
  }

  function tick() {
    $("#capsule-timer").textContent = (() => {
      const s = Math.floor((performance.now() - started) / 1000);
      return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
    })();
  }

  async function begin(g) {
    reset();
    begun = true;
    geo = g;
    try {
      const s = await invoke("get_settings");
      FF.setLang(s.lang);
    } catch (e) {}
    document.body.classList.toggle("live", !!g.live);
    $("#capsule-text").textContent = t(g.live ? "overlay.live" : "overlay.dry");
    started = performance.now();
    clearInterval(timer);
    timer = setInterval(tick, 250);
    tick();
    place(innerWidth * 0.5, innerHeight * 0.42);
    trail = [];
    say(t("step.looking"), "thinking");
    document.body.classList.add("on");
  }

  function finish() {
    const f = finished;
    if (!f) return;
    const gen = generation;
    clearInterval(timer);
    state(f.state);
    say(f.text ? FF.clip(f.text, 90) : t("status." + f.state), f.state);
    document.body.classList.add("done");
    hideTimer = setTimeout(() => {
      if (gen !== generation) return;
      document.body.classList.remove("on");
      setTimeout(() => {
        if (gen !== generation) return;
        begun = false;
        invoke("hide_overlay");
      }, 380);
    }, f.state === "done" ? 2200 : 3600);
  }

  let begun = false;
  let asking = false;
  listen("overlay-geometry", (e) => begin(e.payload));
  // The page may load after the task started and miss `overlay-geometry`: ask for it.
  function catchUp() {
    if (begun || asking) return;
    asking = true;
    invoke("overlay_geometry")
      .then((g) => { if (g && !begun) begin(g); })
      .catch(() => {})
      .finally(() => (asking = false));
  }
  catchUp();

  listen("brain-event", (e) => {
    const ev = e.payload;
    if (!begun) catchUp();
    if (task === null) task = ev.task;
    if (ev.task !== task) return;
    switch (ev.type) {
      case "turn":
        enqueue(async () => { say(t("step.looking") + " · " + t("step.turn") + " " + ev.turn, "thinking"); });
        break;
      case "action":
        onAction(ev);
        break;
      case "confirm_request":
        say(t("overlay.confirm"), "paused");
        break;
      case "interrupt":
        say(t("overlay.paused"), "paused");
        break;
      case "result": {
        const ok = ev.status === "done" || ev.status === "max_turns" || (ev.status === "unverified" && !geo.live);
        const stopped = ev.status === "stopped";
        finished = {
          state: ok ? "done" : stopped ? "paused" : "error",
          text: ok ? ev.summary : stopped ? t("status.stopped") : ev.error || ev.summary,
        };
        if (!busy) finish();
        break;
      }
      case "exit":
        if (!finished) {
          finished = { state: ev.code === 0 ? "done" : "error", text: "" };
          if (!busy) finish();
        }
        break;
    }
  });
})();
