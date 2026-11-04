// Recording overlay for the live Shopping and Travel concierges: cursor, camera, callouts, lower thirds, badges and
// redaction, driven by virtual time. Injected by record_demo.js. Nothing here changes what the app or the hosted agent does;
// it only draws on top and moves a "camera" (a CSS transform on <body>) so details are readable in a 1080p video.
(() => {
  if (window.__ovl) return;
  const W = () => window.innerWidth, H = () => window.innerHeight;
  const ease = (x) => (x <= 0 ? 0 : x >= 1 ? 1 : x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const lerp = (a, b, p) => a + (b - a) * p;
  const lerpObj = (a, b, p) => Object.fromEntries(Object.keys(b).map((k) => [k, lerp(a[k], b[k], p)]));

  const style = document.createElement("style");
  style.textContent = `
    html { overflow: hidden !important; } ::-webkit-scrollbar { display: none; }
    body { transform-origin: 0 0; will-change: transform; }
    #ovl { position: fixed; inset: 0; pointer-events: none; z-index: 2147483647; font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; }
    #ovl-cur { position: absolute; left: 0; top: 0; width: 26px; height: 26px; filter: drop-shadow(0 3px 5px rgba(0,0,0,.35)); }
    .ovl-rip { position: absolute; width: 44px; height: 44px; margin: -22px 0 0 -22px; border-radius: 50%; border: 3px solid #2f5e8a; background: rgba(47,94,138,.18); }
    .ovl-box { position: absolute; border: 3px solid #2f5e8a; border-radius: 10px; box-shadow: 0 0 0 4px rgba(47,94,138,.18), 0 10px 30px -10px rgba(18,28,46,.45); }
    .ovl-lbl { position: absolute; padding: 7px 12px; border-radius: 9px; background: #1b2a41; color: #fff; font: 600 16px/1.2 "Segoe UI Variable Text", "Segoe UI", sans-serif; white-space: nowrap; box-shadow: 0 8px 24px -8px rgba(0,0,0,.45); }
    #ovl-lower { position: absolute; left: 22px; bottom: 22px; display: flex; gap: 12px; align-items: stretch; background: rgba(255,255,255,.97); border-radius: 12px; padding: 11px 18px 11px 12px; box-shadow: 0 14px 36px -12px rgba(18,28,46,.45); }
    #ovl-lower i { width: 6px; border-radius: 3px; background: #2f5e8a; }
    #ovl-lower b { display: block; font: 700 19px/1.2 "Segoe UI Variable Display", "Segoe UI", sans-serif; color: #1b2a41; }
    #ovl-lower span { display: block; font: 400 14px/1.3 "Segoe UI", sans-serif; color: #5b6b82; margin-top: 3px; }
    #ovl-badge { position: absolute; left: 50%; top: 84px; transform: translateX(-50%); padding: 8px 16px; border-radius: 999px; background: #1b2a41; color: #fff; font: 600 15px/1.2 "Segoe UI", sans-serif; box-shadow: 0 10px 28px -10px rgba(0,0,0,.5); white-space: nowrap; }
    #ovl-tag { position: absolute; right: 18px; bottom: 18px; padding: 6px 12px; border-radius: 8px; background: rgba(27,42,65,.86); color: #e8eef8; font: 600 12.5px/1 "Segoe UI", sans-serif; letter-spacing: .03em; }
    .ovl-red { position: absolute; border-radius: 6px; backdrop-filter: blur(7px); -webkit-backdrop-filter: blur(7px); background: rgba(230,236,245,.62); }
    .ovl-rt { position: absolute; padding: 3px 10px; border-radius: 999px; color: #fff; font: 700 12.5px/1.3 "Segoe UI", sans-serif; white-space: nowrap; box-shadow: 0 6px 16px -8px rgba(0,0,0,.5); }
  `;
  document.head.appendChild(style);
  const root = document.createElement("div");
  root.id = "ovl";
  root.innerHTML = `<svg id="ovl-cur" viewBox="0 0 26 26"><path d="M3 2 L3 21 L8.2 16.4 L11.6 24 L15 22.5 L11.7 15 L18.8 15 Z" fill="#fff" stroke="#111827" stroke-width="1.6" stroke-linejoin="round"/></svg>
    <div id="ovl-lower"><i></i><div><b></b><span></span></div></div><div id="ovl-badge"></div><div id="ovl-tag">Simulated catalogue and money · real runs of the deployed agents</div>`;
  document.documentElement.appendChild(root);
  const $cur = root.querySelector("#ovl-cur"), $lower = root.querySelector("#ovl-lower"), $badge = root.querySelector("#ovl-badge"), $tag = root.querySelector("#ovl-tag");

  const S = {
    t: 0, applied: { tx: 0, ty: 0, s: 1 },
    cam: [], cur: [], curVis: [], ripples: [], callouts: [], lowers: [], badges: [], tags: [], scrolls: [], rowtags: [],
    redact: [], redactEls: [], rtEls: [],
  };
  function track(list, t, def) {
    let v = def;
    for (const k of list) {
      if (t >= k.t1) v = k.to;
      else if (t >= k.t0) { v = lerpObj(k.from, k.to, ease((t - k.t0) / Math.max(1e-6, k.t1 - k.t0))); break; }
      else break;
    }
    return v;
  }
  const camAt = (t) => track(S.cam, t, { tx: 0, ty: 0, s: 1 });
  const curAt = (t) => track(S.cur, t, { x: W() * 0.66, y: H() * 0.6 });
  const alpha = (t, t0, t1, f = 0.25) => (t < t0 || t > t1 ? 0 : Math.min(1, (t - t0) / f, (t1 - t) / f));

  function resolve(target) { return typeof target === "string" ? document.querySelector(target) : target; }
  function layoutRect(el) {
    const r = resolve(el).getBoundingClientRect(), a = S.applied;
    return { x: (r.left - a.tx) / a.s, y: (r.top - a.ty) / a.s, w: r.width / a.s, h: r.height / a.s };
  }
  function union(rects) {
    const x0 = Math.min(...rects.map((r) => r.x)), y0 = Math.min(...rects.map((r) => r.y));
    const x1 = Math.max(...rects.map((r) => r.x + r.w)), y1 = Math.max(...rects.map((r) => r.y + r.h));
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
  }
  function toView(rect, cam) { return { x: cam.tx + cam.s * rect.x, y: cam.ty + cam.s * rect.y, w: cam.s * rect.w, h: cam.s * rect.h }; }
  const inter = (p, q) => Math.max(0, Math.min(p.x + p.w, q.x + q.w) - Math.max(p.x, q.x)) * Math.max(0, Math.min(p.y + p.h, q.y + q.h) - Math.max(p.y, q.y));

  // Rects of what a label must not hide, in view space for camera `cam`: page text, plus small graphics (bars, dots, chips,
  // charts) as { ...rect, g: true }. Each rect is clipped to its scroll containers, so items scrolled out of a list don't count.
  function obstacleRects(cam) {
    const a = S.applied, out = [], range = document.createRange(), clips = new Map();
    const clipOf = (el) => {
      if (!el || el === document.body) return null;
      if (clips.has(el)) return clips.get(el);
      let c = clipOf(el.parentElement);
      const cs = getComputedStyle(el);
      if (cs.overflowX !== "visible" || cs.overflowY !== "visible") {
        const r = el.getBoundingClientRect();
        c = c ? { l: Math.max(c.l, r.left), t: Math.max(c.t, r.top), r: Math.min(c.r, r.right), b: Math.min(c.b, r.bottom) } : { l: r.left, t: r.top, r: r.right, b: r.bottom };
      }
      clips.set(el, c);
      return c;
    };
    const add = (r, owner, g) => {
      const c = clipOf(owner);
      let l = r.left, t = r.top, rr = r.right, b = r.bottom;
      if (c) { l = Math.max(l, c.l); t = Math.max(t, c.t); rr = Math.min(rr, c.r); b = Math.min(b, c.b); }
      if (rr - l < 1 || b - t < 1) return;
      const v = toView({ x: (l - a.tx) / a.s, y: (t - a.ty) / a.s, w: (rr - l) / a.s, h: (b - t) / a.s }, cam);
      if (v.x < W() && v.y < H() && v.x + v.w > 0 && v.y + v.h > 0) out.push(g ? { ...v, g } : v);
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, { acceptNode: (n) => (n.nodeValue.trim() ? 1 : 3) });
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (getComputedStyle(n.parentElement).visibility === "hidden") continue;
      range.selectNodeContents(n);
      for (const r of range.getClientRects()) add(r, n.parentElement, false);
    }
    for (const el of document.body.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2 || (r.width * r.height) / (a.s * a.s) > 40000) continue;
      let graphic = /^(svg|canvas|img)$/i.test(el.tagName);
      if (!graphic) {
        const cs = getComputedStyle(el), m = cs.backgroundColor.match(/[\d.]+/g);
        if (m && (m[3] === undefined || +m[3] > 0.4)) {
          const [R, G, B] = m.map(Number);
          graphic = Math.max(R, G, B) - Math.min(R, G, B) > 40 || 0.3 * R + 0.59 * G + 0.11 * B < 110;
        }
        graphic = graphic || cs.backgroundImage.includes("gradient");
      }
      if (graphic) add(r, el, true);
    }
    return out;
  }
  function lowerRect(lw) {
    const b = $lower.querySelector("b"), s = $lower.querySelector("span"), keep = [b.textContent, s.textContent];
    b.textContent = lw.title; s.textContent = lw.sub || "";
    const r = { x: 22, y: H() - 22 - $lower.offsetHeight, w: $lower.offsetWidth, h: $lower.offsetHeight };
    [b.textContent, s.textContent] = keep;
    return r;
  }
  // Picks the label position (below, above or beside the box, sliding along the edge) that hides the least. Covering text or
  // graphics costs 4x its area (12x when a line of text is cut through), other callouts / lower third / tag 8x, the box itself
  // 12x; drifting away from the box costs 1.5 per pixel beyond the box's own width.
  function placeLabel(box, lw, lh, t0, t1, opts) {
    const marks = obstacleRects(camAt(t0)), live = (o) => o.t0 < t1 && o.t1 > t0, solid = [];
    for (const c of S.callouts.filter(live)) solid.push(c.box, ...(c.lbl ? [c.lbl] : []));
    for (const l of S.lowers.filter(live)) solid.push(lowerRect(l));
    if (S.tags.some(live)) { const tr = $tag.getBoundingClientRect(); solid.push({ x: tr.left, y: tr.top, w: tr.width, h: tr.height }); }
    const sides = opts.side ? [opts.side, ...["below", "above", "right", "left"].filter((s) => s !== opts.side)] : ["below", "above", "right", "left"];
    const x0 = box.x + (opts.align === "right" ? box.w - lw : 0), cx = box.x + box.w / 2, slack = Math.max(0, (box.w - lw) / 2);
    let best = null;
    const tryAt = (x, y, cost) => {
      const r = { x: clamp(x, 12, W() - lw - 12), y: clamp(y, 8, H() - lh - 8), w: lw, h: lh };
      cost += 1.5 * Math.max(0, Math.abs(r.x + lw / 2 - cx) - slack) + 0.05 * Math.abs(r.x - x0);
      for (const q of marks) {
        const o = inter(r, q);
        if (o) cost += o * (q.g ? 4 : r.y > q.y || r.y + r.h < q.y + q.h ? 12 : 4);
      }
      for (const q of solid) cost += 8 * inter(r, q);
      cost += 12 * inter(r, box);
      if (!best || cost < best.cost) best = { ...r, cost };
    };
    sides.forEach((side, rank) => {
      if (side === "right" || side === "left") {
        return tryAt(side === "right" ? box.x + box.w + 9 : box.x - lw - 9, box.y + (box.h - lh) / 2, 60 * rank + 40);
      }
      // Hug the box first; in dense text, also look up to ~200 px further out for whitespace (6 per pixel of distance, so a
      // label only crosses other rows when everything nearer would hide text).
      for (const gap of [9, 4, ...Array.from({ length: 24 }, (_, k) => 17 + 8 * k)]) {
        const y = side === "below" ? box.y + box.h + gap : box.y - lh - gap;
        const base = 60 * rank + (gap === 9 ? 0 : gap === 4 ? 15 : 6 * gap);
        for (let x = box.x - lw + 24; x <= box.x + box.w + 280; x += 16) tryAt(x, y, base);
        tryAt(x0, y, base);
      }
    });
    return best;
  }

  const api = {
    S, camAt,
    // A Range over the nth match of `pattern` (case-insensitive) inside `root`, within one text node, so a callout can box a
    // phrase without editing the app's DOM (which React owns).
    findText(root, pattern, nth = 0) {
      root = resolve(root);
      if (!root) return null;
      const re = new RegExp(pattern, "i");
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let k = 0;
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const m = re.exec(n.nodeValue);
        if (!m || k++ < nth) continue;
        const r = document.createRange();
        r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
        return r;
      }
      return null;
    },
    // Blurs every visible match of these patterns (tenant addresses, IDs) on every frame.
    redactOn(patterns) { S.redact = patterns.map((p) => new RegExp(p, "gi")); },
    // Labels X-ray rows whose tool name matches a rule ({ match, label, color }) while they are on screen.
    rowTags(t0, t1, rules) { S.rowtags.push({ t0, t1, rules }); },
    // Wraps the first match of `pattern` (a RegExp source) inside `el` in a span and returns it, so callouts can target a phrase.
    mark(el, pattern) {
      el = resolve(el);
      if (!el) return null;
      const prior = [...el.querySelectorAll(".ovl-mark")].find((s) => s.dataset.p === pattern);
      if (prior) return prior;
      const re = new RegExp(pattern);
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const m = re.exec(n.nodeValue);
        if (!m) continue;
        const range = document.createRange();
        range.setStart(n, m.index); range.setEnd(n, m.index + m[0].length);
        const span = document.createElement("span");
        span.className = "ovl-mark";
        span.dataset.p = pattern;
        // A short phrase broken across two lines would get a box spanning both lines, so keep it on one line.
        if (m[0].length <= 60) span.style.whiteSpace = "nowrap";
        range.surroundContents(span);
        return span;
      }
      return null;
    },
    camTo(t0, dur, to) { S.cam.push({ t0, t1: t0 + dur, from: camAt(t0), to }); },
    camReset(t0, dur = 0.7) { api.camTo(t0, dur, { tx: 0, ty: 0, s: 1 }); },
    // Camera move that centers the union of `targets` at a zoom level (or fits it), clamped to the page.
    focus(t0, dur, targets, opts = {}) {
      const els = (Array.isArray(targets) ? targets : [targets]).map(resolve).filter(Boolean);
      if (!els.length) return null;
      const R = union(els.map(layoutRect));
      const fit = opts.fit ?? 0.86, max = opts.max ?? 2.0;
      const s = Math.max(1, opts.zoom ?? Math.min(max, (W() * fit) / R.w, ((H() - 120) * fit) / R.h));
      const docH = Math.max(H(), document.body.scrollHeight);
      let tx = W() / 2 - s * (R.x + R.w / 2);
      let ty = (H() - 60) / 2 - s * (R.y + R.h / 2) + (opts.dy ?? 0);
      tx = clamp(tx, W() - s * W(), 0);
      ty = clamp(ty, Math.min(0, H() - s * docH), 0);
      api.camTo(t0, dur, { tx, ty, s });
      return { tx, ty, s };
    },
    cursorShow(t0, t1) { S.curVis.push({ t0, t1 }); },
    cursorTo(t0, dur, target, dx = 0, dy = 0) {
      const el = resolve(target);
      const cam = camAt(t0 + dur);
      const r = toView(layoutRect(el), cam);
      const to = { x: r.x + Math.min(r.w * 0.5, 60) + dx, y: r.y + r.h * 0.5 + dy };
      S.cur.push({ t0, t1: t0 + dur, from: curAt(t0), to });
      return to;
    },
    click(t) { const p = curAt(t); S.ripples.push({ t, x: p.x, y: p.y, el: null }); },
    scroll(t0, dur, target, toTop) { const el = resolve(target); S.scrolls.push({ el, t0, t1: t0 + dur, from: el.scrollTop, to: toTop }); },
    callout(t0, t1, target, label, opts = {}) {
      const el = resolve(target);
      if (!el) return null;
      const pad = opts.pad ?? 6;
      const r = toView(layoutRect(el), camAt(t0));
      const box = { x: r.x - pad, y: r.y - pad, w: r.w + 2 * pad, h: r.h + 2 * pad };
      const color = opts.color || "#2f5e8a";
      const $box = document.createElement("div");
      $box.className = "ovl-box";
      Object.assign($box.style, { left: box.x + "px", top: box.y + "px", width: box.w + "px", height: box.h + "px", borderColor: color, opacity: 0 });
      root.appendChild($box);
      let $lbl = null, lbl = null;
      if (label) {
        $lbl = document.createElement("div");
        $lbl.className = "ovl-lbl";
        $lbl.textContent = label;
        $lbl.style.background = opts.labelBg || "#1b2a41";
        $lbl.style.opacity = 0;
        root.appendChild($lbl);
        const lw = $lbl.offsetWidth, lh = $lbl.offsetHeight;
        const anchor = opts.labelAt && resolve(opts.labelAt);
        if (anchor) {
          // Explicit spot (for dense tables: the column header), vertically centred on the anchor and widened so it covers
          // whole header labels rather than leaving half a word showing.
          const cam = camAt(t0), ar = toView(layoutRect(anchor), cam), range = document.createRange();
          const x = clamp(ar.x, 12, W() - lw - 12);
          let w = lw;
          for (const cell of anchor.parentElement.children) {
            range.selectNodeContents(cell);
            const tr = range.getBoundingClientRect(), a = S.applied;
            if (!tr.width) continue;
            const tv = toView({ x: (tr.left - a.tx) / a.s, y: 0, w: tr.width / a.s, h: 0 }, cam);
            if (tv.x < x + w && tv.x + tv.w > x + w - 4) w = tv.x + tv.w - x + 12;
          }
          if (w > lw) Object.assign($lbl.style, { boxSizing: "border-box", width: w + "px", textAlign: "center" });
          lbl = { x, y: clamp(ar.y + (ar.h - lh) / 2, 8, H() - lh - 8), w, h: lh };
        } else if (opts.auto === false) {
          const below = opts.side ? opts.side === "below" : box.y + box.h + lh + 14 < H() - 100;
          lbl = { x: clamp(box.x + (opts.align === "right" ? box.w - lw : 0), 12, W() - lw - 12), y: below ? box.y + box.h + 9 : box.y - lh - 9, w: lw, h: lh };
          lbl.y = clamp(lbl.y, 8, H() - lh - 8);
        } else lbl = placeLabel(box, lw, lh, t0, t1, opts);
        Object.assign($lbl.style, { left: lbl.x + "px", top: lbl.y + "px" });
      }
      S.callouts.push({ t0, t1, $box, $lbl, box, lbl });
      return { box, lbl };
    },
    lower(t0, t1, title, sub, color = "#2f5e8a") { S.lowers.push({ t0, t1, title, sub, color }); },
    badge(t0, t1, text) { const b = { t0, t1, text }; S.badges.push(b); return S.badges.length - 1; },
    badgeText(i, text) { S.badges[i].text = text; },
    tag(t0, t1) { S.tags.push({ t0, t1 }); },

    seek(t) {
      S.t = t;
      const c = camAt(t);
      document.body.style.transform = `translate(${c.tx}px, ${c.ty}px) scale(${c.s})`;
      S.applied = c;
      for (const sc of S.scrolls) {
        if (t < sc.t0 || sc.done) continue;
        sc.el.scrollTop = lerp(sc.from, sc.to, ease((t - sc.t0) / (sc.t1 - sc.t0)));
        // Once a scroll lands, the app may scroll the list itself (a new answer streams in at the bottom).
        if (t >= sc.t1) sc.done = true;
      }
      const p = curAt(t);
      const vis = S.curVis.reduce((a, v) => Math.max(a, alpha(t, v.t0, v.t1, 0.2)), 0);
      $cur.style.transform = `translate(${p.x - 3}px, ${p.y - 2}px)`;
      $cur.style.opacity = vis;
      for (const r of S.ripples) {
        const age = t - r.t;
        if (!r.el) { r.el = document.createElement("div"); r.el.className = "ovl-rip"; root.insertBefore(r.el, $cur); }
        const on = age >= 0 && age < 0.55;
        r.el.style.opacity = on ? 1 - age / 0.55 : 0;
        r.el.style.transform = `translate(${r.x}px, ${r.y}px) scale(${0.3 + age * 2.2})`;
      }
      for (const co of S.callouts) {
        const a = alpha(t, co.t0, co.t1, 0.25);
        co.$box.style.opacity = a;
        co.$box.style.transform = `scale(${1 + 0.06 * (1 - Math.min(1, (t - co.t0) / 0.25))})`;
        if (co.$lbl) co.$lbl.style.opacity = a;
      }
      const lw = S.lowers.find((l) => t >= l.t0 && t <= l.t1);
      if (lw) {
        const a = alpha(t, lw.t0, lw.t1, 0.35);
        $lower.querySelector("b").textContent = lw.title;
        $lower.querySelector("span").textContent = lw.sub || "";
        $lower.querySelector("i").style.background = lw.color;
        $lower.style.opacity = a;
        $lower.style.transform = `translateX(${-24 * (1 - a)}px)`;
      } else $lower.style.opacity = 0;
      const bd = S.badges.find((b) => t >= b.t0 && t <= b.t1);
      $badge.style.opacity = bd ? alpha(t, bd.t0, bd.t1, 0.25) : 0;
      if (bd) $badge.textContent = bd.text;
      $tag.style.opacity = S.tags.reduce((a, v) => Math.max(a, alpha(t, v.t0, v.t1, 0.4)), 0);
      $tag.classList.toggle("zoomed", c.s > 1.02);
      drawRedactions();
      drawRowTags(t);
    },
  };

  // Clip rect (viewport space) of an element's scroll containers, so text scrolled out of a list is not counted.
  function clipFor(el, cache) {
    if (!el || el === document.body || el === document.documentElement) return null;
    if (cache.has(el)) return cache.get(el);
    let c = clipFor(el.parentElement, cache);
    const cs = getComputedStyle(el);
    if (cs.overflowX !== "visible" || cs.overflowY !== "visible") {
      const r = el.getBoundingClientRect();
      c = c ? { l: Math.max(c.l, r.left), t: Math.max(c.t, r.top), r: Math.min(c.r, r.right), b: Math.min(c.b, r.bottom) }
        : { l: r.left, t: r.top, r: r.right, b: r.bottom };
    }
    cache.set(el, c);
    return c;
  }
  function drawRedactions() {
    if (!S.redact.length) return;
    const rects = [], cache = new Map();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, { acceptNode: (n) => (n.nodeValue.trim() ? 1 : 3) });
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      for (const re of S.redact) {
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(n.nodeValue))) {
          if (!m[0].length) { re.lastIndex++; continue; }
          const r = document.createRange();
          r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
          const c = clipFor(n.parentElement, cache);
          for (const q of r.getClientRects()) {
            const box = { l: q.left - 3, t: q.top - 2, r: q.right + 3, b: q.bottom + 2 };
            if (c) { box.l = Math.max(box.l, c.l); box.t = Math.max(box.t, c.t); box.r = Math.min(box.r, c.r); box.b = Math.min(box.b, c.b); }
            if (box.r - box.l > 1 && box.b - box.t > 1) rects.push(box);
          }
        }
      }
    }
    while (S.redactEls.length < rects.length) { const d = document.createElement("div"); d.className = "ovl-red"; root.insertBefore(d, $cur); S.redactEls.push(d); }
    S.redactEls.forEach((d, i) => {
      const q = rects[i];
      if (!q) { d.style.display = "none"; return; }
      Object.assign(d.style, { display: "block", left: q.l + "px", top: q.t + "px", width: q.r - q.l + "px", height: q.b - q.t + "px" });
    });
  }
  function drawRowTags(t) {
    const items = [];
    for (const rt of S.rowtags) {
      if (t < rt.t0 || t > rt.t1) continue;
      const a = alpha(t, rt.t0, rt.t1, 0.25);
      for (const row of document.querySelectorAll(".activity-entry")) {
        // Rows of a collapsed X-ray are not on screen, though they still report a position.
        if (row.closest("details:not([open])")) continue;
        const code = row.querySelector("code");
        const name = code ? code.textContent.trim() : "";
        const rule = rt.rules.find((r) => new RegExp(r.match, "i").test(name));
        if (!rule) continue;
        const cr = code.getBoundingClientRect(), cont = row.closest(".messages");
        if (!cr.width || !cr.height) continue;
        if (cont) { const c = cont.getBoundingClientRect(); if (cr.top < c.top + 4 || cr.bottom > c.bottom - 4) continue; }
        items.push({ x: cr.right + 12, y: cr.top + cr.height / 2, label: rule.label, color: rule.color, a });
      }
    }
    while (S.rtEls.length < items.length) { const d = document.createElement("div"); d.className = "ovl-rt"; root.insertBefore(d, $cur); S.rtEls.push(d); }
    S.rtEls.forEach((d, i) => {
      const it = items[i];
      if (!it) { d.style.opacity = 0; return; }
      d.textContent = it.label; d.style.background = it.color; d.style.opacity = it.a;
      d.style.left = it.x + "px"; d.style.top = it.y - d.offsetHeight / 2 + "px";
    });
  }
  window.__ovl = api;
})();
