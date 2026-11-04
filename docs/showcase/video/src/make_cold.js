// Builds the cold open's frames from the recorded live takes, so its footage is exactly what the film shows later.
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
const segments = [
  ["shop", at("shop", "s1", 0.1), a, "the request, run live (sped-up badge)"],
  ["shop", beat("shop", "s1x").end + 0.2 - (w1 - a), w1 - a, "the fit scores, the top pick, then its reasons"],
  ["shop", ph("shop", "s3", "bound to", -0.2), w2 / 2, "the purchase mandate and what it is bound to"],
  ["shop", at("shop", "s5", 0.9), w2 / 2, "the confirmed order and its recorded checks"],
  ["trust", ph("trust", "x2", "But it declines", -0.3), w3, "the agent declining to place the order"],
];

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
  for (const [sc, t0, len, what] of segments) {
    let frames = cut(sc, t0, len);
    if (!frames.length) throw new Error(`no frames for ${sc} at ${t0}`);
    if (prev) {
      // A short crossfade from the last frame of the previous excerpt, taken out of this excerpt's start.
      const A = await raw(prev), B = await raw(frames[0].file);
      for (let k = 1; k <= XFADE; k++) {
        const x = k / (XFADE + 1), px = Buffer.alloc(A.data.length);
        for (let i = 0; i < px.length; i++) px[i] = Math.round(A.data[i] * (1 - x) + B.data[i] * x);
        await put(await sharp(px, { raw: A.info }).jpeg({ quality: 92 }).toBuffer(), 1 / FPS);
      }
      let skip = XFADE / FPS;
      while (skip > 1e-6 && frames.length > 1) {
        const take = Math.min(skip, frames[0].dur);
        frames[0].dur -= take; skip -= take;
        if (frames[0].dur <= 1e-6) frames.shift();
      }
    }
    for (const f of frames) await put(f.file, f.dur);
    prev = frames.at(-1).file;
    console.log(`${sc.padEnd(6)} ${t0.toFixed(2).padStart(7)}s +${len.toFixed(2)}s  ${what}`);
  }
  const total = list.reduce((s, f) => s + f.dur, 0);
  fs.writeFileSync(path.join(dir, "list.ffconcat"),
    "ffconcat version 1.0\n" + list.map((f) => `file '${f.name}'\nduration ${f.dur.toFixed(6)}\n`).join("") + `file '${list.at(-1).name}'\n`);
  console.log(`cold: ${list.length} frames, ${total.toFixed(2)} s (scene ${cold.duration} s)`);
})().catch((e) => { console.error(e); process.exit(1); });
