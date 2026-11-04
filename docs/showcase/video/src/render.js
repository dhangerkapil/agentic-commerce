// Renders the video's motion-graphics scenes frame by frame (deterministic, 30 fps) with headless Microsoft Edge.
// Usage:
//   node render.js <work-dir> scenes [hook,title,...] [--jobs 3]   → <work>/frames/<scene>/ + list.ffconcat
//   node render.js <work-dir> still <scene> <t1,t2,...>             → <work>/stills/<scene>-<t>.png (layout checks)
// The live Trust Console recording is in record_demo.js.
const { chromium } = require("playwright-core");
const fs = require("fs");
const path = require("path");

const EDGE = process.env.EDGE_PATH || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const FPS = 30;
const SCENES = path.join(__dirname, "scenes");

function timeline(scene) {
  return { duration: scene.duration, beats: Object.fromEntries(scene.beats.map((b) => [b.id, { start: b.start, end: b.end, text: b.text }])) };
}

async function openScene(browser, scene) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  await page.goto("file:///" + path.join(SCENES, scene.page).replace(/\\/g, "/"));
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate((tl) => window.__init(tl), timeline(scene));
  await page.waitForTimeout(150);
  return page;
}

async function renderScene(browser, work, scene) {
  const page = await openScene(browser, scene);
  const cdp = await page.context().newCDPSession(page);
  const dir = path.join(work, "frames", scene.id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  const n = Math.round(scene.duration * FPS);
  const list = [];
  let last = null;
  const t0 = Date.now();
  for (let i = 0; i < n; i++) {
    await page.evaluate((t) => window.__seek(t), i / FPS);
    const { data } = await cdp.send("Page.captureScreenshot", { format: "jpeg", quality: 93 });
    if (data === last) { list[list.length - 1].frames += 1; continue; }
    const file = `f${String(list.length).padStart(5, "0")}.jpg`;
    fs.writeFileSync(path.join(dir, file), Buffer.from(data, "base64"));
    list.push({ file, frames: 1 });
    last = data;
  }
  writeConcat(dir, list);
  fs.writeFileSync(path.join(dir, "meta.json"), JSON.stringify({ scene: scene.id, duration: scene.duration, frames: n, unique: list.length }));
  console.log(`${scene.id}: ${n} frames (${list.length} unique) in ${((Date.now() - t0) / 1000).toFixed(0)} s`);
  await page.close();
}

function writeConcat(dir, list) {
  const lines = ["ffconcat version 1.0"];
  for (const f of list) lines.push(`file '${f.file}'`, `duration ${(f.frames / FPS).toFixed(6)}`);
  lines.push(`file '${list[list.length - 1].file}'`);
  fs.writeFileSync(path.join(dir, "list.ffconcat"), lines.join("\n") + "\n");
}

async function stills(browser, work, scene, times) {
  const page = await openScene(browser, scene);
  const dir = path.join(work, "stills");
  fs.mkdirSync(dir, { recursive: true });
  for (const t of times) {
    await page.evaluate((x) => window.__seek(x), t);
    const file = path.join(dir, `${scene.id}-${t.toFixed(1)}.png`);
    await page.screenshot({ path: file });
    console.log(file);
  }
  await page.close();
}

(async () => {
  const [work, mode, ...rest] = process.argv.slice(2);
  const narration = JSON.parse(fs.readFileSync(path.join(work, "narration.json"), "utf8"));
  const sceneById = Object.fromEntries(narration.scenes.map((s) => [s.id, s]));
  const browser = await chromium.launch({ executablePath: EDGE, headless: true, args: ["--force-color-profile=srgb", "--hide-scrollbars"] });
  try {
    if (mode === "still") {
      const scene = sceneById[rest[0]];
      const times = rest[1].split(",").map((x) => (x.includes("@") || /[a-z]/i.test(x) ? x : parseFloat(x)));
      const resolved = [];
      for (const x of times) {
        if (typeof x === "number") { resolved.push(x); continue; }
        // "beat", "beat+1.5" or "beat@end-0.2"
        const m = /^([\w-]+)(@end)?([+-][\d.]+)?$/.exec(x);
        const b = scene.beats.find((y) => y.id === m[1]);
        resolved.push((m[2] ? b.end : b.start) + (m[3] ? parseFloat(m[3]) : 0));
      }
      await stills(browser, work, scene, resolved);
    } else {
      const ids = rest[0] && !rest[0].startsWith("--") ? rest[0].split(",") : narration.scenes.filter((s) => s.kind === "scene").map((s) => s.id);
      const jobsIdx = rest.indexOf("--jobs");
      const jobs = jobsIdx >= 0 ? parseInt(rest[jobsIdx + 1], 10) : 3;
      const queue = [...ids];
      await Promise.all(Array.from({ length: jobs }, async () => {
        while (queue.length) await renderScene(browser, work, sceneById[queue.shift()]);
      }));
    }
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
