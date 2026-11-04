// Builds the "cold" scene's frames from the recorded live takes: the teaser's live demo, which follows the shift, so its
// footage is exactly what the full film shows in its live chapters. (The full film no longer plays this scene.)
// Usage: node make_cold.js <work-dir>     (after record_demo.js has recorded shop and trust, and narrate.py has run)
// Writes <work>/frames/cold/ (copied frames, short crossfades between excerpts) and its list.ffconcat.
const fs = require("fs");
const path = require("path");
const sharp = require("sharp");

const FPS = 30, XFADE = 6;
const work = process.argv[2];
if (!work) throw new Error("usage: node make_cold.js <work-dir>");
const N = JSON.parse(fs.readFileSync(path.join(work, "narration.json"), "utf8"));
const scene = (id) => N.scenes.find((s) => s.id === id);
const beat = (sc, id) => scene(sc).beats.find((b) => b.id === id);
const at = (sc, id, off = 0) => beat(sc, id).start + off;
const ph = (sc, id, phrase, off = 0) => {
  const b = beat(sc, id), i = b.text.indexOf(phrase);
  if (i < 0) throw new Error(`phrase not in ${id}: ${phrase}`);
  return b.start + (i / b.text.length) * (b.end - b.start) + off;
};

function entries(sc) {
  const lines = fs.readFileSync(path.join(work, "frames", sc, "list.ffconcat"), "utf8").split(/\r?\n/);
  const out = [];
  let t = 0;
  for (let i = 0; i < lines.length; i++) {
    const m = /^file '(.+)'$/.exec(lines[i]);
    if (!m) continue;
    const d = parseFloat((/^duration ([\d.]+)/.exec(lines[i + 1] || "") || [0, 1 / FPS])[1]);
    out.push({ file: path.join(work, "frames", sc, m[1]), t0: t, t1: t + d });
    t += d;
  }
  return out;
}

// The frames of `sc` between t0 and t0 + len, with durations clipped to that window.
function cut(sc, t0, len) {
  const t1 = t0 + len;
  return entries(sc).filter((e) => e.t1 > t0 && e.t0 < t1).map((e) => ({ file: e.file, dur: Math.min(e.t1, t1) - Math.max(e.t0, t0) }));
}

const cold = scene("cold");
const w1 = beat("cold", "co2").start;
const w2 = beat("cold", "co3").start - beat("cold", "co2").start;
const w3 = cold.duration - beat("cold", "co3").start;
const a = 2.3;
// The fifth field marks the payment excerpts, which carry their own disclosure (see withNote).
const segments = [
  ["shop", at("shop", "s1", 0.1), a, "the request, run live (sped-up badge)"],
  ["shop", beat("shop", "s1x").end + 0.2 - (w1 - a), w1 - a, "the fit scores, the top pick, then its reasons"],
  ["shop", ph("shop", "s3", "bound to", -0.2), w2 / 2, "the purchase mandate and what it is bound to", true],
  ["shop", at("shop", "s5", 0.9), w2 / 2, "the confirmed order and its recorded checks", true],
  ["trust", ph("trust", "x2", "But it declines", -0.3), w3, "the agent declining to place the order"],
];

// The teaser is often watched on its own, so the mandate and order excerpts say what is real about payments, in a
// caption styled like the recording's own and stacked just above it (that caption's top-left is TAG_LEFT, TAG_TOP).
const NOTE = "Simulated payments \u00b7 Visa adapter prototype tested offline only; switched off";
const TAG_LEFT = 25, TAG_TOP = 1025, NOTE_H = 32;
const noteText = (x, y, fill) => `<text x="${x}" y="${y}" font-family="Segoe UI" font-weight="600" font-size="16.5" letter-spacing="0.45" fill="${fill}">${NOTE}</text>`;
let notePill = null;
async function withNote(src) {
  if (!notePill) {
    const probe = await sharp(Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="900" height="40">${noteText(0, 26, "#000")}</svg>`)).png().trim().toBuffer({ resolveWithObject: true });
    const w = probe.info.width + 28;
    notePill = await sharp(Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${NOTE_H}"><rect width="${w}" height="${NOTE_H}" rx="8" fill="#1b2a41" fill-opacity="0.93"/>${noteText(14, 21.6, "#e8eef8")}</svg>`)).png().toBuffer();
  }
  return sharp(src).composite([{ input: notePill, left: TAG_LEFT, top: TAG_TOP - 6 - NOTE_H }]).jpeg({ quality: 92 }).toBuffer();
}

(async () => {
  const dir = path.join(work, "frames", "cold");
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  const list = [];
  let n = 0;
  const put = async (src, dur) => {
    const name = `f${String(n++).padStart(5, "0")}.jpg`;
    if (Buffer.isBuffer(src)) fs.writeFileSync(path.join(dir, name), src);
    else fs.copyFileSync(src, path.join(dir, name));
    list.push({ name, dur });
  };
  const raw = async (file) => sharp(file).removeAlpha().raw().toBuffer({ resolveWithObject: true });
  let prev = null;
  for (const [sc, t0, len, what, note] of segments) {
    let frames = cut(sc, t0, len);
    if (!frames.length) throw new Error(`no frames for ${sc} at ${t0}`);
    if (prev) {
      // A short crossfade from the last frame of the previous excerpt, taken out of this excerpt's start.
      const A = await raw(prev), B = await raw(frames[0].file);
      for (let k = 1; k <= XFADE; k++) {
        const x = k / (XFADE + 1), px = Buffer.alloc(A.data.length);
        for (let i = 0; i < px.length; i++) px[i] = Math.round(A.data[i] * (1 - x) + B.data[i] * x);
        const blend = await sharp(px, { raw: A.info }).jpeg({ quality: 92 }).toBuffer();
        await put(note ? await withNote(blend) : blend, 1 / FPS);
      }
      let skip = XFADE / FPS;
      while (skip > 1e-6 && frames.length > 1) {
        const take = Math.min(skip, frames[0].dur);
        frames[0].dur -= take; skip -= take;
        if (frames[0].dur <= 1e-6) frames.shift();
      }
    }
    for (const f of frames) await put(note ? await withNote(f.file) : f.file, f.dur);
    prev = frames.at(-1).file;
    console.log(`${sc.padEnd(6)} ${t0.toFixed(2).padStart(7)}s +${len.toFixed(2)}s  ${what}${note ? "  [payment note]" : ""}`);
  }
  const total = list.reduce((s, f) => s + f.dur, 0);
  fs.writeFileSync(path.join(dir, "list.ffconcat"),
    "ffconcat version 1.0\n" + list.map((f) => `file '${f.name}'\nduration ${f.dur.toFixed(6)}\n`).join("") + `file '${list.at(-1).name}'\n`);
  console.log(`cold: ${list.length} frames, ${total.toFixed(2)} s (scene ${cold.duration} s)`);
})().catch((e) => { console.error(e); process.exit(1); });
