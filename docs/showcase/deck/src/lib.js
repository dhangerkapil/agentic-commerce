// Palette, fonts and drawing helpers for the trusted agentic commerce deck: light, cool content slides in steel blue and
// muted violet, with dark indigo opening and closing slides (the video's palette). No red and no green in the design.
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const React = require("react");
const ReactDOMServer = require("react-dom/server");
const sharp = require("sharp");
const lu = require("react-icons/lu");

const C = {
  bg: "F4F7FB", surface: "FFFFFF", border: "DCE3EE", line: "C9D4E3",
  ink: "1B2A41", text: "334155", muted: "5B6B82", faint: "6B7A90",
  steel: "4A7BA8", steelDeep: "2F5E8A", steelTint: "E6EEF7", steelGlow: "A9C4E2",
  violet: "7E73B8", violetDeep: "574C93", violetTint: "EEEBF8", violetGlow: "C6BDEB",
  sky: "5D9BD5", skyDeep: "2F6FAE", skyTint: "E5F0FA",
  indigo: "5A67B0", indigoDeep: "3B4688", indigoTint: "E8EAF7",
  slate: "6F8098", slateDeep: "46566E", slateTint: "EDF1F6",
  gold: "B8975A", goldDeep: "7D6232", goldTint: "F6EFE1",
  night: "121A33", nightText: "C5CFE6", nightMuted: "9FB0D0",
  codeBg: "EEF2F8", codeText: "26344A",
};
const TONES = {
  steel: { accent: C.steel, deep: C.steelDeep, tint: C.steelTint },
  violet: { accent: C.violet, deep: C.violetDeep, tint: C.violetTint },
  sky: { accent: C.sky, deep: C.skyDeep, tint: C.skyTint },
  indigo: { accent: C.indigo, deep: C.indigoDeep, tint: C.indigoTint },
  slate: { accent: C.slate, deep: C.slateDeep, tint: C.slateTint },
  gold: { accent: C.gold, deep: C.goldDeep, tint: C.goldTint },
  neutral: { accent: C.faint, deep: C.muted, tint: "EEF2F7" },
};
const FONT = "Segoe UI", SEMI = "Segoe UI Semibold", LIGHT = "Segoe UI Light", MONO = "Consolas";
const W = 13.333, H = 7.5, MX = 0.6, CW = W - 2 * MX;

const cache = new Map();
async function icon(name, color) {
  const key = `${name}|${color}`;
  if (cache.has(key)) return cache.get(key);
  const Comp = lu[name];
  if (!Comp) throw new Error(`Missing icon ${name}`);
  const svg = ReactDOMServer.renderToStaticMarkup(React.createElement(Comp, { color: `#${color}`, size: "256" }));
  const data = "image/png;base64," + (await sharp(Buffer.from(svg)).png().toBuffer()).toString("base64");
  cache.set(key, data);
  return data;
}

// An official Azure service icon (docs/showcase/assets/azure-icons/<slug>.svg), rasterised for PowerPoint.
async function azure(slug) {
  const key = `az|${slug}`;
  if (cache.has(key)) return cache.get(key);
  const file = path.join(__dirname, "..", "..", "assets", "azure-icons", `${slug}.svg`);
  const png = await sharp(fs.readFileSync(file), { density: 600 })
    .resize(256, 256, { fit: "contain", background: { r: 255, g: 255, b: 255, alpha: 0 } }).png().toBuffer();
  const data = "image/png;base64," + png.toString("base64");
  cache.set(key, data);
  return data;
}

// Slide backdrops, rendered once: a light, cool wash for content slides and a deep indigo field for the open and close.
async function backdrop(kind) {
  const svg = kind === "dark"
    ? `<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><defs>
        <radialGradient id="a" cx="18%" cy="10%" r="65%"><stop offset="0" stop-color="#3a4f8f" stop-opacity=".75"/><stop offset="1" stop-color="#3a4f8f" stop-opacity="0"/></radialGradient>
        <radialGradient id="b" cx="90%" cy="95%" r="60%"><stop offset="0" stop-color="#6a5fae" stop-opacity=".55"/><stop offset="1" stop-color="#6a5fae" stop-opacity="0"/></radialGradient></defs>
        <rect width="1920" height="1080" fill="#0f1731"/><rect width="1920" height="1080" fill="url(#a)"/><rect width="1920" height="1080" fill="url(#b)"/></svg>`
    : `<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><defs>
        <radialGradient id="a" cx="88%" cy="-8%" r="70%"><stop offset="0" stop-color="#dfe8f6"/><stop offset="1" stop-color="#dfe8f6" stop-opacity="0"/></radialGradient>
        <radialGradient id="b" cx="-6%" cy="108%" r="60%"><stop offset="0" stop-color="#e9e5f7"/><stop offset="1" stop-color="#e9e5f7" stop-opacity="0"/></radialGradient></defs>
        <rect width="1920" height="1080" fill="#f4f7fb"/><rect width="1920" height="1080" fill="url(#a)"/><rect width="1920" height="1080" fill="url(#b)"/></svg>`;
  return "image/png;base64," + (await sharp(Buffer.from(svg)).png().toBuffer()).toString("base64");
}

// Screenshots live in img/ (copied from capture_shots.js output). crop() cuts a region, given as fractions of the image,
// into img/_crop/ and returns its path and aspect ratio; a missing screenshot fails the build.
const IMG = path.join(__dirname, "..", "img");
async function crop(name, box = { left: 0, top: 0, width: 1, height: 1 }, o = {}) {
  const src = [".jpg", ".png"].map((e) => path.join(IMG, name + e)).find((p) => fs.existsSync(p));
  if (!src) throw new Error(`Missing screenshot ${name} in ${IMG}: run capture_shots.js and copy it`);
  const meta = await sharp(src).metadata();
  const r = {
    left: Math.round(box.left * meta.width), top: Math.round(box.top * meta.height),
    width: Math.round(box.width * meta.width), height: Math.round(box.height * meta.height),
  };
  r.width = Math.min(r.width, meta.width - r.left);
  r.height = Math.min(r.height, meta.height - r.top);
  const maxW = o.maxW || 2400;
  const key = crypto.createHash("sha1").update(`${name}|${JSON.stringify(r)}|${maxW}|${fs.statSync(src).mtimeMs}`).digest("hex").slice(0, 10);
  const dir = process.env.AC_CROP_DIR || path.join(require("os").tmpdir(), "ac-deck-crop");
  fs.mkdirSync(dir, { recursive: true });
  const out = path.join(dir, `${name}-${key}.jpg`);
  if (!fs.existsSync(out)) {
    let img = sharp(src).extract(r);
    if (r.width > maxW) img = img.resize({ width: maxW });
    await img.jpeg({ quality: 90, chromaSubsampling: "4:4:4" }).toFile(out);
  }
  return { path: out, aspect: r.width / r.height, name };
}

function helpers(pres, opts = {}) {
  const S = pres.shapes;
  const FOOT = opts.foot || "Trusted agentic commerce on Microsoft Foundry  ·  Reference solution, sandbox PoC";
  const shadow = () => ({ type: "outer", color: "1B2A41", opacity: 0.10, blur: 10, offset: 2, angle: 90 });
  // Product names never split across lines.
  const nb = (t) => t.replace(/Microsoft (Foundry|Entra|Agent Framework|Decision-1)/g, (m) => m.replace(/ /g, "\u00A0"))
    .replace(/Decision-1/g, "Decision\u20111").replace(/Azure (Cosmos DB|Key Vault|Container Apps|Monitor)/g, (m) => m.replace(/ /g, "\u00A0"))
    .replace(/Application Insights/g, "Application\u00A0Insights").replace(/GPT-5\.4/g, "GPT\u20115.4");
  const keep = (t) => (typeof t === "string" ? nb(t) : t.map((r) => Object.assign({}, r, { text: nb(r.text) })));

  function text(s, t, o) {
    s.addText(keep(t), Object.assign({ fontFace: FONT, fontSize: 12, color: C.text, margin: 0, valign: "top" }, o));
  }
  function eyebrow(s, t, x, y, w, color) {
    s.addText(t.toUpperCase(), { x, y, w, h: 0.26, fontFace: SEMI, fontSize: 9.5, charSpacing: 2.2, color: color || C.steelDeep, margin: 0, valign: "middle" });
  }
  function pillWidth(t, fs, caps) {
    const n = t.length;
    return caps ? n * (0.0092 * fs + 0.0167) + 0.36 : n * 0.0078 * fs + 0.36;
  }
  function pill(s, t, x, y, tone, o = {}) {
    const tn = TONES[tone] || TONES.neutral;
    const fs = o.fontSize || 9.5, caps = !!o.caps, h = o.h || 0.3;
    const str = caps ? t.toUpperCase() : t;
    const w = o.w || pillWidth(str, fs, caps);
    s.addText(keep(str), {
      shape: S.ROUNDED_RECTANGLE, rectRadius: h / 2, x, y, w, h,
      fill: { color: o.fill || tn.tint }, line: { color: o.line || tn.accent, width: o.lineW || 0.75 },
      fontFace: o.mono ? MONO : SEMI, fontSize: fs, color: o.color || tn.deep, align: "center", valign: "middle", margin: 0, charSpacing: caps ? 1.2 : 0,
    });
    return w;
  }
  function card(s, x, y, w, h, o = {}) {
    s.addShape(S.ROUNDED_RECTANGLE, {
      x, y, w, h, rectRadius: o.radius == null ? 0.12 : o.radius, fill: { color: o.fill || C.surface },
      line: { color: o.line || C.border, width: o.lineW || 0.75 }, shadow: o.flat ? undefined : shadow(),
    });
  }
  function iconCircle(s, data, x, y, d, tone, o = {}) {
    const tn = TONES[tone] || TONES.neutral;
    s.addShape(S.OVAL, { x, y, w: d, h: d, fill: { color: o.fill || tn.tint }, line: o.ring ? { color: tn.accent, width: 1 } : undefined });
    const p = d * (o.scale || 0.52);
    s.addImage({ data, x: x + (d - p) / 2, y: y + (d - p) / 2, w: p, h: p });
  }
  function line(s, x1, y1, x2, y2, color, o = {}) {
    s.addShape(S.LINE, {
      x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.max(0.001, Math.abs(x2 - x1)), h: Math.max(0.001, Math.abs(y2 - y1)),
      flipH: x2 < x1, flipV: y2 < y1,
      line: { color: color || C.faint, width: o.width || 1.5, dashType: o.dash, endArrowType: o.arrow === false ? undefined : (o.arrow || "triangle"), beginArrowType: o.begin },
    });
  }
  function footer(s, num, source, dark) {
    const color = dark ? C.nightMuted : C.faint;
    text(s, FOOT, { x: MX, y: 7.1, w: 6.6, h: 0.24, fontSize: 8.5, color, valign: "middle" });
    if (source) text(s, source, { x: MX + 6.8, y: 7.1, w: W - MX - 0.5 - (MX + 6.8), h: 0.24, fontSize: 8, color, align: "right", valign: "middle" });
    if (num) text(s, String(num), { x: W - MX - 0.35, y: 7.1, w: 0.35, h: 0.24, fontSize: 9, color, fontFace: SEMI, align: "right", valign: "middle" });
  }
  // A content slide: light backdrop, eyebrow, title, optional lede, footer and speaker notes.
  function base(s, o) {
    s.background = { data: opts.light };
    if (o.eyebrow) eyebrow(s, o.eyebrow, MX, 0.42, CW, TONES[o.tone || "steel"].deep);
    text(s, o.title, { x: MX, y: 0.68, w: o.titleW || CW, h: 0.72, fontFace: SEMI, fontSize: o.titleSize || 30, color: C.ink, valign: "middle", fit: "shrink" });
    if (o.lede) text(s, o.lede, { x: MX, y: 1.42, w: o.ledeW || CW * 0.86, h: 0.6, fontSize: 14.5, color: C.muted });
    footer(s, o.num, o.source);
    if (o.notes) s.addNotes(o.notes);
  }
  // A screenshot (from crop()) in a rounded white frame, `w` wide at its own aspect ratio, or fitted into `h`.
  function shot(s, img, x, y, w, o = {}) {
    let ww = w, hh = w / img.aspect;
    if (o.h && hh > o.h) { hh = o.h; ww = hh * img.aspect; }
    const xx = o.center ? x + (w - ww) / 2 : x;
    const pad = o.pad == null ? 0.06 : o.pad;
    s.addShape(S.ROUNDED_RECTANGLE, { x: xx - pad, y: y - pad, w: ww + 2 * pad, h: hh + 2 * pad, rectRadius: 0.08, fill: { color: C.surface }, line: { color: C.border, width: 0.75 }, shadow: shadow() });
    s.addImage({ path: img.path, x: xx, y, w: ww, h: hh, altText: o.alt || "A screenshot of the deployed sandbox app" });
    if (o.caption) text(s, o.caption, { x: xx, y: y + hh + pad + 0.06, w: ww, h: 0.3, fontSize: 10, color: C.muted, align: o.align || "left" });
    return { x: xx, y, w: ww, h: hh };
  }
  function marker(s, n, x, y, tone) {
    s.addText(String(n), {
      shape: S.OVAL, x: x - 0.17, y: y - 0.17, w: 0.34, h: 0.34, fill: { color: tone ? TONES[tone].deep : C.ink }, line: { color: C.surface, width: 1.5 },
      fontFace: SEMI, fontSize: 10.5, color: C.surface, align: "center", valign: "middle", margin: 0,
    });
  }
  // A tinted strip with an icon and one strong sentence: the slide's takeaway.
  async function takeaway(s, t, y, o = {}) {
    const hh = o.h || 0.62, tone = o.tone || "violet", x = o.x == null ? MX : o.x, w = o.w || CW;
    s.addShape(S.ROUNDED_RECTANGLE, { x, y, w, h: hh, rectRadius: 0.1, fill: { color: TONES[tone].tint }, line: { color: TONES[tone].tint, width: 0.5 } });
    s.addImage({ data: await icon(o.icon || "LuSparkles", TONES[tone].deep), x: x + 0.24, y: y + (hh - 0.3) / 2, w: 0.3, h: 0.3 });
    text(s, t, { x: x + 0.7, y, w: w - 0.9, h: hh, fontFace: SEMI, fontSize: o.fontSize || 14, color: C.ink, valign: "middle" });
  }
  // An icon tile: icon circle, bold title, one or two lines of description.
  async function tile(s, x, y, w, h, o) {
    card(s, x, y, w, h, { fill: o.fill, line: o.line });
    const d = o.d || 0.56;
    if (o.az) s.addImage({ data: await azure(o.az), x: x + 0.24, y: y + 0.24, w: d, h: d, altText: o.title });
    else iconCircle(s, await icon(o.icon, TONES[o.tone || "steel"].deep), x + 0.24, y + 0.24, d, o.tone || "steel");
    // A title that needs two lines gets them, and the description moves down with it.
    const ts = o.titleSize || 14.5, perLine = Math.floor((w - 0.48) / (ts * 0.0066));
    let lines = 1, run = 0;
    for (const word of o.title.split(/\s+/)) {
      const need = (run ? run + 1 : 0) + word.length;
      if (run && need > perLine) { lines++; run = word.length; } else run = need;
    }
    lines = Math.min(3, Math.max(lines, o.titleLines || 1));
    const th = 0.06 + lines * ts * 0.0185;
    text(s, o.title, { x: x + 0.24, y: y + 0.32 + d, w: w - 0.48, h: th, fontFace: SEMI, fontSize: ts, color: C.ink, valign: "top" });
    if (o.body) text(s, o.body, { x: x + 0.24, y: y + 0.4 + d + th, w: w - 0.48, h: h - 0.6 - d - th, fontSize: o.bodySize || 11.5, color: C.muted, valign: "top" });
  }
  return { S, shadow, text, eyebrow, pill, pillWidth, card, iconCircle, line, footer, base, shot, marker, takeaway, tile, nb };
}

module.exports = { C, TONES, FONT, SEMI, LIGHT, MONO, W, H, MX, CW, icon, azure, backdrop, crop, helpers, IMG };
