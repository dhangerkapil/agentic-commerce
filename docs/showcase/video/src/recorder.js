// Shared pieces of the screen recorder (record_demo.js): a frame recorder on a virtual video clock, the
// browser setup, and overlay helpers (cursor, callouts, lower thirds, camera). Nothing here changes what a page does; the
// overlay only draws on top of it.
const fs = require("fs");
const path = require("path");

const FPS = 30;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const C = { steel: "#2f5e8a", violet: "#574c93", sky: "#2f6fae", indigo: "#3b4688", slate: "#46566e", ink: "#1b2a41", muted: "#5b6b82" };

class Recorder {
  constructor(page, cdp, dir) { Object.assign(this, { page, cdp, dir, vt: 0, list: [], last: null }); }
  async shot() {
    // clip.scale re-renders at 4/3, so text stays crisp at 1920x1080
    return (await this.cdp.send("Page.captureScreenshot", { format: "jpeg", quality: 90, clip: { x: 0, y: 0, width: 1440, height: 810, scale: 4 / 3 } })).data;
  }
  push(data, dur) {
    if (data === this.last && this.list.length) { this.list[this.list.length - 1].dur += dur; return; }
    const file = `f${String(this.list.length).padStart(5, "0")}.jpg`;
    fs.writeFileSync(path.join(this.dir, file), Buffer.from(data, "base64"));
    this.list.push({ file, dur });
    this.last = data;
  }
  async step() {
    await this.page.evaluate((t) => window.__ovl.seek(t), this.vt);
    this.push(await this.shot(), 1 / FPS);
    this.vt += 1 / FPS;
  }
  async until(t) { while (this.vt < t - 1e-6) await this.step(); }
  // Captures the page in real time until `ready()` is true, then maps those frames onto [now, revealAt] of video time.
  // The badge says the run is sped up, so the compression is never hidden.
  async live(ready, revealAt, badge, label, timeoutMs = 300000) {
    const startVt = this.vt;
    const started = Date.now();
    const seg = [];
    for (;;) {
      await this.page.evaluate(([t, i, txt]) => {
        window.__ovl.badgeText(i, txt);
        window.__ovl.seek(t);
        // While the agents run (the Stop button shows), follow the newest message the way a person watching would.
        const list = document.querySelector(".chat-scroll");
        const running = [...document.querySelectorAll("button")].some((b) => b.textContent.trim() === "Stop");
        if (list && running) list.scrollTop = list.scrollHeight;
      }, [startVt, badge, `⏩  ${label} · sped up for the video`]);
      seg.push({ data: await this.shot(), real: Date.now() });
      const state = await ready();
      if (state === "error") throw new Error(`live run failed (${label})`);
      if (state) break;
      if (Date.now() - started > timeoutMs) throw new Error(`live run timed out (${label})`);
      await sleep(60);
    }
    const total = Math.max(1 / FPS, revealAt - startVt);
    if (seg.length < 2) this.push(seg[0].data, total);
    else {
      const span = seg[seg.length - 1].real - seg[0].real;
      for (let i = 0; i < seg.length - 1; i++) this.push(seg[i].data, ((seg[i + 1].real - seg[i].real) / span) * total);
    }
    this.vt = startVt + total;
    return (seg[seg.length - 1].real - started) / 1000;
  }
  finish(meta) {
    const lines = ["ffconcat version 1.0"];
    for (const f of this.list) lines.push(`file '${f.file}'`, `duration ${f.dur.toFixed(6)}`);
    lines.push(`file '${this.list[this.list.length - 1].file}'`);
    fs.writeFileSync(path.join(this.dir, "list.ffconcat"), lines.join("\n") + "\n");
    fs.writeFileSync(path.join(this.dir, "meta.json"), JSON.stringify({ ...meta, unique: this.list.length }, null, 2));
  }
}

// A new 1440x810 tab in the recording browser (headless Edge paints every frame), with the page's Content Security
// Policy bypassed for this tab only so the overlay can be injected.
async function openTab(ctx) {
  const page = await ctx.newPage();
  page.on("dialog", (d) => d.accept().catch(() => {}));
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 810, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Emulation.setFocusEmulationEnabled", { enabled: true });
  await cdp.send("Page.setBypassCSP", { enabled: true });
  await page.bringToFront();
  try {
    const { windowId } = await cdp.send("Browser.getWindowForTarget");
    await cdp.send("Browser.setWindowBounds", { windowId, bounds: { windowState: "normal" } });
    await page.bringToFront();
  } catch (e) { console.log("  (could not restore the window)", e.message); }
  console.log("visibility:", await page.evaluate(() => document.visibilityState));
  return { page, cdp };
}

// Injects the overlay and a small query helper: {sel}, {last}, {find, match} or {text, in, nth}.
async function installOverlay(page, redact) {
  await page.addScriptTag({ path: path.join(__dirname, "overlay.js") });
  if (redact) await page.evaluate((r) => window.__ovl.redactOn(r), redact);
  await page.evaluate(() => {
    window.__q = (s) => {
      if (s.text) {
        const scope = s.in === "answer" ? window.__lastAnswer?.() : document.querySelector(s.in || "body");
        for (const p of [].concat(s.text)) { const r = scope && window.__ovl.findText(scope, p, s.nth || 0); if (r) return r; }
        return null;
      }
      if (s.find) return [...document.querySelectorAll(s.find)].filter((e) => new RegExp(s.match, "i").test(e.textContent)).at(s.nth || 0) || null;
      if (s.last) return [...document.querySelectorAll(s.last)].at(-1) || null;
      return document.querySelector(s.sel);
    };
  });
  await page.evaluate(() => document.fonts.ready);
}

// Overlay helpers bound to one page and recorder. Times are video seconds.
function helpers(page, rec, misses = []) {
  const O = (fn, a) => page.evaluate(fn, a);
  const callout = (t0, t1, spec, label, opts = {}) => {
    // Never schedule a callout in the past, and keep each on screen long enough to read.
    t0 = Math.max(t0, rec.vt + 0.05);
    t1 = Math.max(t1, t0 + 1.2);
    return O(({ t0, t1, spec, label, opts }) => {
      const el = window.__q(spec);
      return el ? window.__ovl.callout(t0, t1, el, label, opts) : null;
    }, { t0, t1, spec, label, opts }).then((r) => { if (!r) { misses.push(label || JSON.stringify(spec)); console.log("  (callout target missing)", label, JSON.stringify(spec)); } return r; });
  };
  const focus = (t0, dur, specs, opts = {}) => (t0 = Math.max(t0, rec.vt), O(({ t0, dur, specs, opts }) => window.__ovl.focus(t0, dur, specs.map(window.__q).filter(Boolean), opts), { t0, dur, specs, opts }));
  const camReset = (t0, dur = 0.6) => (t0 = Math.max(t0, rec.vt), O(({ t0, dur }) => window.__ovl.camReset(t0, dur), { t0, dur }));
  const cursorTo = (t0, dur, spec) => O(({ t0, dur, spec }) => { const el = window.__q(spec); return el ? window.__ovl.cursorTo(t0, dur, el) : null; }, { t0, dur, spec });
  const cursorShow = (t0, t1) => O(({ t0, t1 }) => window.__ovl.cursorShow(t0, t1), { t0, t1 });
  const lower = (t0, t1, title, sub, color = C.steel) => O((a) => window.__ovl.lower(a.t0, a.t1, a.title, a.sub, a.color), { t0, t1, title, sub, color });
  const badge = (t0, t1) => O(({ t0, t1 }) => window.__ovl.badge(t0, t1, ""), { t0, t1 });
  const ripple = (t) => O((t) => window.__ovl.click(t), t);
  const realClick = (spec) => O((s) => { const el = window.__q(s); if (el) el.click(); return !!el; }, spec);
  // Scrolls `box` (animated on the video clock) so `spec` sits `margin` px below its top; returns the end time.
  const reveal = async (t0, spec, margin = 24, dur = 0.55, box = ".chat-scroll") => {
    t0 = Math.max(t0, rec.vt);
    const top = await O(({ spec, margin, box }) => {
      const el = window.__q(spec), b = document.querySelector(box);
      if (!el || !b) return null;
      const r = el.getBoundingClientRect(), br = b.getBoundingClientRect(), a = window.__ovl.S.applied;
      const y = (r.top - a.ty) / a.s - (br.top - a.ty) / a.s + b.scrollTop - margin;
      return Math.max(0, Math.min(b.scrollHeight - b.clientHeight, Math.round(y)));
    }, { spec, margin, box });
    if (top === null) { console.log("  (scroll target missing)", JSON.stringify(spec)); return t0; }
    await O(({ t0, dur, top, box }) => window.__ovl.scroll(t0, dur, box, top), { t0, dur, top, box });
    return t0 + dur;
  };
  // Cursor to `spec`, a click ripple, then a real click. Returns the real time of the click.
  const clickOn = async (t0, spec, move = 0.5) => {
    t0 = Math.max(t0, rec.vt + 0.05);
    await rec.until(t0);
    await cursorShow(t0 - 0.2, t0 + move + 0.8);
    await cursorTo(t0, move, spec);
    await rec.until(t0 + move + 0.05);
    await ripple(t0 + move + 0.05);
    await realClick(spec);
    return Date.now();
  };
  return { O, callout, focus, camReset, cursorTo, cursorShow, lower, badge, ripple, realClick, reveal, clickOn };
}

// Beat times for one scene of narration.json: at(beat, off), end(beat, off), and ph(beat, phrase, off) — where a phrase
// starts, estimated from its character position in the beat's narration.
function clock(narration, sceneId) {
  const scene = narration.scenes.find((s) => s.id === sceneId);
  if (!scene) throw new Error(`no scene ${sceneId} in narration.json`);
  const B = Object.fromEntries(scene.beats.map((b) => [b.id, b]));
  const at = (id, off = 0) => B[id].start + off;
  const end = (id, off = 0) => B[id].end + off;
  const ph = (id, phrase, off = 0) => {
    const b = B[id], i = b.text.indexOf(phrase);
    if (i < 0) throw new Error(`phrase not in ${id}: ${phrase}`);
    return b.start + (i / b.text.length) * (b.end - b.start) + off;
  };
  return { scene, B, at, end, ph, D: scene.duration };
}

module.exports = { FPS, C, sleep, Recorder, openTab, installOverlay, helpers, clock };
