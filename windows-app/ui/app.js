/* Freefall panel: compose a task, pick a mode, watch the steps, settings and history. */
(function () {
  "use strict";
  const { invoke } = window.__TAURI__.core;
  const { listen } = window.__TAURI__.event;
  const FF = window.FF;
  const t = FF.t;
  const $ = (s) => document.querySelector(s);

  // Presets shown in Settings; the first one is the default. `per` is a rough cost of a 5-turn task.
  // Haiku 5.5 leads: in a 75-run comparison it hit every target, answered fastest
  // and cost about half of Gemini Flash Lite per step. Direct from Anthropic first,
  // the same model through OpenRouter next for people with one OpenRouter key.
  const MODELS = [
    { spec: "anthropic:claude-haiku-5-5", name: "Claude Haiku 5.5", via: "Anthropic", per: "≈ $0.001" },
    { spec: "openrouter:anthropic/claude-haiku-5.5", name: "Claude Haiku 5.5", via: "OpenRouter", per: "≈ $0.001" },
    { spec: "openrouter:google/gemini-3.1-flash-lite", name: "Gemini 3.1 Flash Lite", via: "OpenRouter", per: "≈ $0.003" },
    { spec: "gemini:gemini-3.1-flash-lite", name: "Gemini 3.1 Flash Lite", via: "Google", per: "≈ $0.003" },
    { spec: "openai:gpt-6-luna", name: "GPT-6 Luna", via: "OpenAI", per: "≈ $0.001" },
    { spec: "openai-compatible:gpt-6-luna", name: "GPT-6 Luna", via: "@settings.via.proxy", per: "" },
    { spec: "anthropic:claude-sonnet-5-5", name: "Claude Sonnet 5.5", via: "Anthropic", per: "≈ $0.03" },
  ];
  const VENDOR_KEY = {
    openrouter: "OPENROUTER_API_KEY", openai: "OPENAI_API_KEY", gemini: "GEMINI_API_KEY",
    anthropic: "ANTHROPIC_API_KEY", "openai-compatible": "OPENAI_COMPATIBLE_API_KEY",
  };
  const HIDDEN_VERBS = new Set(["say", "note", "task", "inspect"]);

  let settings = null;
  let env = { freefall: null, error: null, env_keys: [] };
  let keys = [];
  let run = null; // the task on screen
  let logOpen = false;

  const shell = $("#shell");
  const taskInput = $("#task");
  const runBtn = $("#btn-run");

  /* ------------------------------------------------------------ helpers */
  function toast(msg, bad) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.toggle("bad", !!bad);
    el.classList.add("on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("on"), bad ? 4200 : 2200);
  }

  function setStatus(state) {
    const el = $("#status");
    el.dataset.state = state;
    $("#status-text").textContent = t("status." + state);
  }

  function setView(view) {
    shell.dataset.view = view;
    if (view === "history") renderHistory();
    if (view === "settings") renderSettings();
    if (view === "home") setTimeout(() => taskInput.focus(), 60);
  }

  function vendorOf(spec) {
    return String(spec || "").split(":")[0];
  }

  function modelShort(spec) {
    const m = MODELS.find((x) => x.spec === spec);
    if (m) return m.name;
    const rest = String(spec || "").split(":").slice(1).join(":");
    return rest.split("/").pop() || spec;
  }

  function hasKey(env_name) {
    return keys.some((k) => k.env === env_name && k.saved) || (env.env_keys || []).includes(env_name);
  }

  function fmtClock(sec) {
    sec = Math.max(0, Math.floor(sec));
    return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
  }

  function fmtSecs(s) {
    return s.toLocaleString(FF.lang === "ru" ? "ru" : "en", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " " + t("time.s");
  }

  function svgUse(id) {
    return `<svg><use href="#${id}"/></svg>`;
  }

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  /* ------------------------------------------------------------ boot */
  async function boot() {
    try {
      settings = await invoke("get_settings");
    } catch (e) {
      settings = { provider: MODELS[0].spec, decider: "local", max_turns: 8, live: false, hotkey: "Ctrl+Alt+F", lang: "auto" };
    }
    FF.setLang(settings.lang);
    FF.apply();
    applyMode(!!settings.live, false);
    $("#btn-pin").setAttribute("aria-pressed", String(!!settings.pinned));
    await refreshEnv();
    updateChips();
    updateRunButton();
    renderIdeas();
    taskInput.focus();
    let launch = null;
    try { launch = await invoke("launch_task"); } catch (e) {}
    if (launch && !env.error) {
      taskInput.value = launch;
      applyMode(false, false);
      updateRunButton();
      start(true);
    }
  }

  async function refreshEnv() {
    try { env = await invoke("env_info"); } catch (e) { env = { freefall: null, error: String(e), env_keys: [] }; }
    try { keys = await invoke("key_status"); } catch (e) { keys = []; }
    updateBanner();
    if (settings) updateChips();
  }

  function updateBanner() {
    const banner = $("#banner");
    const vendor = vendorOf(settings.provider);
    const need = VENDOR_KEY[vendor];
    if (env.error) {
      $("#banner-text").textContent = t("banner.nobrain");
      banner.hidden = false;
    } else if (need && !hasKey(need)) {
      const k = keys.find((x) => x.env === need);
      $("#banner-text").textContent = t("banner.nokey") + " " + (k ? k.vendor : vendor);
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function updateChips() {
    const chip = $("#hotkey-chip");
    chip.innerHTML = (settings.hotkey || "").split("+").filter(Boolean).map((k) => `<kbd>${esc(k.trim())}</kbd>`).join("");
    const hk = chip.closest(".hk");
    hk.classList.toggle("warn", env.hotkey_ok === false);
    hk.title = env.hotkey_ok === false ? t("hint.hotkey.busy") : "";
    $("#model-chip").innerHTML = `<span></span>${svgUse("i-chev")}`;
    $("#model-chip span").textContent = modelShort(settings.provider);
  }

  /* Ideas under the composer: the last few tasks, or examples on a fresh install. */
  async function renderIdeas() {
    let items = [];
    try { items = await invoke("get_history"); } catch (e) {}
    const seen = new Set();
    const recent = [];
    for (const it of items) {
      const key = String(it.text || "").trim();
      if (key && !seen.has(key.toLowerCase())) { seen.add(key.toLowerCase()); recent.push(key); }
      if (recent.length === 4) break;
    }
    const list = recent.length ? recent : [t("ex.1"), t("ex.2"), t("ex.3")];
    $("#ideas-title").textContent = t(recent.length ? "empty.recent" : "empty.examples");
    const ul = $("#ideas");
    ul.innerHTML = "";
    for (const text of list) {
      const li = document.createElement("li");
      li.innerHTML = `<button class="idea">${svgUse(recent.length ? "i-clock" : "i-go")}<span></span></button>`;
      li.querySelector("span").textContent = text;
      li.querySelector("button").addEventListener("click", () => {
        taskInput.value = text;
        taskInput.dispatchEvent(new Event("input"));
        taskInput.focus();
      });
      ul.appendChild(li);
    }
  }

  function updateRunButton() {
    const busy = !!(run && !run.finished);
    runBtn.disabled = busy || !taskInput.value.trim() || !!env.error;
    runBtn.classList.toggle("busy", busy);
  }

  /* ------------------------------------------------------------ mode */
  function applyMode(live, persist) {
    shell.classList.toggle("is-live", live);
    document.querySelectorAll(".modes button").forEach((b) => b.setAttribute("aria-selected", String((b.dataset.mode === "live") === live)));
    $("#mode-hint").textContent = t(live ? "hint.live" : "hint.dry");
    if (persist && settings.live !== live) {
      settings.live = live;
      saveSettings(true);
    }
  }

  /* ------------------------------------------------------------ run */
  async function start(forceDry) {
    const text = taskInput.value.trim();
    if (!text || (run && !run.finished)) return;
    const live = forceDry === true ? false : !!settings.live;
    if (live && !settings.live_ack) {
      $("#live-modal").hidden = false;
      $("#live-ok").focus();
      return;
    }
    beginRun(text, live);
    try {
      run.id = await invoke("start_task", { text, live });
    } catch (e) {
      finishRun("error", String(e));
    }
  }

  function beginRun(text, live) {
    run = {
      id: null, text, live, started: performance.now(), finished: false, lastT: 0,
      tokensIn: 0, tokensOut: 0, turns: 0, rows: new Map(), log: [], gotResult: false, costUsd: null,
    };
    $("#empty").hidden = true;
    $("#now").hidden = false;
    $("#now-title").textContent = text;
    $("#steps").innerHTML = "";
    $("#say").hidden = true;
    $("#result").hidden = true;
    $("#log").textContent = "";
    $("#btn-stop").disabled = false;
    $("#btn-stop").hidden = false;
    renderRunChips();
    setStatus("starting");
    clearInterval(beginRun._timer);
    beginRun._timer = setInterval(() => {
      if (run && !run.finished) $("#now-timer").textContent = fmtClock((performance.now() - run.started) / 1000);
    }, 250);
    $("#now-timer").textContent = "0:00";
    updateRunButton();
  }

  function addRow(key, label, cls) {
    const li = document.createElement("li");
    li.className = "step " + (cls || "");
    li.dataset.key = key;
    li.innerHTML = `<span class="dot">${svgUse("i-check")}</span><span class="label"></span><span class="time"></span>`;
    li.querySelector(".label").textContent = label;
    $("#steps").appendChild(li);
    li.scrollIntoView({ block: "nearest", behavior: "smooth" });
    return li;
  }

  function markCurrent() {
    const rows = [...$("#steps").children];
    rows.forEach((r) => r.classList.remove("current"));
    const next = rows.find((r) => !r.classList.contains("done") && !r.classList.contains("deny") && !r.classList.contains("skip"));
    if (next) next.classList.add("current");
  }

  function renderRunChips() {
    if (!run) return;
    const parts = [];
    if (run.turns) parts.push(`<span><b>${run.turns}</b> ${esc(FF.plural(run.turns, "turns"))}</span>`);
    const tokens = run.tokensIn + run.tokensOut;
    if (tokens) parts.push(`<span><b>${FF.num(tokens)}</b> ${esc(FF.plural(tokens, "tokens"))}</span>`);
    const money = FF.money(run.costUsd);
    if (money) parts.push(`<span><b>${esc(money)}</b></span>`);
    $("#chips").innerHTML = parts.join("");
  }

  function onEvent(ev) {
    if (!run || (run.id !== null && ev.task !== run.id)) return;
    if (run.id === null) run.id = ev.task;
    switch (ev.type) {
      case "log":
        run.log.push(ev.msg);
        if (run.log.length > 400) run.log.shift();
        if (logOpen) { const el = $("#log"); el.textContent = run.log.join("\n"); el.scrollTop = el.scrollHeight; }
        break;
      case "ready":
        setStatus("thinking");
        break;
      case "turn": {
        run.turns = ev.turn;
        run.lastT = ev.t;
        $("#steps").querySelectorAll(".looking").forEach((r) => r.remove());
        const row = addRow("look." + ev.turn, `${t("step.looking")} · ${t("step.turn")} ${ev.turn}`, "looking current");
        row.querySelector(".time").textContent = "";
        setStatus("thinking");
        renderRunChips();
        break;
      }
      case "cmd": {
        const d = FF.describe(ev.raw);
        if (HIDDEN_VERBS.has(d.verb)) break;
        $("#steps").querySelectorAll(".looking").forEach((r) => r.remove());
        // the summary of `done` goes to the result card, the step only marks the end
        const label = d.verb === "done" ? t("status.done") : d.label;
        run.rows.set(ev.turn + "." + ev.index, addRow(ev.turn + "." + ev.index, label, d.verb === "done" ? "final" : ""));
        setStatus("working");
        markCurrent();
        break;
      }
      case "action": {
        const row = run.rows.get(ev.turn + "." + ev.index);
        const dt = Math.max(0, ev.t - (run.lastT || ev.t));
        run.lastT = ev.t;
        if (row) {
          row.classList.add(ev.verdict === "deny" ? "deny" : ev.verdict === "skipped" ? "skip" : "done");
          if (ev.verdict === "deny") row.querySelector(".dot").innerHTML = svgUse("i-x");
          row.querySelector(".time").textContent = dt >= 0.1 ? fmtSecs(dt) : "";
          row.title = ev.command + (ev.status ? "  ·  " + ev.status : "");
        }
        markCurrent();
        break;
      }
      case "say":
        $("#say").textContent = ev.text;
        $("#say").hidden = false;
        break;
      case "turn_done":
        run.tokensIn += ev.input_tokens || 0;
        run.tokensOut += ev.output_tokens || 0;
        renderRunChips();
        break;
      case "interrupt":
        setStatus("paused");
        break;
      case "confirm_request":
        showConfirm(ev);
        break;
      case "confirm_timeout":
        hideConfirm();
        break;
      case "provider_error":
        run.lastError = ev.error;
        break;
      case "result":
        run.gotResult = true;
        run.tokensIn = ev.tokens_in || run.tokensIn;
        run.tokensOut = ev.tokens_out || run.tokensOut;
        run.costUsd = ev.cost_usd;
        run.summary = ev.summary;
        run.resultStatus = ev.status;
        run.turns = ev.turns || run.turns;
        run.commands = ev.commands;
        run.error = ev.error || run.lastError;
        renderRunChips();
        break;
      case "exit": {
        if (run.gotResult) {
          const st = run.resultStatus;
          const ok = st === "done" || st === "max_turns" || (st === "unverified" && !run.live);
          const state = ok ? "done" : st === "stopped" ? "stopped" : "error";
          finishRun(state, state === "stopped" ? t("status.stopped") : state === "done" ? run.summary || "" : run.error || run.summary || "");
        } else {
          const tail = (ev.stderr || []).slice(-6).join("\n");
          finishRun("error", t("err.exit") + (ev.code != null ? ` (${ev.code})` : "") + (tail ? "\n" + tail : ""));
        }
        break;
      }
    }
  }

  function finishRun(state, text) {
    if (!run) return;
    run.finished = true;
    run.endedAt = Date.now();
    hideConfirm();
    clearInterval(beginRun._timer);
    $("#steps").querySelectorAll(".looking").forEach((r) => r.remove());
    $("#steps").querySelectorAll(".current").forEach((r) => r.classList.remove("current"));
    $("#btn-stop").hidden = true;
    setStatus(state === "done" ? "done" : state === "stopped" ? "stopped" : "error");
    const res = $("#result");
    if (state === "done" && !run.live) {
      res.className = "result neutral";
      res.innerHTML = `<div><b></b><span></span></div>`;
      res.querySelector("b").textContent = t("result.dry");
      res.querySelector("span").textContent = text || "";
      res.hidden = false;
    } else if (text) {
      res.className = "result " + (state === "done" ? "ok" : state === "stopped" ? "neutral" : "bad");
      res.innerHTML = "<div></div>";
      res.firstChild.textContent = text;
      res.hidden = false;
    }
    requestAnimationFrame(() => { const st = $("#steps"); st.scrollTop = st.scrollHeight; });
    renderRunChips();
    updateRunButton();
    invoke("add_history", {
      entry: {
        text: run.text, live: run.live, status: state, summary: text || "", turns: run.turns, commands: run.commands || 0,
        tokens_in: run.tokensIn, tokens_out: run.tokensOut, cost_usd: run.costUsd, provider: settings.provider,
        at: Date.now(), seconds: Math.round((performance.now() - run.started) / 100) / 10,
      },
    }).catch(() => {});
    if (state === "done") taskInput.select();
    setTimeout(renderIdeas, 300);
  }

  /* ------------------------------------------------------------ confirmation */
  let confirmTimer = null;
  function showConfirm(ev) {
    setStatus("confirm");
    const d = FF.describe(ev.command);
    $("#confirm-cmd").textContent = d.label;
    $("#confirm-cmd").title = ev.command;
    $("#confirm-reason").textContent = ev.reason || "";
    const modal = $("#confirm-modal");
    modal.dataset.id = ev.id;
    modal.hidden = false;
    let left = 60;
    $("#confirm-left").textContent = left;
    clearInterval(confirmTimer);
    confirmTimer = setInterval(() => {
      left -= 1;
      $("#confirm-left").textContent = Math.max(0, left);
      if (left <= 0) hideConfirm();
    }, 1000);
    $("#confirm-deny").focus();
  }

  function hideConfirm() {
    clearInterval(confirmTimer);
    $("#confirm-modal").hidden = true;
  }

  async function answer(ok) {
    const id = Number($("#confirm-modal").dataset.id);
    hideConfirm();
    setStatus("working");
    try { await invoke("answer_confirm", { id, ok }); } catch (e) { toast(String(e), true); }
  }

  /* ------------------------------------------------------------ history */
  async function renderHistory() {
    let items = [];
    try { items = await invoke("get_history"); } catch (e) {}
    const ul = $("#history");
    ul.innerHTML = "";
    $("#history-empty").hidden = items.length > 0;
    const rtf = new Intl.RelativeTimeFormat(FF.lang === "ru" ? "ru" : "en", { numeric: "auto" });
    for (const it of items) {
      const li = document.createElement("li");
      const mins = Math.round((Date.now() - (it.at || 0)) / 60000);
      const when = mins < 60 ? rtf.format(-mins, "minute") : mins < 1440 ? rtf.format(-Math.round(mins / 60), "hour") : rtf.format(-Math.round(mins / 1440), "day");
      const money = FF.money(it.cost_usd);
      const ico = it.status === "done" ? "i-check" : it.status === "error" ? "i-x" : "i-stop";
      const mode = it.live ? `<span class="live">${svgUse("i-bolt")}${esc(t("mode.live"))}</span><br>` : "";
      li.innerHTML =
        `<svg class="hico ${esc(it.status)}"><use href="#${ico}"/></svg>` +
        `<div class="htext"><b></b><span></span></div>` +
        `<div class="hmeta">${mode}${esc(when)}${money ? "<br>" + esc(money) : ""}</div>`;
      li.querySelector("b").textContent = it.text;
      li.querySelector(".htext span").textContent = FF.clip(it.summary || "", 90);
      li.addEventListener("click", () => {
        taskInput.value = it.text;
        setView("home");
        updateRunButton();
      });
      ul.appendChild(li);
    }
  }

  /* ------------------------------------------------------------ settings */
  function renderSettings() {
    const box = $("#models");
    box.innerHTML = "";
    const isPreset = MODELS.some((m) => m.spec === settings.provider);
    for (const m of MODELS) {
      const b = document.createElement("button");
      b.className = "model-opt";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(m.spec === settings.provider));
      b.innerHTML = `<span class="radio"></span><div><b></b><span></span></div><span class="price"></span>`;
      b.querySelector("b").textContent = m.name;
      b.querySelector("div span").textContent = m.via.startsWith("@") ? t(m.via.slice(1)) : m.via;
      b.querySelector(".price").textContent = m.per;
      b.title = m.spec;
      b.addEventListener("click", () => {
        settings.provider = m.spec;
        $("#provider-custom").hidden = true;
        saveSettings();
        renderSettings();
      });
      box.appendChild(b);
    }
    const custom = document.createElement("button");
    custom.className = "model-opt";
    custom.setAttribute("aria-checked", String(!isPreset));
    custom.innerHTML = `<span class="radio"></span><div><b></b><span>vendor:model</span></div><span class="price"></span>`;
    custom.querySelector("b").textContent = t("settings.custom").split(":")[0];
    custom.addEventListener("click", () => {
      $("#provider-custom").hidden = false;
      $("#provider-custom").value = isPreset ? "" : settings.provider;
      $("#provider-custom").focus();
      box.querySelectorAll(".model-opt").forEach((x) => x.setAttribute("aria-checked", String(x === custom)));
    });
    box.appendChild(custom);
    $("#provider-custom").hidden = isPreset;
    if (!isPreset) $("#provider-custom").value = settings.provider;
    $("#compat-row").hidden = vendorOf(settings.provider) !== "openai-compatible";
    $("#compat-url").value = settings.compat_base_url || "";
    $("#decider").value = settings.decider === "local" ? "local" : "openai:gpt-6-luna";
    $("#max-turns").value = settings.max_turns;
    $("#autostart").checked = !!settings.autostart;
    $("#hotkey").value = settings.hotkey;
    $("#lang").value = settings.lang || "auto";
    $("#ff-path").value = settings.freefall_path || "";
    $("#ff-path").placeholder = env.freefall ? t("settings.path.auto") + ": " + env.freefall : "C:\\...\\freefall.exe";
    renderKeys();
  }

  function renderKeys() {
    const box = $("#keys");
    box.innerHTML = "";
    const need = VENDOR_KEY[vendorOf(settings.provider)];
    const ordered = [...keys].sort((a, b) => (b.env === need) - (a.env === need));
    // the key the chosen model needs stays open; the rest fold away
    let more = null;
    const openMore = ordered.some((k) => k.env !== need && k.saved);
    for (const k of ordered) {
      if (need && k.env !== need && !more) {
        more = document.createElement("details");
        more.className = "more-keys";
        more.open = openMore || keysMoreOpen;
        more.addEventListener("toggle", () => (keysMoreOpen = more.open));
        const sum = document.createElement("summary");
        sum.textContent = t("settings.keys.more");
        more.appendChild(sum);
        box.appendChild(more);
      }
      const div = document.createElement("div");
      div.className = "key";
      const fromEnv = !k.saved && (env.env_keys || []).includes(k.env);
      div.innerHTML =
        `<div><div class="kname"></div><div class="kstate ${k.saved || fromEnv ? "has" : ""}"></div></div>` +
        `<div></div>` +
        `<div class="krow"><input class="field" type="password" autocomplete="off" spellcheck="false">` +
        `<button class="btn small save"></button>${k.saved ? '<button class="btn small ghost danger del"></button>' : ""}</div>`;
      div.querySelector(".kname").textContent = k.vendor;
      div.querySelector(".kstate").textContent = k.saved ? `${t("settings.key.saved")} ${k.hint || ""}` : fromEnv ? k.env + " ✓" : t("settings.key.none");
      const input = div.querySelector("input");
      input.placeholder = t("settings.key.placeholder");
      const saveBtn = div.querySelector(".save");
      saveBtn.textContent = t("btn.save");
      const doSave = async () => {
        const value = input.value.trim();
        if (!value) return;
        try {
          await invoke("save_key", { env: k.env, value });
          input.value = "";
          keys = await invoke("key_status");
          renderKeys();
          updateBanner();
          flashSaved();
        } catch (e) { toast(String(e), true); }
      };
      saveBtn.addEventListener("click", doSave);
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") doSave(); });
      const del = div.querySelector(".del");
      if (del) {
        del.textContent = t("btn.delete");
        del.addEventListener("click", async () => {
          try {
            await invoke("delete_key", { env: k.env });
            keys = await invoke("key_status");
            renderKeys();
            updateBanner();
          } catch (e) { toast(String(e), true); }
        });
      }
      (more || box).appendChild(div);
    }
  }
  let keysMoreOpen = false;

  function flashSaved() {
    const el = $("#saved");
    el.classList.add("on");
    clearTimeout(flashSaved._t);
    flashSaved._t = setTimeout(() => el.classList.remove("on"), 1400);
  }

  let saveTimer = null;
  function saveSettings(quiet) {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        settings = await invoke("save_settings", { settings });
        try { env = await invoke("env_info"); } catch (_) {}
        updateChips();
        updateBanner();
        if (!quiet) flashSaved();
      } catch (e) {
        toast(String(e), true);
        try { settings = await invoke("get_settings"); } catch (_) {}
        $("#autostart").checked = !!settings.autostart;
      }
    }, quiet ? 0 : 250);
  }

  /* ------------------------------------------------------------ wiring */
  taskInput.addEventListener("input", () => {
    updateRunButton();
    taskInput.style.height = "auto";
    taskInput.style.height = Math.min(120, taskInput.scrollHeight) + "px";
  });
  taskInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      start();
    }
  });
  runBtn.addEventListener("click", () => start());
  $("#btn-stop").addEventListener("click", async () => {
    $("#btn-stop").disabled = true;
    try { await invoke("stop_task"); } catch (e) { toast(String(e), true); }
  });
  $("#btn-log").addEventListener("click", () => {
    logOpen = !logOpen;
    const el = $("#log");
    el.hidden = !logOpen;
    if (logOpen && run) { el.textContent = run.log.join("\n"); el.scrollTop = el.scrollHeight; }
  });
  document.querySelectorAll(".modes button").forEach((b) => b.addEventListener("click", () => applyMode(b.dataset.mode === "live", true)));
  $("#btn-history").addEventListener("click", () => setView(shell.dataset.view === "history" ? "home" : "history"));
  $("#btn-settings").addEventListener("click", () => setView(shell.dataset.view === "settings" ? "home" : "settings"));
  $("#model-chip").addEventListener("click", () => setView("settings"));
  $("#banner-btn").addEventListener("click", () => setView("settings"));
  document.querySelectorAll("[data-back]").forEach((b) => b.addEventListener("click", () => setView("home")));
  $("#btn-pin").addEventListener("click", () => {
    settings.pinned = !settings.pinned;
    $("#btn-pin").setAttribute("aria-pressed", String(settings.pinned));
    saveSettings(true);
  });
  $("#btn-clear-history").addEventListener("click", async () => {
    try { await invoke("clear_history"); } catch (e) {}
    renderHistory();
  });

  $("#confirm-allow").addEventListener("click", () => answer(true));
  $("#confirm-deny").addEventListener("click", () => answer(false));
  $("#live-cancel").addEventListener("click", () => ($("#live-modal").hidden = true));
  $("#live-ok").addEventListener("click", () => {
    $("#live-modal").hidden = true;
    settings.live_ack = true;
    saveSettings(true);
    setTimeout(start, 30);
  });

  $("#provider-custom").addEventListener("change", (e) => {
    const v = e.target.value.trim();
    if (v.includes(":")) {
      settings.provider = v;
      saveSettings();
      $("#compat-row").hidden = vendorOf(v) !== "openai-compatible";
    } else if (v) toast("vendor:model", true);
  });
  $("#compat-url").addEventListener("change", (e) => { settings.compat_base_url = e.target.value; saveSettings(); });
  $("#decider").addEventListener("change", (e) => { settings.decider = e.target.value; saveSettings(); });
  $("#max-turns").addEventListener("change", (e) => { settings.max_turns = Number(e.target.value) || 8; saveSettings(); });
  $("#hotkey").addEventListener("change", (e) => { settings.hotkey = e.target.value.trim(); saveSettings(); });
  $("#autostart").addEventListener("change", (e) => { settings.autostart = e.target.checked; saveSettings(); });
  $("#lang").addEventListener("change", (e) => {
    settings.lang = e.target.value;
    FF.setLang(settings.lang);
    FF.apply();
    applyMode(!!settings.live, false);
    setStatus($("#status").dataset.state);
    renderSettings();
    renderIdeas();
    updateChips();
    renderRunChips();
    saveSettings();
  });
  $("#ff-path").addEventListener("change", async (e) => {
    settings.freefall_path = e.target.value;
    saveSettings();
    setTimeout(refreshEnv, 400);
  });
  $("#btn-doctor").addEventListener("click", async () => {
    const pre = $("#doctor");
    pre.hidden = false;
    pre.textContent = "…";
    try { pre.textContent = await invoke("run_doctor"); } catch (e) { pre.textContent = String(e); }
  });
  $("#btn-quit").addEventListener("click", () => invoke("quit_app"));

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("#live-modal").hidden) { $("#live-modal").hidden = true; return; }
      if (!$("#confirm-modal").hidden) return; // answer it explicitly
      if (shell.dataset.view !== "home") { setView("home"); return; }
      invoke("hide_panel");
    }
    if (e.key === "," && e.ctrlKey) { e.preventDefault(); setView("settings"); }
  });

  listen("brain-event", (e) => onEvent(e.payload));
  listen("navigate", (e) => setView(e.payload));
  listen("panel-shown", () => {
    refreshEnv();
    // A finished task stays on screen for a while, then the panel starts fresh.
    if (run && run.finished && Date.now() - run.endedAt > 120000) {
      run = null;
      $("#now").hidden = true;
      $("#empty").hidden = false;
      setStatus("idle");
      taskInput.value = "";
      updateRunButton();
      renderIdeas();
    }
    if (shell.dataset.view === "home" && $("#confirm-modal").hidden) setTimeout(() => taskInput.focus(), 50);
  });

  boot();
})();
