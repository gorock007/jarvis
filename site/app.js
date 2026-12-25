(() => {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  document.documentElement.classList.add("js");

  /* Copy buttons */
  const copyLive = $("#copy-live");
  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.cssText = "position:fixed;opacity:0";
      document.body.append(area);
      area.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch { /* reported below */ }
      area.remove();
      return ok;
    }
  }
  $$("[data-copy]").forEach((button) => {
    let timer;
    button.addEventListener("click", async () => {
      const code = $("code", button.parentElement);
      const ok = await copyText(code.textContent);
      button.focus({ preventScroll: true });
      if (!ok) getSelection().selectAllChildren(code);
      button.textContent = ok ? "Copied" : "Selected";
      copyLive.textContent = "";
      requestAnimationFrame(() => {
        copyLive.textContent = ok ? "Copied to clipboard." : "Copying is blocked here. The command is selected, so copy it with your keyboard.";
      });
      clearTimeout(timer);
      timer = setTimeout(() => { button.textContent = "Copy"; }, 1800);
    });
  });

  /* Install tabs */
  const tabs = $$('[role="tab"]');
  function selectTab(tab, focus) {
    tabs.forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (focus) tab.focus();
  }
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      selectTab(tabs[(to + tabs.length) % tabs.length], true);
    });
  });
  selectTab(tabs[0]);

  /* The panel: four briefs run from Jarvis, through worker tracks, onto main */
  const NS = "http://www.w3.org/2000/svg";
  const panel = $("#panel");
  const host = $("#diagram");
  const usage = $("#usage");
  const ask = $("#ask");
  const reply = $("#reply");
  const live = $("#panel-live");
  const pauseButton = $("#pause");
  const again = $("#again");
  const calm = matchMedia("(prefers-reduced-motion: reduce)");

  const TRACKS = [
    { agent: "Claude Code", model: "claude-opus-5-5, high" },
    { agent: "Codex", model: "gpt-6.2-sol, high" },
    { agent: "Codex", model: "gpt-6.3-astra, high" },
    { agent: "OpenCode", model: "a free model" },
    { agent: "agy", model: "gemini-4-neon-high" },
  ];
  const CLAUDE = 0;
  const SOL = 1;
  // Seconds. `asks` marks the brief that stops for an answer after `work`.
  const BRIEFS = [
    { name: "dark-mode-toggle", track: CLAUDE, redTrack: SOL, start: 0.5, work: 1.0, asks: true, finish: 1.6 },
    { name: "login-flake-cause", track: 2, start: 0.9, work: 4.6 },
    { name: "rename-env-vars", track: 3, start: 1.3, work: 1.7 },
    { name: "launch-post", track: 4, start: 1.7, work: 2.9 },
  ];
  const RIDE = 1.1;
  const REVIEW = 1.5;
  const ease = (x) => (x < 0.5 ? 2 * x * x : 1 - (2 - 2 * x) ** 2 / 2);
  const clamp01 = (x) => Math.min(1, Math.max(0, x));
  const bandOf = (n) => (n >= 75 ? "red" : n >= 50 ? "amber" : "green");

  let clock = 0;
  let answeredAt = null;
  let paused = false;
  let started = false;
  let band = "green";
  let runBand = "green";
  let geo = null;
  let frame = 0;
  let last = 0;
  let askShown = false;
  let doneShown = false;

  const trackOf = (b) => (runBand === "red" && b.redTrack !== undefined ? b.redTrack : b.track);

  // Where a brief is right now: { stage, k } with k the progress through a moving stage.
  function where(b) {
    const parked = b.start + RIDE;
    if (clock < b.start) return { stage: "queued" };
    if (clock < parked) return { stage: "riding", k: (clock - b.start) / RIDE };
    let done = parked + b.work;
    if (clock < done) return { stage: "building" };
    if (b.asks) {
      if (answeredAt === null) return { stage: "asking" };
      done = answeredAt + b.finish;
      if (clock < done) return { stage: "building" };
    }
    if (clock < done + REVIEW) return { stage: "review", k: (clock - done) / REVIEW, at: done };
    return { stage: "committed", at: done };
  }
  const LABEL = { queued: "", riding: "starting", building: "building", asking: "asks you", review: "in review", committed: "committed" };
  const finished = () => BRIEFS.every((b) => ["committed", "asking"].includes(where(b).stage));

  function el(name, attrs, parent, text) {
    const node = document.createElementNS(NS, name);
    for (const key in attrs) node.setAttribute(key, attrs[key]);
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }

  // Geometry is worked out along the flow (u) and across it (v), then mapped to
  // x/y, so the same yard runs left to right on wide screens and down on phones.
  function build() {
    const width = Math.round(host.clientWidth);
    if (!width) return;
    const across = width >= 780;
    panel.dataset.flow = across ? "across" : "down";
    const gap = across ? 74 : Math.min(68, (width - 44) / 4);
    const reach = gap * 2;
    const mid = across ? reach + 52 : width / 2;
    const height = across ? reach * 2 + 88 : 44 + reach * 2 + 190 + 150;
    const flow = across ? width : height;
    const hub = across ? 34 : 24;
    const split = hub + (across ? 30 : 24);
    const join = across ? flow - Math.max(196, width * 0.17) : split + reach * 2 + 190;
    const from = split + reach;
    const to = join - reach;
    const boxWidth = Math.min(330, to - from - 56);
    const berth = across ? from + (to - from - boxWidth) / 2 + 18 + 22 : to - 34;
    const P = (u, v) => (across ? [u, v] : [v, u]);

    host.textContent = "";
    const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, width, height }, host);
    const routes = TRACKS.map((_, i) => {
      const v = mid + (i - 2) * gap;
      const d = Math.abs(v - mid);
      const pts = [[hub, mid], [split, mid], [split + d, v], [join - d, v], [join, mid], [flow + 4, mid]];
      const at = [0];
      for (let n = 1; n < pts.length; n++) at.push(at[n - 1] + Math.hypot(pts[n][0] - pts[n - 1][0], pts[n][1] - pts[n - 1][1]));
      return {
        v, pts, at,
        length: at[at.length - 1],
        berth: at[2] + (berth - split - d),
        path: "M" + pts.map((p) => P(...p).join(" ")).join("L"),
      };
    });

    const line = { fill: "none", "stroke-linejoin": "round" };
    // Beside the conversation the line starts there; stacked, it runs in from the page edge.
    const edge = host.getBoundingClientRect().left;
    const entry = "M" + P(across ? -(edge < 100 ? edge : 36) : -24, mid).join(" ") + "L" + P(hub, mid).join(" ");
    const all = [entry, ...routes.map((r) => r.path)];
    all.forEach((d) => el("path", { d, ...line, stroke: "#0d1f18", "stroke-width": 15 }, svg));
    all.forEach((d) => el("path", { d, ...line, stroke: "#456456", "stroke-width": 6 }, svg));
    el("path", { d: entry, ...line, stroke: "#fff", "stroke-width": 6 }, svg);
    routes.forEach((r) => {
      r.lit = el("path", { d: r.path, ...line, stroke: "#fff", "stroke-width": 6, "stroke-dasharray": `0 ${r.length + 10}` }, svg);
    });

    const [hx, hy] = P(hub, mid);
    el("circle", { cx: hx, cy: hy, r: 17, fill: "#fff", stroke: "#0d1f18", "stroke-width": 7 }, svg);
    const [jx, jy] = P(join, mid);
    const mark = across ? { x: jx - 4, y: jy - 20, width: 8, height: 40 } : { x: jx - 20, y: jy - 4, width: 40, height: 8 };
    el("rect", { ...mark, fill: "#0d1f18" }, svg);
    const big = { "font-size": 17, "font-weight": 800 };
    if (across) {
      el("text", { x: hx - 17, y: hy + 48, ...big }, svg, "Jarvis");
      el("text", { x: jx + 14, y: jy - 28, ...big }, svg, "Jarvis reviews");
      el("text", { x: jx + 14, y: jy + 42, ...big, class: "mono" }, svg, "main");
    } else {
      el("text", { x: hx + 30, y: hy + 1, ...big }, svg, "Jarvis");
      el("text", { x: jx + 30, y: jy + 22, ...big }, svg, "Jarvis reviews");
      el("text", { x: jx + 30, y: height - 8, ...big, class: "mono" }, svg, "main");
    }

    // The usage lamp guards the Claude track, the only one the band can close.
    const claudeV = routes[CLAUDE].v;
    const [sx, sy] = across ? [berth - 42, claudeV - 28] : [claudeV + 22, from + 12];
    const lamp = el("circle", { cx: sx, cy: sy, r: 9, stroke: "#0d1f18", "stroke-width": 5 }, svg);

    const boxes = TRACKS.map((t, i) => {
      const { v } = routes[i];
      if (across) {
        const x = berth - 22;
        const label = el("text", { x: x + 1, y: v - 27, "font-size": 17 }, svg);
        el("tspan", { "font-weight": 800 }, label, t.agent);
        el("tspan", { dx: 9, class: "mono", "font-size": 14 }, label, t.model);
        const rect = el("rect", { x, y: v - 19, width: boxWidth, height: 38, rx: 4, fill: "#0d1f18" }, svg);
        const name = el("text", { x: x + 46, y: v + 5, class: "mono", "font-size": 14.5, style: "fill:#fff" }, svg);
        const state = el("text", { x: x + boxWidth - 14, y: v + 5, "font-size": 15, "font-weight": 700, "text-anchor": "end", style: "fill:#fff" }, svg);
        return { rect, name, state };
      }
      const rect = el("rect", { x: v - 21, y: berth - 21, width: 42, height: 42, rx: 4, fill: "#0d1f18" }, svg);
      el("text", { transform: `translate(${v - 14} ${berth - 30}) rotate(-90)`, "font-size": 15, "font-weight": 800 }, svg, i === 1 ? "Codex sol" : i === 2 ? "Codex astra" : t.agent);
      return { rect };
    });

    const tokens = BRIEFS.map((_, i) => {
      const g = el("g", {}, svg);
      const dot = el("circle", { r: 14, fill: "#fff", stroke: "#0d1f18", "stroke-width": 4 }, g);
      const num = el("text", { y: 5.5, "text-anchor": "middle", "font-size": 15, "font-weight": 800 }, g, i + 1);
      return { g, dot, num };
    });

    // Commits stop on main in the order they land, first one furthest along.
    const room = flow - join;
    const step = Math.min(36, (room - 34) / 4);
    const slot = (n) => flow - (across ? 26 : 34) - n * step;
    geo = { across, routes, tokens, boxes, lamp, slot, P };
    render();
  }

  function pointAt(route, length) {
    let n = 1;
    while (n < route.at.length - 1 && route.at[n] < length) n++;
    const k = (length - route.at[n - 1]) / (route.at[n] - route.at[n - 1]);
    const [a, b] = [route.pts[n - 1], route.pts[n]];
    return geo.P(a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k);
  }

  const boardRows = $$("#board li");
  function render() {
    if (!geo) return;
    const states = BRIEFS.map(where);
    const landed = states
      .map((s, i) => ({ i, at: s.at }))
      .filter((s) => s.at !== undefined)
      .sort((a, b) => a.at - b.at)
      .map((s) => s.i);
    const used = new Set();

    BRIEFS.forEach((b, i) => {
      const s = states[i];
      const t = trackOf(b);
      const route = geo.routes[t];
      const box = geo.boxes[t];
      const end = route.at[4] + (geo.slot(landed.indexOf(i)) - route.pts[4][0]);
      let pos = 0;
      if (s.stage === "riding") pos = route.berth * ease(s.k);
      else if (s.stage === "review") pos = route.berth + (end - route.berth) * ease(clamp01(s.k));
      else if (s.stage === "committed") pos = end;
      else if (s.stage !== "queued") pos = route.berth;

      const token = geo.tokens[i];
      const [x, y] = pointAt(route, pos);
      token.g.setAttribute("transform", `translate(${x} ${y})`);
      token.g.style.display = s.stage === "queued" ? "none" : "";
      const asking = s.stage === "asking";
      token.dot.setAttribute("fill", asking ? "#ff5a4a" : "#fff");
      route.lit.setAttribute("stroke-dasharray", `${s.stage === "committed" ? route.length + 5 : pos} ${route.length + 10}`);
      used.add(t);

      const shown = !["queued", "riding"].includes(s.stage);
      box.rect.setAttribute("stroke", asking ? "#ff5a4a" : "none");
      box.rect.setAttribute("stroke-width", 4);
      if (box.name) {
        box.name.textContent = shown ? b.name : "";
        box.state.textContent = shown ? LABEL[s.stage] : "";
        box.state.style.fill = asking ? "#ff8478" : "#fff";
        box.name.style.opacity = 1;
      }

      const row = boardRows[i];
      $("span", row).textContent = `${TRACKS[t].agent}, ${TRACKS[t].model}`;
      $("em", row).textContent = LABEL[s.stage] || "queued";
    });

    TRACKS.forEach((_, t) => {
      if (used.has(t)) return;
      const box = geo.boxes[t];
      geo.routes[t].lit.setAttribute("stroke-dasharray", `0 ${geo.routes[t].length + 10}`);
      box.rect.setAttribute("stroke", "none");
      if (box.name) {
        box.name.textContent = t === CLAUDE ? "kept for Jarvis" : "no brief";
        box.name.style.opacity = 0.75;
        box.state.textContent = "";
      }
    });
    geo.lamp.setAttribute("fill", { green: "#3be08a", amber: "#ffb81c", red: "#ff5a4a" }[band]);

    const asking = states[0].stage === "asking";
    if (asking !== askShown) {
      askShown = asking;
      ask.classList.toggle("pending", !asking);
      if (asking && started) live.textContent = "Worker 1 asks: should dark mode follow the system setting? The other three keep going.";
    }
    const done = states.every((s) => s.stage === "committed");
    if (done !== doneShown) {
      doneShown = done;
      if (done) {
        reply.textContent = "All four are reviewed and on main.";
        live.textContent = reply.textContent;
      }
    }
  }

  function tick(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    clock += dt;
    render();
    if (finished()) {
      frame = 0;
      if (document.activeElement === pauseButton) again.focus({ preventScroll: true });
      pauseButton.disabled = true;
      return;
    }
    frame = requestAnimationFrame(tick);
  }
  function play() {
    if (calm.matches) {
      clock += 60;
      render();
      return;
    }
    pauseButton.disabled = false;
    if (paused || frame) return;
    last = performance.now();
    frame = requestAnimationFrame(tick);
  }
  function setPaused(on) {
    paused = on;
    pauseButton.textContent = on ? "Resume" : "Pause";
    if (on) {
      cancelAnimationFrame(frame);
      frame = 0;
    } else play();
  }
  function restart() {
    started = true;
    clock = 0;
    answeredAt = null;
    runBand = band;
    reply.textContent = band === "red"
      ? "Claude usage is in red, so dark mode goes to Codex."
      : "Four tasks, so four briefs and four workers.";
    setPaused(false);
    render();
  }

  $$("[data-answer]").forEach((button) => {
    button.addEventListener("click", () => {
      if (answeredAt !== null) return;
      answeredAt = clock;
      reply.textContent = `“${button.dataset.answer}” Passed on to worker 1.`;
      live.textContent = reply.textContent;
      // The buttons are about to disappear, so keep keyboard focus nearby.
      const next = calm.matches ? usage : again;
      next.focus({ preventScroll: true });
      setPaused(false);
    });
  });
  pauseButton.addEventListener("click", () => setPaused(!paused));
  again.addEventListener("click", restart);

  const NOTE = {
    green: "Green. Specified work goes to Claude Opus 5.5. Drag past 75% to see it move.",
    amber: "Amber. Same routes, plus any session caps you have set.",
    red: "Red. New Opus work goes to Codex. Claude is kept for Jarvis.",
  };
  function readUsage() {
    const value = Number(usage.value);
    const next = bandOf(value);
    $("#usage-out b").textContent = `${value}%`;
    $("#usage-out .lamp").dataset.band = next;
    usage.setAttribute("aria-valuetext", `${value}%, ${next}`);
    if (next === band) return;
    const rerouted = (next === "red") !== (band === "red");
    band = next;
    $("#usage-note").textContent = NOTE[band];
    if (rerouted) restart();
    else render();
    live.textContent = NOTE[band];
  }
  usage.addEventListener("input", readUsage);

  function calmChanged() {
    panel.classList.toggle("still", calm.matches);
    if (calm.matches) {
      cancelAnimationFrame(frame);
      frame = 0;
      started = true;
      clock += 60;
      render();
    }
  }
  calm.addEventListener("change", calmChanged);

  ask.classList.add("pending");
  build();
  readUsage();
  calmChanged();
  new ResizeObserver(build).observe(host);
  if (!calm.matches) {
    pauseButton.disabled = true;
    const seen = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      seen.disconnect();
      if (!started) restart();
    }, { threshold: 0.25 });
    seen.observe(host);
  }
})();
