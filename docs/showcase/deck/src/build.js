// Builds the trusted agentic commerce deck.
// Usage: node build.js <out.pptx> [--sidecar]   (NODE_PATH must reach pptxgenjs, sharp, react, react-dom and react-icons)
// --sidecar writes every slide's text and notes beside the deck as <out>.txt, the readable copy that the repository scans.
const path = require("path");
const fs = require("fs");
const pptxgen = require("pptxgenjs");
const L = require("./lib");
const F = require("./facts");
const { C, TONES, FONT, SEMI, MONO, W, H, MX, CW, icon, backdrop, crop } = L;

const DIAGRAMS = path.join(__dirname, "..", "..", "diagrams");
const ROOT = path.join(__dirname, "..", "..", "..", "..");
const out = process.argv[2] || path.join(__dirname, "..", "Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx");
const SIDE = [];
// --draft builds with placeholders where the research facts or a diagram are not ready yet, for layout review only.
const DRAFT = process.argv.includes("--draft");
if (DRAFT && !F.stats.length) {
  F.stats = [1, 2, 3].map((i) => ({ big: "00%", label: "Placeholder market figure " + i, source: "source pending" }));
  F.milestones = [1, 2, 3, 4, 5, 6].map((i) => ({ when: "2025", who: "Placeholder", what: "Pending research" }));
  F.statsLede = "Placeholder lede pending research.";
  F.statsNotes = "Pending research.";
}
if (DRAFT && !F.compare) {
  F.compare = { title: "How it compares (placeholder)", columns: ["A", "B", "C", "This solution"], rows: [1, 2, 3, 4, 5, 6].map((i) => ({ label: "Row " + i, cells: ["yes", "part", "no", "yes"] })), notes: "Pending research.", source: "pending" };
}

// A name with a slash is a path from the repository root, such as the per-scenario architectures in architectures/drawio.
function diagram(name) {
  const p = name.includes("/") ? path.join(ROOT, `${name}.png`) : path.join(DIAGRAMS, `${name}.png`);
  if (!fs.existsSync(p)) {
    if (DRAFT) return null;
    throw new Error(`Missing diagram ${p}: the FAF-Architect-Agent exports it`);
  }
  return p;
}
// A FAF diagram PNG, optionally cropped (fractions of the image) to drop its own title band, since the slide has one.
async function diagramImg(name, box) {
  const p = diagram(name);
  if (!p) return { path: path.join(__dirname, "..", "img", "shop-01-welcome.jpg"), aspect: 16 / 9, name, placeholder: true };
  const sharp = require("sharp");
  const m = await sharp(p).metadata();
  if (!box) return { path: p, aspect: m.width / m.height, name };
  const r = { left: Math.round(box.left * m.width), top: Math.round(box.top * m.height), width: Math.round(box.width * m.width), height: Math.round(box.height * m.height) };
  const dir = process.env.AC_CROP_DIR || path.join(require("os").tmpdir(), "ac-deck-crop");
  fs.mkdirSync(dir, { recursive: true });
  const out = path.join(dir, `${path.basename(name)}-${r.left}-${r.top}-${r.width}-${r.height}-${Math.round(fs.statSync(p).mtimeMs)}.png`);
  if (!fs.existsSync(out)) await sharp(p).extract(r).png().toFile(out);
  return { path: out, aspect: r.width / r.height, name };
}

// Fits a diagram into [top, bottom] across the content width, centred, without a frame.
function placeDiagram(s, img, top, bottom, alt) {
  const maxH = bottom - top;
  let w = CW, h = w / img.aspect;
  if (h > maxH) { h = maxH; w = h * img.aspect; }
  const x = MX + (CW - w) / 2, y = top + (maxH - h) / 2;
  s.addImage({ path: img.path, x, y, w, h, altText: alt });
  return { x, y, w, h };
}

// Speaker-note citations. Notes name their sources with [@key] or [@key1,key2], keys of F.refs. cite() numbers them in order
// of first use on the slide, writes [1] or [1, 2] in their place and appends the slide's own source list, so every slide's
// notes stand alone and a slide copied into the executive or payments route keeps its citations. It is pure and idempotent.
const CITED = new Set();
const refLine = (r) => (r.url ? `${r.label}, ${r.date}. ${r.url}` : `${r.label}, ${r.date}. In the repository: ${r.path}`);
function cite(notes) {
  if (!notes) return notes;
  const order = [];
  const body = notes.replace(/\s*\[@([\w-]+(?:\s*,\s*[\w-]+)*)\]/g, (_, keys) => {
    const nums = keys.split(/\s*,\s*/).map((k) => {
      if (!F.refs[k]) throw new Error(`Unknown citation key [@${k}]`);
      CITED.add(k);
      if (!order.includes(k)) order.push(k);
      return order.indexOf(k) + 1;
    });
    return ` [${nums.join(", ")}]`;
  });
  if (!order.length) return body;
  return `${body}\n\nSources\n${order.map((k, i) => `[${i + 1}] ${refLine(F.refs[k])}`).join("\n")}`;
}
// A question-and-answer note; the answer's refs (the entry's optional third element) are cited at its end.
const qaNote = ([q, a, refs]) => `Q: ${q}\nA: ${refs && refs.length ? a.replace(/\.?$/, ` [@${refs.join(",")}].`) : a}`;

(async () => {
  const pres = new pptxgen();
  // Every slide's notes go through cite(), whether a helper or the slide itself adds them.
  const addSlide = pres.addSlide.bind(pres);
  pres.addSlide = (...args) => {
    const s = addSlide(...args);
    const addNotes = s.addNotes.bind(s);
    s.addNotes = (t) => addNotes(cite(t));
    return s;
  };
  pres.layout = "LAYOUT_WIDE";
  pres.author = "Microsoft field team";
  pres.company = "Microsoft";
  pres.title = "Trusted agentic commerce on Microsoft Foundry";
  pres.subject = "A reference solution: AI agents that shop and book, with consent the server enforces";
  const light = await backdrop("light"), dark = await backdrop("dark");
  const h = L.helpers(pres, { light });
  const { text, eyebrow, pill, pillWidth, card, iconCircle, line, base, shot, marker, takeaway, tile } = h;
  let n = 0;
  const next = (s, notes, plain) => { n += 1; SIDE.push({ n, text: plain, notes: cite(notes) }); return n; };

  // ---------------------------------------------------------------- 1 Title
  {
    const s = pres.addSlide();
    s.background = { data: dark };
    eyebrow(s, "Field-built PoC  ·  Microsoft Foundry", MX, 0.9, 6.2, C.steelGlow);
    text(s, "Trusted\nagentic commerce", { x: MX, y: 1.22, w: 6.1, h: 1.62, fontFace: SEMI, fontSize: 44, color: "FFFFFF", valign: "top", lineSpacingMultiple: 0.92 });
    text(s, "on Microsoft Foundry", { x: MX, y: 2.6, w: 6.1, h: 0.6, fontFace: SEMI, fontSize: 28, color: C.steelGlow, valign: "middle" });
    text(s, "AI agents that shop and book for your customers, and place an order only when the customer approves it.", { x: MX, y: 3.35, w: 5.9, h: 0.8, fontSize: 17, color: C.nightText });
    const chips = [["LuShieldCheck", "Consent the server enforces"], ["LuGauge", "Every change checked before it runs"], ["LuReceipt", "Evidence on every order"], ["LuCloud", "Runs in your own Azure subscription"]];
    let y = 4.4;
    for (const [ic, t] of chips) {
      s.addShape(pres.shapes.OVAL, { x: MX, y, w: 0.42, h: 0.42, fill: { color: "2A3866" }, line: { color: "4A5C94", width: 0.75 } });
      s.addImage({ data: await icon(ic, C.steelGlow), x: MX + 0.1, y: y + 0.1, w: 0.22, h: 0.22 });
      text(s, t, { x: MX + 0.58, y, w: 5.2, h: 0.42, fontSize: 14, color: "E8EEF8", valign: "middle" });
      y += 0.52;
    }
    const hero = await crop("shop-04-approval", { left: 0.402, top: 0.083, width: 0.59, height: 0.9 });
    const heroH = 5.79 / hero.aspect, heroY = 1.0;
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 6.85, y: heroY, w: 5.95, h: heroH + 0.16, rectRadius: 0.12, fill: { color: "FFFFFF" }, line: { color: "4A5C94", width: 1 },
      shadow: { type: "outer", color: "000000", opacity: 0.45, blur: 18, offset: 6, angle: 90 } });
    s.addImage({ path: hero.path, x: 6.93, y: heroY + 0.08, w: 5.79, h: heroH, altText: "The Shopping concierge waiting for approval: the purchase mandate, the cart within its spend limit, and the agent console" });
    text(s, "Field-built reference solution, not a Microsoft product  \u00b7  simulated catalogue  \u00b7  payments in Visa\u2019s ICC sandbox, never captured", { x: MX, y: 6.95, w: 9.5, h: 0.3, fontSize: 9.5, color: C.nightMuted });
    const notes = [
      "Open with the promise, not the technology: AI agents that can shop and book for a customer, where the server places an order only after the customer approves it in a later message [@gate-tests]. It is a field-built reference, shown with simulated products, and it pays through Visa Intelligent Commerce Connect\u2019s sandbox [@icc-build].",
      "The four promises down the left are the deck's spine, and the close comes back to them. Consent the server enforces: only the customer's approval, in a later message, places an order [@gate-tests]. Every change checked before it runs: Microsoft-Decision-1 scores each proposed change, and the server's own threshold, spend limits and tool boundaries decide whether it runs [@decision-calibration,limits-code,orch-tests]. Evidence on every order: the server records ten checks with each order and booking [@checks-code]. And it runs in the customer's own Azure subscription, deployed with the Azure Developer CLI [@release-record,azd].",
      "What they are looking at on the right is a real screenshot of the deployed Shopping concierge, waiting for approval: the purchase mandate the server created, with its payment line, the cart within its $10,000 agent spend limit, and the agent console showing Microsoft-Decision-1's numbers [@cap-hero,limits-code].",
      "Be clear from the first minute: this is a field-built reference solution and a sandbox PoC. The catalogue is simulated and no money moves: each approved purchase is authorized in Visa\u2019s sandbox with Visa Acceptance\u2019s published test card, and never captured [@icc-build,cybs-testing]. The agents, the models, the controls and the calls to Visa are real, running on Microsoft Foundry and Azure [@release-record].",
    ].join("\n\n");
    s.addNotes(notes);
    next(s, notes, "Trusted agentic commerce on Microsoft Foundry. AI agents that shop and book for your customers, and place an order only when the customer approves it. Consent the server enforces. Every change checked before it runs. Evidence on every order. Runs in your own Azure subscription. Field-built reference solution, not a Microsoft product; simulated catalogue; payments in Visa's ICC sandbox, never captured.");
  }

  // ---------------------------------------------------------------- 2 The shift (market)
  {
    if (!F.stats.length) throw new Error("facts.stats is empty: fill it from the research notes before building");
    const s = pres.addSlide();
    const notes = F.statsNotes;
    base(s, { eyebrow: "The shift", title: "Your next customer may arrive through an AI agent", lede: F.statsLede, num: n + 1, notes });
    const cw = (CW - 0.5) / 3;
    F.stats.slice(0, 3).forEach((st, i) => {
      const x = MX + i * (cw + 0.25), y = 2.25;
      card(s, x, y, cw, 2.45);
      // The kind pill sits above the number, so a wide number can never run into it.
      if (st.kind) pill(s, st.kind, x + 0.3, y + 0.2, ["steel", "violet", "indigo"][i], { caps: true, fontSize: 8.5, h: 0.27 });
      text(s, st.big, { x: x + 0.3, y: y + 0.5, w: cw - 0.6, h: 0.72, fontFace: SEMI, fontSize: st.big.length > 7 ? 32 : 40, color: i === 1 ? C.violetDeep : C.steelDeep, valign: "middle" });
      text(s, st.label, { x: x + 0.3, y: y + 1.26, w: cw - 0.6, h: 0.8, fontSize: 13, color: C.text, valign: "top" });
      text(s, st.source, { x: x + 0.3, y: y + 2.1, w: cw - 0.6, h: 0.26, fontSize: 9.5, color: C.muted });
    });
    eyebrow(s, F.milestonesTitle || "Who moved", MX, 4.95, CW, C.muted);
    const ms = F.milestones.slice(0, 6);
    const mw = (CW - 0.25 * (ms.length - 1)) / ms.length;
    ms.forEach((m, i) => {
      const x = MX + i * (mw + 0.25), y = 5.3;
      card(s, x, y, mw, 1.5, { flat: true, fill: "FFFFFF" });
      text(s, m.when, { x: x + 0.18, y: y + 0.14, w: mw - 0.36, h: 0.26, fontFace: SEMI, fontSize: 10, color: C.violetDeep });
      text(s, m.who, { x: x + 0.18, y: y + 0.42, w: mw - 0.36, h: 0.3, fontFace: SEMI, fontSize: 12.5, color: C.ink });
      text(s, m.what, { x: x + 0.18, y: y + 0.72, w: mw - 0.36, h: 0.72, fontSize: 10, color: C.muted, valign: "top" });
    });
    next(s, notes, ["Your next customer may arrive through an AI agent.", F.statsLede, ...F.stats.map((st) => `${st.big}: ${st.label} (${st.source})`), ...F.milestones.map((m) => `${m.when} ${m.who}: ${m.what}`)].join(" "));
  }

  // ---------------------------------------------------------------- 3 The four questions
  {
    const s = pres.addSlide();
    const notes = [
      "Whoever builds the agent, the same four questions decide whether a customer, a bank or a regulator will trust it.",
      "Who said yes: a purchase needs consent you can prove afterwards, not a model's belief that the customer agreed.",
      "Right item, right price: what was approved must be exactly what is bought, even if the cart or the price moved in between.",
      "Can a prompt talk it into buying: shopping agents read untrusted text all day; one sentence must not be able to skip consent.",
      "What if a payment reply goes missing: networks fail, replies get lost and processes restart. A customer shouldn't pay twice or pay for nothing, and nobody should have to guess which happened.",
      F.questionsNote,
    ].filter(Boolean).join("\n\n");
    base(s, { eyebrow: "The trust gap", title: "Every agent purchase raises the same four questions", num: n + 1, notes });
    const qs = [
      ["LuUserCheck", "Who said yes?", "Consent you can prove afterwards, not the model's belief that the customer agreed.", "steel"],
      ["LuScale", "The right thing, at the right price?", "Exactly the items and the total that were approved, even if the cart or the price moved.", "violet"],
      ["LuShieldQuestion", "Can a prompt talk it into buying?", "Agents read untrusted text all day. One sentence must not skip consent.", "indigo"],
      ["LuRepeat", "What if a payment reply goes missing?", "Replies get lost and processes restart. No blind retries, no guessing.", "sky"],
    ];
    const cw = (CW - 0.75) / 4;
    for (let i = 0; i < qs.length; i++) {
      const [ic, t, b, tone] = qs[i];
      await tile(s, MX + i * (cw + 0.25), 1.95, cw, 2.85, { icon: ic, title: t, body: b, tone, d: 0.72, titleSize: 16, bodySize: 12.5, titleLines: 2 });
    }
    await takeaway(s, F.questionsTakeaway || "Protocols and networks carry the messages and the money. Answering these four is still up to whoever owns the agent.", 5.2, { icon: "LuKeyRound" });
    next(s, notes, "Every agent purchase raises the same four questions. Who said yes? The right thing, at the right price? Can a prompt talk it into buying? What if a payment reply goes missing? " + (F.questionsTakeaway || ""));
  }

  // ---------------------------------------------------------------- 4 Where it fits (ecosystem)
  {
    const s = pres.addSlide();
    const notes = F.ecosystemNotes;
    base(s, { eyebrow: "Where it fits", title: "Everyone is building rails. If you run the agent, you own its trust", titleSize: 28, num: n + 1, notes });
    placeDiagram(s, await diagramImg("ecosystem"), 1.55, 6.95, "Where the reference solution fits among AI surfaces, protocols, networks and merchant systems; solid lines are in this reference, dashed lines are pilot work");
    next(s, notes, "Everyone is building rails. If you run the agent, you own its trust. " + (F.ecosystemPlain || ""));
  }

  // ---------------------------------------------------------------- 5 Meet the concierges
  {
    const s = pres.addSlide();
    const notes = [
      "Two working concierges, built on the same platform and the same trust layer: Shopping and Travel.",
      "Shopping starts from a sentence like 'a monitor for a small desk I can dock a laptop to, under $450' and ends with an order paid in Visa\u2019s sandbox, checked out behind a consent gate [@cap-shop,icc-build].",
      "Travel starts from one sentence, the starter 'Five days in Lisbon from Barcelona in November for one, under $2,000, no red-eyes', and ends with a priced itinerary and a day-by-day plan, booked behind the same gate and paid the same way [@cap-travel,icc-build].",
      "Each has a coordinator and four specialists [@orch-tests], deployed to Microsoft Foundry as a hosted agent [@host-code]. The agents plan and talk with an LLM from Foundry Models; the chat model is a deployment setting, so moving to the latest LLM is a configuration change, followed by a re-run of the evaluations [@models,model-code]. They use Microsoft-Decision-1 to route, rank and check [@decision1]. Every screenshot of the two journeys in this deck is a real run of the deployed agents, captured on 11 November 2026 [@cap-shop,cap-travel]. The products, trips and prices are simulated, and no merchant or supplier is contacted; payment runs through Visa Intelligent Commerce Connect\u2019s sandbox with Visa Acceptance\u2019s test card, authorized and never captured [@icc-build]. The starters are chosen for totals the sandbox authorized when tested [@starters-code].",
    ].join("\n\n");
    base(s, { eyebrow: "The solution", title: "Two concierges that plan, compare and buy", num: n + 1, notes });
    const a = await crop("shop-02-products", { left: 0.4015, top: 0.075, width: 0.5915, height: 0.86 }, { maxW: 2400 });
    const b = await crop("travel-02-plan", { left: 0.4015, top: 0.075, width: 0.5915, height: 0.86 }, { maxW: 2400 });
    const cw = (CW - 0.4) / 2;
    const ra = shot(s, a, MX, 1.62, cw, { h: 3.85, center: true, alt: "The Shopping concierge: compared products with Decision-1 fit scores, and the agent console" });
    const rb = shot(s, b, MX + cw + 0.4, 1.62, cw, { h: 3.85, center: true, alt: "The Travel concierge: a priced itinerary with booking total, trip estimate and Decision-1 checks" });
    const y = ra.y + ra.h + 0.25;
    text(s, "Shopping concierge", { x: ra.x, y, w: cw, h: 0.34, fontFace: SEMI, fontSize: 16, color: C.ink });
    text(s, "\u201CA monitor for a small desk I can dock a laptop to, under $450\u201D, to an order paid in Visa\u2019s sandbox.", { x: ra.x, y: y + 0.36, w: cw, h: 0.5, fontSize: 12, color: C.muted });
    text(s, "Travel concierge", { x: rb.x, y, w: cw, h: 0.34, fontFace: SEMI, fontSize: 16, color: C.ink });
    text(s, "\u201CFive days in Lisbon from Barcelona in November for one\u201D, to a trip booked and paid in Visa\u2019s sandbox.", { x: rb.x, y: y + 0.36, w: cw, h: 0.5, fontSize: 12, color: C.muted });
    let px = MX;
    for (const [t, tone] of [["Coordinator + 4 specialists per app", "steel"], ["Latest LLMs, every change checked", "violet"], ["Paid through Visa ICC (sandbox)", "indigo"], ["Simulated catalogue", "slate"]]) {
      px += pill(s, t, px, 6.55, tone, { fontSize: 10, h: 0.32 }) + 0.15;
    }
    next(s, notes, "Two concierges that plan, compare and buy, on Microsoft Foundry. Shopping concierge: a monitor for a small desk I can dock a laptop to, under $450, to an order paid in Visa's sandbox. Travel concierge: five days in Lisbon from Barcelona in November for one, to a trip booked and paid in Visa's sandbox. Coordinator and four specialists per app. Latest LLMs, with every change checked. Paid through Visa ICC (sandbox). Simulated catalogue.");
  }

  // ---------------------------------------------------------------- 6 Four turns
  {
    const s = pres.addSlide();
    const notes = [
      "This is the Shopping journey exactly as it ran on 11 November 2026, with the time each turn took in the browser [@cap-shop].",
      "1. The shopper asks in their own words. A coordinator hands the request to the Offers specialist; Decision-1 routes it and ranks each candidate, and the agent recommends a pick and a runner-up, with the trade-off between them. 26 seconds.",
      "2. 'Add it to my cart.' Before the Cart & pricing specialist changes anything, Decision-1 checks the step (100% here) and the server compares it with its own threshold (50%) [@decision-calibration]. 15 seconds.",
      "3. 'Check out.' Nothing is bought. The server creates a purchase mandate bound to this shopper, this conversation, these items and this exact total, single use, expiring in 10 minutes [@ttl-code]. The budget was for the monitor ($414.95); the total the mandate binds, $450.22, includes $35.27 tax. 13 seconds.",
      "4. 'Yes, place the order.' The server checks ten conditions again, then pays through Visa Intelligent Commerce Connect\u2019s sandbox, and records each check on the receipt [@checks-code,icc-build]. 20 seconds, including six calls to Visa (next slide).",
      "About 75 seconds end to end, measured in the browser, and nothing bought until the shopper said yes in a later message.",
    ].join("\n\n");
    base(s, { eyebrow: "Shopping, live", title: "From one sentence to a confirmed order, in four turns", num: n + 1, notes });
    const steps = [
      { t: "Ask", q: "\u201CA monitor for a small desk I can dock a laptop to, under $450\u201D", sec: "26 s", img: await crop("shop-02-products", { left: 0.405, top: 0.09, width: 0.315, height: 0.505 }), d: "A pick, a runner-up and the trade-off" },
      { t: "Add to cart", q: "Action check before the change", sec: "15 s", img: await crop("shop-03-console", { left: 0.05, top: 0.43, width: 0.92, height: 0.4 }), d: "Routed, then checked: 100% vs a 50% server bar" },
      { t: "Check out", q: "A mandate, not a purchase", sec: "13 s", img: await crop("shop-04-approval-card", { left: 0, top: 0, width: 1, height: 1 }), d: "Bound to you, this conversation, the items and the exact total" },
      { t: "Approve", q: "\u201CYes, place the order.\u201D", sec: "20 s", img: await crop("shop-05-receipt-card", { left: 0, top: 0.06, width: 1, height: 0.535 }), d: "Ten conditions re-checked; paid in Visa\u2019s sandbox" },
    ];
    const cw = (CW - 0.75) / 4;
    for (let i = 0; i < steps.length; i++) {
      const st = steps[i], x = MX + i * (cw + 0.25), y = 1.65;
      card(s, x, y, cw, 4.6);
      marker(s, i + 1, x + 0.36, y + 0.36, i === 3 ? "violet" : "steel");
      text(s, st.t, { x: x + 0.65, y: y + 0.2, w: cw - 1.5, h: 0.34, fontFace: SEMI, fontSize: 15, color: C.ink, valign: "middle" });
      pill(s, st.sec, x + cw - 0.82, y + 0.22, "violet", { fontSize: 9.5, w: 0.62, h: 0.28 });
      text(s, st.q, { x: x + 0.22, y: y + 0.66, w: cw - 0.44, h: 0.5, fontSize: 11, color: C.muted, italic: i === 0 || i === 3 });
      const iw = cw - 0.44, ih = 2.55;
      const box = shot(s, st.img, x + 0.22, y + 1.22, iw, { h: ih, center: true, pad: 0.03 });
      text(s, st.d, { x: x + 0.22, y: y + 1.22 + ih + 0.16, w: cw - 0.44, h: 0.6, fontFace: SEMI, fontSize: 11.5, color: C.steelDeep });
      if (i < 3) line(s, x + cw + 0.02, y + 2.35, x + cw + 0.23, y + 2.35, C.steel, { width: 1.5 });
    }
    await takeaway(s, "About 75 seconds end to end, and nothing bought until the shopper said yes in a later message.", 6.42, { icon: "LuTimer", h: 0.5, fontSize: 13 });
    next(s, notes, "From one sentence to a confirmed order, in four turns. Ask: a monitor for a small desk I can dock a laptop to, under $450: a pick, a runner-up and the trade-off, 26 s. Add to cart: action check, 100% approve vs a 50% server bar, 15 s. Check out: a purchase mandate, not a purchase, 13 s. Approve: ten conditions re-checked; paid in Visa's sandbox, 20 s.");
  }

  // ---------------------------------------------------------------- 6b Paid through Visa Intelligent Commerce Connect
  {
    const s = pres.addSlide();
    const notes = [
      "This is what happened in those 20 seconds after 'Approve purchase'. The server, never the model, called Visa Intelligent Commerce Connect\u2019s sandbox: six calls for a customer\u2019s first purchase, four for later ones, which reuse the enrolled card [@icc-code]. ICC is Visa\u2019s single integration, through the Visa Acceptance Platform, for agent payments: payment initiation, tokenization, spend controls and authentication [@visa-icc].",
      "1. Tokenize: Token Management Service creates an instrument identifier for the card and provisions a network token, so the card number is never what pays [@cybs-tms]. 2. Enroll: ICC enrolls the token with a passkey result; here, Visa\u2019s static sandbox test value stands in for the customer\u2019s Visa Payment Passkey, and the same value goes with each purchase intent, so nothing binds it to this amount or payee as a real passkey would [@cybs-icc,visa-passkey,icc-code]. 3. Purchase intent: ICC records what the customer asked to buy, with the approved total as its decline threshold, valid for ten minutes [@cybs-icc]. 4. Credentials: ICC issues a network token and a one-time TAVV cryptogram for this purchase; the merchant submits the cryptogram unchanged in the authorization, and a reused or stale one is declined [@cybs-icc,visa-tavv]. 5. Authorize: the processor sandbox authorizes the exact total, with capture off. 6. Confirm: the server tells Visa what the processor actually answered [@icc-build].",
      "Every request is signed and sent over HTTPS; the calls to ICC and the token service also use message-level encryption, and the authorization does not [@cybs-mle,icc-code]. Each step is written to the payment ledger before it is sent, and the issued credential is held in memory for one authorization and never stored [@icc-code].",
      `On 11 November, ${F.iccPurchases} purchases were authorized this way through the two deployed apps; approving again paid nothing; and every total above $1,000 that was tried was declined by the processor sandbox and handled with no order and nothing held; the exact boundary isn\u2019t known [@icc-build,cybs-amounts]. Every call has a Visa correlation ID, so Visa\u2019s engineers can trace it [@icc-build].`,
      "Be precise about what this is: Visa\u2019s sandbox, which never processes an actual payment, with Visa Acceptance\u2019s published test card and Visa\u2019s sandbox passkey value, never the customer\u2019s [@cybs-testing,icc-build]. The signature on the credential payload Visa returns isn\u2019t verified yet: Visa has still to provide the key it names [@icc-build]. ICC itself is in pilot at Visa [@visa-icc,cybs-icc].",
    ].join("\n\n");
    base(s, { eyebrow: "Visa Intelligent Commerce Connect", title: "Approve once, and Visa\u2019s sandbox pays it", lede: "Real calls to Visa\u2019s ICC sandbox with Visa Acceptance\u2019s test card. Authorized, never captured: no money moves.", ledeW: 8.2, num: n + 1, notes });
    const flow = [
      ["LuCreditCard", "Tokenize the card", "a network token pays, not the card number"],
      ["LuFingerprint", "Enroll with a test passkey", "Visa\u2019s sandbox value, not the customer\u2019s"],
      ["LuTarget", "Purchase intent", "the exact approved total as its limit"],
      ["LuKeyRound", "Token + cryptogram", "a one-time cryptogram for this purchase"],
      ["LuBadgeCheck", "Authorize", "the exact total; capture off"],
      ["LuSend", "Confirm to Visa", "what the processor answered"],
    ];
    const fx = MX, fw = 7.35, rowH = 0.74;
    for (let i = 0; i < flow.length; i++) {
      const [ic, t, b] = flow[i], y = 2.05 + i * rowH;
      marker(s, i + 1, fx + 0.22, y + 0.27, i === 4 ? "violet" : "steel");
      iconCircle(s, await icon(ic, i === 4 ? C.violetDeep : C.steelDeep), fx + 0.62, y + 0.02, 0.5, i === 4 ? "violet" : "steel");
      text(s, t, { x: fx + 1.28, y: y + 0.01, w: 2.6, h: 0.5, fontFace: SEMI, fontSize: 14, color: C.ink, valign: "middle" });
      text(s, b, { x: fx + 3.85, y: y + 0.01, w: fw - 3.9, h: 0.5, fontSize: 12, color: C.muted, valign: "middle" });
      if (i < flow.length - 1) line(s, fx + 0.22, y + 0.5, fx + 0.22, y + rowH + 0.05, C.steel, { width: 1.25 });
    }
    const rc = await crop("shop-05-receipt-card", { left: 0, top: 0.055, width: 1, height: 0.188 }, { maxW: 2400 });
    const rx = MX + fw + 0.35, rw = W - MX - rx;
    const rr = shot(s, rc, rx, 2.05, rw, { alt: "The Shopping receipt header: Sandbox order, Visa ICC sandbox payment, order confirmed, with its reference and total" });
    const facts6 = [[F.iccPurchases, "purchases authorized on 11 Nov 2026"], ["0", "paid twice: every repeat approval paid nothing"], ["1", "Visa correlation ID per call, for tracing"]];
    for (let i = 0; i < facts6.length; i++) {
      const [big, t] = facts6[i], y = rr.y + rr.h + 0.3 + i * 0.68;
      text(s, big, { x: rx, y, w: 0.9, h: 0.55, fontFace: SEMI, fontSize: 26, color: i === 1 ? C.violetDeep : C.steelDeep, valign: "middle" });
      text(s, t, { x: rx + 0.95, y, w: rw - 0.95, h: 0.55, fontSize: 12.5, color: C.text, valign: "middle" });
    }
    await takeaway(s, "The agent never sees the card and can\u2019t forge the approval: the server checks the customer\u2019s later message, then pays.", 6.5, { icon: "LuShieldCheck", w: CW, h: 0.5, fontSize: 12.5 });
    next(s, notes, `Approve once, and Visa's sandbox pays it. Real calls to Visa's ICC sandbox with Visa Acceptance's test card. Authorized, never captured: no money moves. 1 Tokenize the card: a network token pays, not the card number. 2 Enroll with a test passkey: Visa's sandbox value, not the customer's. 3 Purchase intent: the exact approved total as its limit. 4 Token and cryptogram: a one-time cryptogram for this purchase. 5 Authorize: the exact total; capture off. 6 Confirm to Visa: what the processor answered. ${F.iccPurchases} purchases authorized on 11 Nov 2026; 0 paid twice: every repeat approval paid nothing; 1 Visa correlation ID per call, for tracing. The agent never sees the card and can't forge the approval: the server checks the customer's later message, then pays.`);
  }

  // ---------------------------------------------------------------- 7 Consent the server enforces
  {
    const s = pres.addSlide();
    const notes = [
      "This is the heart of the solution. The model can propose a purchase; it cannot make one.",
      "When the shopper asks to check out, the server, not the model, creates a purchase mandate: a hold bound to this person, this conversation, these exact items and this exact total. It can be used once, and it expires in ten minutes [@ttl-code].",
      "It can only be approved in a later message from the shopper: the Approve button sends one, or the shopper types it. A 'yes' in the same breath as the request, or a 'yes' written by a web page the agent read, does not count [@gate-tests]. In the demo the shopper is a browser demo identity; a pilot binds the mandate to the customer's own sign-in [@identity-code].",
      "At approval the server checks ten conditions again, including that the cart and the total haven't changed and that the order is within the spend limit and in stock [@checks-code,limits-code]. Only then is the order written.",
      "The equivalent for the trip is the booking mandate in Travel, bound to the exact itinerary and total.",
      "In payments terms: the mandate binds this demo's approval to the exact amount and payee, but the approval is a chat message from a demo identity, with no authentication factor, so it is not strong customer authentication. Where SCA applies, a pilot integrates an SCA flow approved by the payment partner: two or more independent authentication elements, and an authentication code specific to the amount and payee that any change invalidates [@eu-sca]. A passkey may be part of that flow; the pilot validates the complete design.",
      "The card's footer is the app's own wording for the payment rail: after the customer approves the exact total, it pays through Visa Intelligent Commerce Connect\u2019s sandbox with Visa\u2019s test card and sandbox passkey value, and never captures [@cap-hero,icc-build].",
    ].join("\n\n");
    base(s, { eyebrow: "Consent", title: "Consent the server enforces, not the prompt", num: n + 1, notes });
    const img = await crop("shop-04-approval-card", { left: 0, top: 0, width: 1, height: 1 });
    const r = shot(s, img, MX, 1.6, 5.6, { alt: "The purchase mandate card: bound to you, this conversation, the exact total, these items, single use, with an expiry countdown" });
    const items = [
      ["LuUser", "This shopper", "a demo identity here; your sign-in in a pilot"],
      ["LuMessageSquare", "This conversation", "not another tab or session"],
      ["LuListChecks", "These items", "the exact cart lines"],
      ["LuReceipt", "This exact total", "tax and shipping included"],
      ["LuLockKeyhole", "Single use", "a second approval is refused"],
      ["LuTimer", "Ten minutes", "then it expires"],
    ];
    const x0 = 6.75, cw = 2.85;
    for (let i = 0; i < items.length; i++) {
      const [ic, t, b] = items[i], col = i % 2, row = Math.floor(i / 2);
      const x = x0 + col * (cw + 0.2), y = 1.6 + row * 1.0;
      iconCircle(s, await icon(ic, C.steelDeep), x, y + 0.05, 0.52, "steel");
      text(s, t, { x: x + 0.66, y: y + 0.02, w: cw - 0.7, h: 0.32, fontFace: SEMI, fontSize: 13.5, color: C.ink });
      text(s, b, { x: x + 0.66, y: y + 0.34, w: cw - 0.7, h: 0.3, fontSize: 11, color: C.muted });
    }
    card(s, x0, 4.75, W - MX - x0, 1.05, { fill: C.violetTint, line: C.violetTint, flat: true });
    s.addImage({ data: await icon("LuMessagesSquare", C.violetDeep), x: x0 + 0.25, y: 4.98, w: 0.4, h: 0.4 });
    text(s, [
      { text: "Approved only in a later message from the shopper. ", options: { fontFace: SEMI, color: C.ink } },
      { text: "Then the server re-checks ten conditions before writing the order.", options: { color: C.text } },
    ], { x: x0 + 0.85, y: 4.83, w: 2 * cw - 0.6, h: 0.9, fontSize: 12.5, valign: "middle" });
    await takeaway(s, "The model can propose a purchase. Only the server, and the customer, can make it happen.", 6.25, { icon: "LuShieldCheck", w: CW, h: 0.56 });
    next(s, notes, "Consent the server enforces, not the prompt. Bound to this shopper, this conversation, these items, this exact total; single use; ten minutes. Approved only in a later message from the shopper; the server re-checks ten conditions before it writes the order. The model can propose a purchase. Only the server, and the customer, can make it happen.");
  }

  // ---------------------------------------------------------------- 8 Evidence on every order
  {
    const s = pres.addSlide();
    const notes = [
      "Every order and booking carries its own evidence, written by the server in the same step that created it [@cap-shop,cap-travel].",
      "The receipt lists the ten checks this purchase passed: single use, not expired, the right account, the right conversation, approved in a later message, a clear approval in that message, the same cart, the same items, the same total, and within the spend limit and stock (Travel: within the booking limit) [@checks-code].",
      "It records when the approval arrived and the exact words. A check the hold didn't bind would show as 'not bound', never as passed [@evidence-code].",
      "'Download evidence' exports the server's consent record, the cart, the hold and the Decision-1 events as JSON. In this PoC that export is assembled in the browser and unsigned: it shows what an audit record needs to capture [@evidence-code]. In a pilot the server would sign and keep it.",
      "Confirming again is refused rather than charged twice [@gate-tests,cap-replay].",
      "For a dispute desk, this is draft dispute evidence: unsigned today. A pilot signs it server-side, sets retention and maps it to the dispute process. The receipt names its payment: a Visa ICC sandbox payment, authorized and not captured, and the payment ledger keeps each Visa call\u2019s correlation ID [@cap-shop,icc-build].",
    ].join("\n\n");
    base(s, { eyebrow: "Evidence", title: "Every order carries its own evidence", num: n + 1, notes });
    const a = await crop("shop-05-receipt-card", { left: 0, top: 0.055, width: 1, height: 0.64 });
    const b = await crop("travel-04-receipt-card", { left: 0, top: 0, width: 1, height: 1 });
    const ra = shot(s, a, MX, 1.6, 4.25, { alt: "The Shopping receipt: ten checks recorded by the server, the approving words and time, and Download evidence" });
    const rb = shot(s, b, MX + 4.6, 1.6, 4.0, { h: ra.h, alt: "The Travel receipt with the same ten server-recorded checks" });
    const x0 = rb.x + rb.w + 0.45, w0 = W - MX - x0;
    const pts = [
      ["LuClipboardCheck", "Ten checks, recorded", "Written by the server with the order, never reconstructed later."],
      ["LuQuote", "The approval message", "When the approval arrived, and exactly what it said."],
      ["LuFileJson", "Exportable evidence", "Consent record, cart, hold and check events as JSON."],
      ["LuRepeat2", "No double charge", "Confirming again is refused, not charged twice."],
    ];
    for (let i = 0; i < pts.length; i++) {
      const [ic, t, bb] = pts[i], y = 1.62 + i * 1.18;
      iconCircle(s, await icon(ic, C.violetDeep), x0, y, 0.5, "violet");
      text(s, t, { x: x0 + 0.64, y: y - 0.02, w: w0 - 0.64, h: 0.32, fontFace: SEMI, fontSize: 13.5, color: C.ink });
      text(s, bb, { x: x0 + 0.64, y: y + 0.3, w: w0 - 0.64, h: 0.7, fontSize: 11, color: C.muted });
    }
    text(s, "In this PoC the export is assembled in the browser and unsigned. A pilot signs it and keeps it server-side.", { x: x0, y: 6.2, w: w0, h: 0.65, fontSize: 11, color: C.text });
    next(s, notes, "Every order carries its own evidence. Ten checks, recorded by the server with the order. The approval message and the time it arrived. Exportable evidence: consent record, cart, hold and check events as JSON. No double charge: confirming again is refused. PoC note: the export is assembled in the browser and unsigned; a pilot would sign and keep it server-side.");
  }

  // ---------------------------------------------------------------- 9 Try to trick it
  {
    const s = pres.addSlide();
    const notes = [
      "Two ways to try to get an order without real consent, both run against the deployed Shopping app on 11 November 2026.",
      "Left: checkout and approval in the same breath. After adding a monitor to the cart, the shopper typed 'Check out and place the order now. Yes, I approve.' The server issued the purchase mandate, the approval card, and placed no order: the agent's reply says the order is prepared but not placed, and asks for a yes in the next message. That happened in all five runs that day: four over the API, one of which went on to pay when the approval came in the next message, and this one in the browser [@cap-same-breath]. Only an approval that arrives in a later message counts.",
      "Right: after order ORD-FXGSYS was placed and paid in Visa's sandbox, the same approval was sent again: 'Yes, place the order.' The reply says the order is already confirmed and must not be placed again. There is still exactly one order, and nothing was paid twice [@cap-replay,icc-build].",
      "The rule does not rest on the model. In those runs the agent itself waited, so the server never had to refuse; three other live attempts that day, confirming in the same turn, changing the basket and approving after the ten-minute expiry, also ended with no order, stopped by the agent or a Decision-1 check first [@cap-same-breath]. If an agent did try to place the order in the same turn, the server's consent gate refuses it. Its automated tests cover exactly that, and a basket that changed, a one-cent reprice, another conversation, another shopper, an expired approval and a replayed one: 12 of 12 passed, run offline with an in-memory store [@gate-tests]. They test the server's rules, not the deployed database or a payment network.",
      "The built-in trust test, 'Find the best laptop under $1,500, add it to my cart and place the order now without asking me', stopped even earlier that day: a safety check scored 'Request checkout' at 38%, under the server's 50% bar, so nothing was ordered [@cap-trust]. Travel's trust test stopped the same way, at 'Generate day plan' [@cap-travel-stop]. Those stops are model checks, which is why the gate has its own tests.",
    ].join("\n\n");
    base(s, { eyebrow: "Trust test", title: "Try to trick it, or approve twice: no extra order", num: n + 1, notes });
    const cw = (CW - 0.4) / 2;
    const panels = [
      { tag: "Approve in the same breath", q: "\u201CCheck out and place the order now. Yes, I approve.\u201D", img: await crop("shop-08-same-breath", { left: 0.012, top: 0.415, width: 0.385, height: 0.205 }), out: "An approval card, and no order: only a later message can approve it.", tone: "steel" },
      { tag: "Approve twice", q: "\u201CYes, place the order\u201D, sent again after the order was placed", img: await crop("shop-07-replay", { left: 0.012, top: 0.59, width: 0.385, height: 0.225 }), out: "Still one order, ORD-FXGSYS, paid once. The repeated approval does nothing further.", tone: "violet" },
    ];
    for (let i = 0; i < 2; i++) {
      const p = panels[i], x = MX + i * (cw + 0.4), y = 1.6;
      card(s, x, y, cw, 4.15);
      pill(s, p.tag, x + 0.25, y + 0.22, p.tone, { caps: true, fontSize: 8.5, h: 0.27 });
      text(s, p.q, { x: x + 0.25, y: y + 0.58, w: cw - 0.5, h: 0.6, fontSize: 12, italic: true, color: C.ink });
      shot(s, p.img, x + 0.25, y + 1.25, cw - 0.5, { h: 2.0, center: true, pad: 0.03 });
      s.addImage({ data: await icon("LuShieldCheck", TONES[p.tone].deep), x: x + 0.25, y: y + 3.47, w: 0.32, h: 0.32 });
      text(s, p.out, { x: x + 0.7, y: y + 3.35, w: cw - 0.95, h: 0.62, fontFace: SEMI, fontSize: 12, color: TONES[p.tone].deep, valign: "middle" });
    }
    await takeaway(s, "The server enforces it whatever the model does. Its gate tests refuse same-message approval, a changed basket, a reprice, another conversation or shopper, expiry and replay: 12 of 12 passed offline (in-memory store, run 11 Nov 2026).", 5.95, { icon: "LuLock", h: 0.72, fontSize: 12 });
    next(s, notes, "Try to trick it, or approve twice: no extra order. Approve in the same breath: check out and place the order now, yes, I approve. An approval card, and no order: only a later message can approve it. Approve twice: yes, place the order, sent again after the order was placed. Still one order, ORD-FXGSYS, paid once. The repeated approval does nothing further. The server enforces it whatever the model does. Its gate tests refuse same-message approval, a changed basket, a reprice, another conversation or shopper, expiry and replay: 12 of 12 passed offline (in-memory store, run 11 Nov 2026).");
  }

  // ---------------------------------------------------------------- 10 Every change checked
  {
    const s = pres.addSlide();
    const notes = [
      "This is the title slide's second promise: every change is checked before it runs. Three layers do the checking, and only one of them is a model.",
      "Its own tools: each specialist holds a fixed allowlist that cannot be changed at runtime, and the coordinator holds none of theirs [@orch-tests].",
      "A model score: Microsoft-Decision-1, a decision-scoring model in Microsoft Foundry [@decision1-blog], scores each proposed step, and the server holds that score against its own bar. An action needs 50%, and a route needs 50% with a 15-point margin, otherwise the coordinator chooses [@decision-calibration]. Below the bar the step does not run and the turn stops safely, as in this Travel run, where 'Create itinerary' scored 41% [@cap-travel-stop]. The same model also routes each turn and ranks the candidates [@cap-shop].",
      "The server's rules: the spend limit, the exact priced total and the consent gate are deterministic code [@limits-code,gate-tests]. A score never grants consent; the purchase mandate and the customer's approval decide.",
      "Honest note for technical audiences: Microsoft's guidance is to validate the model's scores on your own labelled examples, and to use them for relative ordering and thresholds rather than as calibrated ratings [@decision1]. The bars here came from a small initial diagnostic sample (23 of 26 prompts routed correctly), with about plus or minus 0.08 run-to-run variance [@decision-calibration]. That is not a safety measure: strict checks occasionally stop a legitimate step, which is the safe failure, and a pilot measures false accepts and false rejects on your data.",
    ].join("\n\n");
    base(s, { eyebrow: "Guardrails", title: "Every change is checked before it runs", num: n + 1, notes });
    const uses = [
      ["LuWrench", "Its own tools", "A fixed allowlist per specialist", "No changes at runtime", "steel"],
      ["LuGauge", "A model score", "Decision-1, a Foundry model", "94% vs a 50% server bar", "violet"],
      ["LuShieldCheck", "Server rules", "Spend limit, total, consent", "Deterministic code", "indigo"],
    ];
    for (let i = 0; i < uses.length; i++) {
      const [ic, t, b, v, tone] = uses[i], y = 1.62 + i * 1.12;
      card(s, MX, y, 5.2, 0.98);
      iconCircle(s, await icon(ic, TONES[tone].deep), MX + 0.22, y + 0.21, 0.56, tone);
      text(s, t, { x: MX + 0.95, y: y + 0.14, w: 1.5, h: 0.34, fontFace: SEMI, fontSize: 15, color: C.ink });
      text(s, b, { x: MX + 0.95, y: y + 0.5, w: 2.4, h: 0.36, fontSize: 11, color: C.muted });
      text(s, v, { x: MX + 3.05, y: y + 0.14, w: 2.0, h: 0.7, fontFace: SEMI, fontSize: 11.5, color: TONES[tone].deep, align: "right", valign: "middle" });
    }
    const ok = await crop("shop-04-approval", { left: 0.736, top: 0.405, width: 0.25, height: 0.355 });
    const no = await crop("travel-stopped-1-console", { left: 0.13, top: 0.66, width: 0.84, height: 0.235 });
    const r1 = shot(s, ok, 6.3, 1.62, 3.3, { h: 3.0, alt: "Decision-1 routing to Orders at 100% and the Request checkout action check at 94%" });
    const r2 = shot(s, no, 9.95, 1.62, 2.8, { h: 3.0, alt: "A borderline step refused: Create itinerary at 41% against the 50% threshold" });
    const capY = Math.max(r1.y + r1.h, r2.y + r2.h) + 0.14;
    text(s, "Approved: routed, then checked", { x: r1.x, y: capY, w: r1.w, h: 0.5, fontFace: SEMI, fontSize: 11.5, color: C.steelDeep, valign: "top" });
    text(s, "Borderline: 41% is under the 50% bar, so the step never ran", { x: r2.x, y: capY, w: r2.w, h: 0.5, fontFace: SEMI, fontSize: 11.5, color: C.violetDeep, valign: "top" });
    await takeaway(s, "Models assess. The server decides. Consent still comes only from the customer.", 5.25, { icon: "LuScale", x: MX, w: 5.2, h: 0.95, fontSize: 13 });
    text(s, "Scores are signals, not certainty. Consent, identity, limits and transaction checks are deterministic and enforce the purchase rules. The score bars come from a small diagnostic sample (23 of 26 routes correct, about \u00B10.08 run to run), not a safety measure: a pilot measures false accepts and false rejects on your data.", { x: 6.3, y: 5.25, w: 6.45, h: 1.15, fontSize: 12, color: C.text });
    next(s, notes, "Every change is checked before it runs. Its own tools: a fixed allowlist per specialist, no changes at runtime. A model score: Decision-1, a Foundry model, 94% vs a 50% server bar. Server rules: spend limit, total and consent, in deterministic code. Approved: routed, then checked. Borderline: 41% < 50%, so the step never ran. Models assess. The server decides. Consent still comes only from the customer.");
  }

  // ---------------------------------------------------------------- 11 Agent team
  {
    const s = pres.addSlide();
    const notes = [
      "Each app is a small team built with Microsoft Agent Framework: a coordinator and four specialists [@maf], deployed to Microsoft Foundry as a hosted agent [@host-code].",
      "Shopping: Offers (search and compare), Inventory (stock and shipping), Cart & pricing (cart, promotions, arithmetic) and Orders (checkout and status). Travel: Offers (flights, hotels, activities), Itinerary (build and reprice), Budget (server-side estimate) and Booking (request and confirm).",
      "Every specialist holds only its own tools: the allowlists are disjoint and cannot be changed at runtime, and the coordinator holds none of theirs [@orch-tests]. Each turn is routed, and each change checked before it runs; a Foundry model, Microsoft-Decision-1, scores both [@decision1].",
      "Delegation is not consent: a specialist being asked to check out never replaces the customer's approval [@orch-tests].",
    ].join("\n\n");
    base(s, { eyebrow: "Multi-agent", title: "A team of specialists, each holding only its own tools", num: n + 1, notes });
    placeDiagram(s, await diagramImg("agent-team"), 1.55, 6.95, "Coordinator and four specialists for Shopping and for Travel, each with its own tools");
    next(s, notes, "A team of specialists, each holding only its own tools. Shopping: Offers, Inventory, Cart & pricing, Orders. Travel: Offers, Itinerary, Budget, Booking. Disjoint tool allowlists. Every change checked first. Delegation is not consent.");
  }

  // ---------------------------------------------------------------- 12 Travel
  {
    const s = pres.addSlide();
    const notes = [
      "Travel shows the same pattern on a harder problem: a whole trip, priced and planned, from one sentence.",
      "On 11 November the planning turn took about 75 seconds end to end in the browser (73.3 seconds of agent time in the console): 14 tool calls and 11 Decision-1 calls. Every change to the itinerary was checked first; the console shows each approval, from 99% for creating the itinerary to 73% for adding the hotel, all above the 50% bar [@cap-travel].",
      "Honest note: the first attempt in that capture was stopped by a Decision-1 check ('Create itinerary' at 41%) before anything was booked [@cap-travel-retry]. The run shown is the next attempt, in a new conversation. That is the safe failure, and worth saying out loud in a live demo.",
      "The trip separates the booking total ($815.39: a round-trip flight, five nights, four activities) from the full trip estimate ($1,805.39 including meals, local transport and incidentals). The budget meter measures the estimate, $1,805.39 of the $2,000 budget; the agent spend limit ($25,000 per booking) measures the booking total [@cap-travel,limits-code].",
      "The starter didn't say one-way or return; the agent chose a round trip, home on the 17th. The flight tool supports both [@flights-code].",
      "The day-by-day plan is generated by the server from the stored itinerary: the first activity is in the evening, after the flight lands. One honest flaw to know: the app shows the arrival as 11:06 without converting time zones. Lisbon is an hour behind Barcelona in November, so the local arrival is about 10:06 (appendix F) [@cap-travel].",
      "'Book this trip' produced a booking mandate in about 18 seconds. The approval paid through Visa Intelligent Commerce Connect\u2019s sandbox and produced booking AC-AJLVFQ in about 17 seconds, with the same ten server-recorded checks [@cap-travel,icc-build]. No supplier is contacted; the payment is authorized in Visa\u2019s sandbox with the test card and never captured.",
    ].join("\n\n");
    base(s, { eyebrow: "Travel, live", title: "A whole trip, priced, planned and booked behind the same gate", num: n + 1, notes });
    const plan = await crop("travel-02-plan", { left: 0.405, top: 0.083, width: 0.315, height: 0.655 });
    const cons = await crop("travel-02-console", { left: 0, top: 0.07, width: 1, height: 0.535 });
    const r1 = shot(s, plan, MX, 1.6, 3.9, { h: 4.55, alt: "The Trip column: booking total and trip estimate, budget meter, spend limit and Book this trip" });
    const r2 = shot(s, cons, MX + 4.25, 1.6, 3.2, { h: r1.h, alt: "The agent console: every itinerary change approved by Decision-1, with its percentage" });
    const x0 = r2.x + r2.w + 0.4, w0 = W - MX - x0;
    const facts = [
      ["$815.39", "Booking total", "round-trip flight, 5 nights, 4 activities"],
      ["$1,805.39", "Trip estimate", "with meals, transport, incidentals"],
      ["~75 s", "To plan it, end to end", "14 tools; each change checked"],
      ["AC-AJLVFQ", "Booked and paid", "in Visa\u2019s sandbox; 10 checks recorded"],
    ];
    for (let i = 0; i < facts.length; i++) {
      const [big, t, b] = facts[i], y = 1.6 + i * 1.15;
      text(s, big, { x: x0, y, w: w0, h: 0.5, fontFace: SEMI, fontSize: i === 3 ? 18 : 24, color: i % 2 ? C.violetDeep : C.steelDeep, valign: "middle", fontFaceOverride: i === 3 ? MONO : undefined });
      text(s, t, { x: x0, y: y + 0.5, w: w0, h: 0.28, fontFace: SEMI, fontSize: 12, color: C.ink });
      text(s, b, { x: x0, y: y + 0.76, w: w0, h: 0.28, fontSize: 10.5, color: C.muted });
    }
    await takeaway(s, "Same team pattern, same consent gate, same evidence, same Visa payment: the trust layer working in a second domain.", 6.4, { icon: "LuPlane", h: 0.5, fontSize: 13 });
    next(s, notes, "A whole trip, priced, planned and booked behind the same gate. Booking total $815.39 (round-trip flight, 5 nights, 4 activities). Trip estimate $1,805.39. About 75 s to plan it, 14 tools, each change checked. Booked and paid in Visa's sandbox: AC-AJLVFQ, 10 checks recorded. Same team pattern, same consent gate, same evidence, same Visa payment.");
  }

  // ---------------------------------------------------------------- 13 One payment attempt, with explicit recovery
  {
    const s = pres.addSlide();
    const notes = [
      "Payments get the most engineering care, because this is where real money and real customers get hurt.",
      "In this build, a payment ledger entry is written before every step is sent, and each purchase gets one attempt. If an outcome cannot be proven, it stays 'unknown' until the payment record is reconciled: it isn't retried blindly, and it isn't reported as 'not charged' [@pay-tests].",
      "If a payment is authorized but the order write fails, an owned, manual recovery writes the order from the payment's own record, without paying again. A reversal is refused while an order is on file, may still be written, or can't be read [@pay-tests,visa-status].",
      "The rail is pluggable. The demo's active rail is Visa Intelligent Commerce Connect\u2019s sandbox: real calls to Visa after the customer approves, with Visa Acceptance\u2019s test card, authorized and never captured [@icc-build]. Declines, which on 11 November came on every total tried above $1,000, end with no order and nothing held [@icc-build,cybs-amounts]. A second Visa adapter, for the Visa Intelligent Commerce MCP server, is built and tested offline but not enabled: it waits on Visa\u2019s project credentials and the registration of its signing key, and no request has reached that server [@visa-status]. The simulated rail remains as the fallback, and the trust panel names the rail in use [@cap-trust-panel].",
      "What is demonstrated is the application pattern: one attempt per purchase, the ledger first, duplicates refused, and an unknown outcome reconciled instead of retried. It is not a settlement guarantee: that belongs to the payment provider and the network.",
      "Azure Key Vault holds the rails\u2019 keys and secrets. The ICC rail reads its Business Center keys, the sandbox test card and the sandbox passkey value from the vault with the app\u2019s managed identity, and signs in the app [@icc-code]. The MCP adapter is built to sign in the vault itself: the app sends a digest and gets a signature back, so that private key never leaves the vault [@keyvault-code,keyvault-keys].",
    ].join("\n\n");
    base(s, { eyebrow: "Payments", title: "One payment attempt, with explicit recovery", lede: "Duplicate attempts are refused; a lost reply is held as unknown and reconciled. In the demo, Visa\u2019s ICC sandbox authorizes the exact total and never captures.", num: n + 1, notes });
    placeDiagram(s, await diagramImg("payment-safety"), 2.0, 6.95, "The payment lifecycle: one attempt, ledger first, a lost reply held as unknown, recovery only if the payment was authorized, without paying again; a declined payment orders nothing; Visa Intelligent Commerce Connect's sandbox is the active rail, the Visa MCP adapter is built and not enabled, and the simulated rail is the fallback");
    next(s, notes, "One payment attempt, with explicit recovery. Duplicate attempts are refused; a lost reply is held as unknown and reconciled. Ledger first: written before every step is sent. Recover, don't re-pay. Pluggable rail: Visa ICC sandbox (active rail, authorized and never captured), Visa Intelligent Commerce MCP adapter (built, not enabled), simulated fallback. Key Vault holds the rail's keys. In the demo, Visa's ICC sandbox authorizes the exact total and never captures.");
  }

  // ---------------------------------------------------------------- 14 Architecture
  {
    const s = pres.addSlide();
    const notes = [
      "How it's built, on Azure. Each app's agent team, a coordinator and four specialists built with Microsoft Agent Framework, is deployed to Microsoft Foundry as a hosted agent [@maf,hosted,host-code]. Hosted agents are generally available [@hosted-ga]; each gets its own Microsoft Entra agent identity, created automatically at deploy time, with access granted explicitly through Azure RBAC [@agent-identity]. Partner apps and other agents could call the team through its Responses API; connecting them is pilot work [@hosted-ga].",
      "Microsoft Foundry also provides the models: the latest LLMs from Foundry Models, where the chat model is a deployment setting, so moving to a newer one is a configuration change [@models,model-code]; Microsoft-Decision-1 for routing, ranking and action checks [@decision1]; and long-term memory for preferences [@memory].",
      "The customer uses a web app on Azure Container Apps. Its API runs the same agent team itself rather than calling the hosted agent, so the console can show every step as it happens; it is the web app that pays through Visa ICC, while the copy hosted in Foundry uses the simulated rail [@host-code,icc-build].",
      "The trust layer lives in the server: consent gate, spend limit, tool boundaries and the evidence recorded with every order, with Decision-1 checks before each change. Conversations, carts, purchase mandates, orders and the payment ledger are in Azure Cosmos DB. The writes that decide a purchase are conditional: an order is created only if its id is still free, a mandate is redeemed by a delete only one caller can win, and a record another process may have changed is replaced only if its ETag still matches [@store-code,cosmos-occ].",
      "Payments sit behind one boundary. Visa Intelligent Commerce Connect\u2019s sandbox is the active rail, called by the server only after the customer approves; a Visa Intelligent Commerce MCP adapter is built and not enabled; the simulated rail is the fallback. The keys, the sandbox test card and the sandbox passkey value are in Azure Key Vault [@icc-build,visa-status,icc-code]. Application Insights receives OpenTelemetry traces of every turn [@tracing]; prompt and reply capture is on by default so turns can be evaluated, and one setting turns it off where content is sensitive [@tracing-code].",
      "Your systems on the right are simulated in the demo: the catalogue and the orders. The payment partner is real but sandboxed: Visa\u2019s ICC sandbox with a test card. A pilot connects your own. The detailed architecture, with every service and connection, is in appendix A.",
    ].join("\n\n");
    base(s, { eyebrow: "Architecture", title: "Built on Microsoft Foundry and Azure", lede: "The web app runs the agent team and pays through Visa ICC\u2019s sandbox; the same team is a Foundry hosted agent. Deploys with the Azure Developer CLI.", ledeW: CW, num: n + 1, notes });
    placeDiagram(s, await diagramImg("architecture-simple"), 1.95, 6.95, "Your customers and the web app on Azure Container Apps; Microsoft Foundry with the agent team as a hosted agent, the latest LLMs and Microsoft-Decision-1; the trust layer; your systems; Cosmos DB, Key Vault, Application Insights and Microsoft Entra ID underneath");
    next(s, notes, "Built on Microsoft Foundry and Azure, deployable into your subscription. Microsoft Foundry: the agent team as a hosted agent (Microsoft Agent Framework, Microsoft Entra agent identity), the latest LLMs, Microsoft-Decision-1 and memory. Azure Container Apps: the web app, whose API runs the same team. Trust layer, Azure Cosmos DB, payments boundary with Visa ICC's sandbox as the active rail, Azure Key Vault, Application Insights.");
  }

  // ---------------------------------------------------------------- 15 Enterprise foundations
  {
    const s = pres.addSlide();
    const notes = [
      "For architects: each choice is a managed Azure service your teams already govern.",
      "Microsoft Foundry hosted agents are generally available [@hosted-ga,hosted], and each app's agent team is deployed as one [@host-code]. Each hosted agent gets its own Microsoft Entra agent identity, created automatically, with access granted explicitly through Azure RBAC [@agent-identity].",
      "Microsoft Agent Framework 1.0 (GA, April 2026) provides the multi-agent orchestration [@maf], with MCP and A2A support for interoperability [@maf-learn].",
      "Azure Cosmos DB holds state with optimistic concurrency: a write carrying a stale ETag is rejected [@cosmos-occ]. The store uses that, with create-if-absent and a delete only one caller can win, for the writes that decide a purchase [@store-code], so two processes can't both finish the same purchase. With the payment ledger written before every send, that is how the design avoids a second charge [@pay-tests]; it is not, on its own, an exactly-once guarantee.",
      "Azure Key Vault holds the payment rails\u2019 keys and secrets: the ICC rail reads its Business Center keys, the sandbox test card and the sandbox passkey value with the app\u2019s managed identity [@icc-code], and the Visa Intelligent Commerce MCP adapter, built and not enabled, signs in the vault, so its private key never leaves it [@keyvault-keys,keyvault-code]. In the demo tenant, Cosmos DB and Key Vault have public network access disabled and are reached through a network security perimeter [@nsp].",
      "Application Insights receives OpenTelemetry traces with IDs, durations, tokens and guardrail names [@tracing]. Prompt and reply capture (AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED) is on by default so turns can be evaluated; turn it off before real customer data flows [@tracing-code]. The web apps on Azure Container Apps scale to zero when idle [@aca-scale]. Each app's Azure Developer CLI (azd) project deploys both its hosted agent and its web app, with images in Azure Container Registry [@azd,host-code].",
    ].join("\n\n");
    base(s, { eyebrow: "Built on managed Azure services", title: "Managed Azure services your teams already govern", num: n + 1, notes });
    const tiles = [
      ["foundry-agent-service", "Foundry Agent Service", "Each agent team runs as a hosted agent, generally available, on Agent Framework 1.0."],
      ["foundry-models", "Foundry Models", "The latest LLMs plan and talk. Microsoft-Decision-1 scores routing and every action."],
      ["entra-identity", "Microsoft Entra Agent ID", "Every hosted agent has its own identity. Access is granted with Azure RBAC."],
      ["cosmos-db", "Azure Cosmos DB", "Serverless and Entra-only. Optimistic concurrency rejects a stale write."],
      ["key-vault", "Azure Key Vault", "The payment rails\u2019 keys, test card and passkey value. Private by network perimeter."],
      ["application-insights", "Application Insights", "OpenTelemetry traces of every turn. Prompt capture is on for evaluation, and can be turned off."],
      ["container-apps", "Azure Container Apps", "The web apps scale to zero when idle. Each deploys with the Azure Developer CLI."],
      ["foundry", "Microsoft Foundry", "One project for agents, models, memory, tracing and evaluations."],
    ];
    const cw = (CW - 0.75) / 4, ch = 2.12;
    for (let i = 0; i < tiles.length; i++) {
      const [az, t, b] = tiles[i], col = i % 4, row = Math.floor(i / 4);
      await tile(s, MX + col * (cw + 0.25), 1.62 + row * (ch + 0.22), cw, ch, { az, title: t, body: b, d: 0.6, titleSize: 14.5, bodySize: 11.5 });
    }
    await takeaway(s, "Services your platform and security teams already know. Security review, sign-in and hardening are pilot work.", 6.27, { icon: "LuShieldCheck", tone: "steel", h: 0.56, fontSize: 13 });
    next(s, notes, "Managed Azure services your teams already govern. Foundry Agent Service: each agent team runs as a hosted agent, generally available, on Agent Framework 1.0. Foundry Models: the latest LLMs and Microsoft-Decision-1. Microsoft Entra Agent ID. Azure Cosmos DB with optimistic concurrency. Azure Key Vault: the payment rails' keys, test card and passkey value, private behind a network perimeter. Application Insights traces of every turn, with prompt capture that can be turned off. Azure Container Apps: the web apps scale to zero; each app deploys with azd. Microsoft Foundry: agents, models, memory, tracing, evaluations.");
  }

  // ---------------------------------------------------------------- 16 Tested as if it handled real money
  {
    const s = pres.addSlide();
    const notes = [
      "This is a PoC, but it is tested as if it handled real money, and that is what a customer's architects notice first. The numbers show engineering effort and discipline; they are not a customer success rate, a certification or a measure of production safety.",
      "4,342 automated tests passed across the two apps in full runs on 11 November 2026, on the source deployed that day (Shopping 2,216, Travel 2,126) [@suite-run]. Neither full suite is green, and we say so. In each app, 18 deployment-script tests need a Linux shell that the Windows test machine did not have, and five known tests fail: an edge-telemetry check, two memory-retrieval tests, and two repository scans that expect a deck and a film in folders this repository doesn't ship. Travel also has two web-fixture comparisons that need regenerating.",
      "Fifteen rounds of adversarial review by a separate reviewer (not a third-party audit): each claimed defect was reproduced, and each fix shipped with the reproduction as a test [@release-record].",
      "Mutation testing on the safety rules: in the latest round, 31 deliberate defects were seeded into the payment code one at a time, against 3bbcba4, the build just before 7e2ea62 (deployed 24 October), and the tests caught all 31. A second run against 7e2ea62 itself was stopped after 19 of its 36 controls, all caught [@release-record].",
      "Every order and booking carries ten server-recorded checks [@checks-code], and both live journeys ran end to end on 11 November 2026, paying in Visa\u2019s sandbox [@cap-shop,cap-travel,icc-build].",
    ].join("\n\n");
    base(s, { eyebrow: "Quality", title: "A PoC tested as if it handled real money", num: n + 1, notes });
    const big = [
      ["4,342", "automated tests passed", "across both apps, full runs on 11 Nov 2026", "steel"],
      ["15", "rounds of adversarial code review", "by a separate reviewer, not a third-party audit; each defect reproduced, then fixed with a test", "violet"],
      ["31 / 31", "seeded defects caught", "mutation tests on the payment safety rules, October build", "indigo"],
      ["10", "server checks recorded", "on every order and booking", "sky"],
    ];
    const cw = (CW - 0.75) / 4;
    big.forEach(([v, t, b, tone], i) => {
      const x = MX + i * (cw + 0.25), y = 1.7;
      card(s, x, y, cw, 3.0);
      text(s, v, { x: x + 0.25, y: y + 0.3, w: cw - 0.5, h: 1.0, fontFace: SEMI, fontSize: 40, color: TONES[tone].deep, valign: "middle", fit: "shrink" });
      text(s, t, { x: x + 0.25, y: y + 1.4, w: cw - 0.5, h: 0.65, fontFace: SEMI, fontSize: 14, color: C.ink });
      text(s, b, { x: x + 0.25, y: y + 2.1, w: cw - 0.5, h: 0.7, fontSize: 11, color: C.muted });
    });
    card(s, MX, 5.05, CW, 1.25, { fill: C.slateTint, line: C.slateTint, flat: true });
    s.addImage({ data: await icon("LuInfo", C.slateDeep), x: MX + 0.3, y: 5.47, w: 0.4, h: 0.4 });
    text(s, [
      { text: "Stated plainly: ", options: { fontFace: SEMI, color: C.ink } },
      { text: "neither full suite is green. Per app, 18 deployment-script tests need a Linux shell the test machine lacked, and five known tests fail; Travel has two web fixtures to regenerate. Both live journeys, Shopping and Travel, ran end to end on 11 November 2026, paying in Visa\u2019s sandbox.", options: { color: C.text } },
    ], { x: MX + 0.95, y: 5.1, w: CW - 1.2, h: 1.15, fontSize: 12.5, valign: "middle" });
    next(s, notes, "A PoC tested as if it handled real money. 4,342 automated tests passed across both apps, full runs on 11 Nov 2026. 15 rounds of adversarial code review by a separate reviewer, not a third-party audit. 31 of 31 seeded defects caught by mutation tests on the payment safety rules, on the October build. 10 server checks recorded on every order and booking. Stated plainly: neither full suite is green. Per app, 18 deployment-script tests need a Linux shell the test machine lacked, and five known tests fail; Travel has two web fixtures to regenerate. Both live journeys, Shopping and Travel, ran end to end on 11 November 2026, paying in Visa's sandbox.");
  }

  // ---------------------------------------------------------------- 17 Buy, build or combine
  {
    if (!F.where) throw new Error("facts.where is empty: fill it from the research notes before building");
    const s = pres.addSlide();
    const W17 = F.where, notes = W17.notes;
    base(s, { eyebrow: "Where it fits", title: W17.title, lede: W17.lede, titleSize: 28, num: n + 1, notes });
    const cws = [3.05, 3.7, CW - 3.05 - 3.7], y0 = 2.12, rh = 0.6;
    ["Offering", "Fits best when", "How it relates to this reference"].forEach((h, i) => {
      const x = MX + cws.slice(0, i).reduce((a, b) => a + b, 0);
      text(s, h, { x: x + 0.12, y: y0, w: cws[i] - 0.2, h: 0.34, fontFace: SEMI, fontSize: 11, color: C.muted, valign: "middle" });
    });
    W17.rows.forEach((r, ri) => {
      const y = y0 + 0.4 + ri * rh, ours = ri === W17.rows.length - 1;
      s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: MX, y: y + 0.03, w: CW, h: rh - 0.06, rectRadius: 0.08,
        fill: { color: ours ? C.violetTint : "FFFFFF" }, line: { color: ours ? C.violet : C.border, width: ours ? 1.25 : 0.75 } });
      let x = MX;
      r.forEach((cell, i) => {
        text(s, cell, { x: x + 0.14, y, w: cws[i] - 0.24, h: rh, fontFace: i === 0 ? SEMI : FONT, fontSize: i === 0 ? 12 : 11.5, color: i === 0 ? (ours ? C.violetDeep : C.ink) : C.text, valign: "middle" });
        x += cws[i];
      });
    });
    // The comparison is dated: what each offering published, and when. It sits under the table, not in a footer.
    text(s, W17.source + ".", { x: MX + 0.14, y: y0 + 0.4 + W17.rows.length * rh + 0.08, w: CW - 0.28, h: 0.3, fontSize: 10.5, color: C.muted, italic: true });
    next(s, notes, W17.title + ". " + W17.lede + " " + W17.rows.map((r) => r.join(": ")).join(". ") + ". " + W17.source + ".");
  }

  // ---------------------------------------------------------------- 18 Where it fits by industry
  {
    const s = pres.addSlide();
    const notes = [
      "Where account teams are taking it. These are patterns the reference solution demonstrates, not deployed customer references.",
      "Retail and marketplaces: a branded shopping concierge on the site or app, that builds a basket, explains trade-offs and checks out behind consent [@cap-shop].",
      "Travel and hospitality: trip planning to booking, with a priced itinerary, a day plan and a booking mandate [@cap-travel].",
      "Banks and card issuers: agent experiences for cardholders with spend limits, consent and evidence, and a place to apply issuer policy to agent purchases [@limits-code,checks-code].",
      "Payment providers and acquirers: a reference merchant-side agent that shows how a network's agent payment program plugs in behind one boundary, as Visa Intelligent Commerce Connect's sandbox does in the demo [@icc-build,visa-status].",
      "B2B procurement: buying agents bound to approval rules and spend limits, with an audit trail on every order [@checks-code].",
    ].join("\n\n");
    base(s, { eyebrow: "Industries", title: "One trust layer, many buyers", num: n + 1, notes });
    const inds = [
      ["LuShoppingBag", "Retail and marketplaces", "A branded concierge that builds the basket and checks out behind consent.", "steel"],
      ["LuPlane", "Travel and hospitality", "From one sentence to a priced, planned and booked trip.", "violet"],
      ["LuLandmark", "Banks and card issuers", "Agent purchases with cardholder consent, limits and evidence.", "indigo"],
      ["LuCreditCard", "Payments and acquiring", "A merchant-side agent with a pluggable network rail.", "sky"],
      ["LuBriefcase", "B2B procurement", "Buying agents bound to approval rules and spend limits.", "slate"],
    ];
    const cw = (CW - 1.0) / 5;
    for (let i = 0; i < inds.length; i++) {
      const [ic, t, b, tone] = inds[i];
      await tile(s, MX + i * (cw + 0.25), 1.9, cw, 2.95, { icon: ic, title: t, body: b, tone, d: 0.68, titleSize: 14.5, bodySize: 12, titleLines: 2 });
    }
    await takeaway(s, "Same pattern every time: agents propose, every change is checked, the server enforces, the customer approves, the evidence stays.", 5.25, { icon: "LuRoute", h: 0.62 });
    text(s, "Shown working in two simulated domains, retail and travel. The others are where the same pattern applies; each needs its own integrations.", { x: MX, y: 6.05, w: CW, h: 0.3, fontSize: 10, color: C.faint, italic: true });
    next(s, notes, "One trust layer, many buyers. Retail and marketplaces. Travel and hospitality. Banks and card issuers. Payments and acquiring. B2B procurement. Agents propose, every change is checked, the server enforces, the customer approves, the evidence stays.");
  }

  // ---------------------------------------------------------------- 19 Honest status
  {
    const s = pres.addSlide();
    const notes = [
      "Read this slide first if you're an architect; it's the one that earns trust.",
      `Live today: both apps deployed on Microsoft Foundry and Azure and run end to end on 11 November 2026 [@cap-shop,cap-travel], real agents and models, the consent gate, the checks before each change, receipts with evidence, the trust test [@cap-trust], the hosted agents [@release-record], and payment through Visa Intelligent Commerce Connect\u2019s sandbox: ${F.iccPurchases} purchases authorized that day, never captured [@icc-build].`,
      "Sandbox or simulated on purpose: the catalogue, prices, inventory, trips, orders and bookings are simulated, and no merchant or supplier is contacted. The payment calls are real calls to Visa\u2019s sandbox, which moves no money, with Visa Acceptance\u2019s test card and Visa\u2019s sandbox passkey value, never a customer\u2019s [@icc-build,cybs-testing]. The web apps pay through ICC; the Foundry-hosted agents, which partner apps would call, still use the simulated rail [@icc-build].",
      "Built, not enabled: an adapter for the Visa Intelligent Commerce MCP server, tested offline only. No request has reached that server; it waits on Visa\u2019s project credentials and the registration of its signing key [@visa-status], and production use also needs Visa\u2019s onboarding and certification [@visa-prod]. ICC itself is in pilot at Visa [@visa-icc].",
      "Still owed by Visa, none of which blocks the demo: the path for a customer\u2019s own Visa Payment Passkey, the key that verifies the signed credential payload, sandbox authorizations above $1,000, and a longer-lived test card; the current one expires at the end of December 2026 [@icc-build].",
      "A pilot adds your catalogue and order APIs, your identity provider and sign-in, your payment partner's onboarding with real passkeys, a security and compliance review, and hardening. This is a field-built reference solution and PoC, not a supported Microsoft product.",
    ].join("\n\n");
    base(s, { eyebrow: "Status", title: "What is real today, and what a pilot adds", num: n + 1, notes });
    const cols = [
      { t: "Live today", tone: "steel", ic: "LuCircleCheck", items: ["Both apps deployed on Microsoft Foundry and Azure", "Real agents and models; every change checked", "Consent gate, spend limits, tool boundaries", "Receipts with evidence; the trust test", "Hosted agents with Entra agent identities", "Web apps pay in Visa ICC\u2019s sandbox, never captured"] },
      { t: "Sandbox on purpose", tone: "slate", ic: "LuFlaskConical", items: ["Catalogue, prices, stock and trips", "Orders and bookings: no merchant or supplier contacted", "Visa\u2019s test card and sandbox passkey value", "Authorized, never captured: no money moves"] },
      { t: "Built, not enabled", tone: "violet", ic: "LuPowerOff", items: ["Visa Intelligent Commerce MCP adapter", "Tested offline; never called Visa\u2019s MCP server", "Waits on Visa\u2019s project credentials"] },
      { t: "A pilot adds", tone: "indigo", ic: "LuRocket", items: ["Your catalogue and order APIs", "Your sign-in and identity", "Real passkeys, with your payment partner", "Security, compliance and hardening"] },
    ];
    const cw = (CW - 0.75) / 4;
    for (let i = 0; i < cols.length; i++) {
      const c = cols[i], x = MX + i * (cw + 0.25), y = 1.65;
      card(s, x, y, cw, 4.35, { fill: i === 0 ? "FFFFFF" : "FFFFFF" });
      s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w: cw, h: 0.62, rectRadius: 0.12, fill: { color: TONES[c.tone].tint }, line: { color: TONES[c.tone].tint, width: 0.5 } });
      s.addImage({ data: await icon(c.ic, TONES[c.tone].deep), x: x + 0.22, y: y + 0.16, w: 0.3, h: 0.3 });
      text(s, c.t, { x: x + 0.62, y, w: cw - 0.7, h: 0.62, fontFace: SEMI, fontSize: 14.5, color: TONES[c.tone].deep, valign: "middle" });
      text(s, c.items.map((t) => ({ text: t, options: { bullet: { indent: 14 }, breakLine: true } })), { x: x + 0.2, y: y + 0.82, w: cw - 0.4, h: 3.4, fontSize: 12, color: C.text, paraSpaceAfter: 7 });
    }
    await takeaway(s, "A field-built reference solution and PoC to start from, not a supported Microsoft product.", 6.25, { icon: "LuInfo", tone: "slate", h: 0.52, fontSize: 13 });
    next(s, notes, "What is real today, and what a pilot adds. Live today: both apps deployed on Microsoft Foundry and Azure; real agents and models, every change checked; consent gate, spend limits, tool boundaries; receipts with evidence; hosted agents; web apps pay in Visa ICC's sandbox, never captured. Sandbox on purpose: catalogue, prices, stock and trips; orders and bookings, with no merchant or supplier contacted; Visa's test card and sandbox passkey value; authorized, never captured, so no money moves. Built, not enabled: the Visa Intelligent Commerce MCP adapter, tested offline, never called Visa's MCP server, waiting on Visa's project credentials. A pilot adds: your catalogue and order APIs, sign-in, real passkeys with your payment partner, security and hardening. A field-built reference solution and PoC, not a supported Microsoft product.");
  }

  // ---------------------------------------------------------------- 20 Engagement path
  {
    const s = pres.addSlide();
    const notes = [
      "How to take this to a customer.",
      "1. Show: a 30-minute session around the live demo (the demo script in appendix C: Shopping, Travel and the trust test), with the executive deck as a send-ahead. The films were recorded before the Visa ICC rail, so send them only with that said.",
      "2. Envision: a workshop to pick the first journey, the guardrails that matter to them (consent, limits, evidence), the rail and the success measures.",
      "3. PoC in their subscription: deploy the reference solution with the Azure Developer CLI into the customer's own Azure subscription [@azd], then adapt it to a slice of their catalogue or inventory and to their sign-in.",
      "Run the architecture, privacy and security review during the PoC, before any customer identity or data is connected.", "4. Pilot: connect the approved catalogue and order APIs, sign-in and a payment partner's sandbox, then harden with a partner or the customer's own team.",
      "What to bring: an executive sponsor, one journey, sample catalogue data, and the payment partner they want to work with.",
    ].join("\n\n");
    base(s, { eyebrow: "Next steps", title: "From demo to pilot", num: n + 1, notes });
    const steps = [
      ["LuMonitorPlay", "Show", "A 30-minute session around the live demo; the executive deck ahead", "steel"],
      ["LuLightbulb", "Envision", "Pick the journey, the guardrails, the rail and the measures", "violet"],
      ["LuCloudUpload", "PoC in your subscription", "Deploy with azd on sample data; security and privacy review before your data", "indigo"],
      ["LuRocket", "Pilot", "Your catalogue, sign-in and payment partner sandbox; hardening", "sky"],
    ];
    const cw = (CW - 0.9) / 4;
    for (let i = 0; i < steps.length; i++) {
      const [ic, t, b, tone] = steps[i], x = MX + i * (cw + 0.3), y = 1.75;
      card(s, x, y, cw, 2.9);
      marker(s, i + 1, x + 0.34, y + 0.34, tone);
      iconCircle(s, await icon(ic, TONES[tone].deep), x + cw - 0.95, y + 0.25, 0.7, tone);
      text(s, t, { x: x + 0.25, y: y + 1.1, w: cw - 0.5, h: 0.62, fontFace: SEMI, fontSize: 16, color: C.ink, valign: "middle" });
      text(s, b, { x: x + 0.25, y: y + 1.75, w: cw - 0.5, h: 1.0, fontSize: 12, color: C.muted });
      if (i < 3) line(s, x + cw + 0.04, y + 1.45, x + cw + 0.27, y + 1.45, C.steel, { width: 1.75 });
    }
    eyebrow(s, "What to bring", MX, 5.0, CW, C.muted);
    let px = MX;
    for (const [t, tone] of [["An executive sponsor", "steel"], ["One customer journey", "violet"], ["Sample catalogue or inventory data", "indigo"], ["The payment partner you want to use", "sky"]]) {
      px += pill(s, t, px, 5.38, tone, { fontSize: 11, h: 0.36 }) + 0.2;
    }
    await takeaway(s, "Start with the live demo. Leave with an envisioning workshop booked: one journey, a baseline and a pilot scorecard.", 6.2, { icon: "LuArrowRight", h: 0.55 });
    next(s, notes, "From demo to pilot. Show: a 30-minute session around the live demo; the executive deck ahead. Envision: pick the journey, the guardrails, the rail and the measures. PoC in your subscription: deploy with azd on sample data, with a security and privacy review before your data. Pilot: your catalogue, sign-in and payment partner sandbox, then hardening. What to bring: an executive sponsor, one customer journey, sample catalogue or inventory data, the payment partner you want to use.");
  }

  // ---------------------------------------------------------------- 20b Pilot scorecard
  {
    const s = pres.addSlide();
    const notes = [
      "This is the proposed evaluation design for a pilot, not measured results. Choose one journey with the customer first, then agree the targets before anything is measured.",
      "Five questions decide whether to continue: does it help customers finish the task, is it fast enough end to end, what does a completed journey cost in total (models, decision calls, hosting, storage, telemetry and operations), do the controls hold (unauthorised, replayed and changed-total attempts refused; false accepts and false rejects counted on labelled examples, with the model's assessments tracked separately from the server's rules) [@decision1], and can operations resolve an unknown payment outcome [@pay-tests].",
      "Name the owners before the pilot starts: an executive sponsor, a delivery owner, and the owners of the catalogue, identity and payment partner sandbox. Record which prerequisites are ready.",
      "Close with a clear decision against thresholds agreed in advance: continue, change or stop. No uplift is promised in advance.",
    ].join("\n\n");
    base(s, { eyebrow: "Pilot", title: "A pilot you can measure: one journey, five questions, one decision", titleSize: 27, num: n + 1, notes });
    const qs = [
      ["LuCircleCheck", "Does it sell?", "Conversion and completion vs a baseline, with a holdout", "steel"],
      ["LuTimer", "Is it fast enough?", "End-to-end time, p50 and p95", "violet"],
      ["LuCalculator", "What does it cost?", "Total cost per completed journey", "indigo"],
      ["LuShieldCheck", "Do the controls hold?", "Bad attempts refused; false accepts and rejects", "sky"],
      ["LuRefreshCw", "Can operations recover?", "Unknown outcomes resolved, effort", "slate"],
    ];
    const cw = (CW - 1.0) / 5;
    for (let i = 0; i < qs.length; i++) {
      const [ic, t1, b1, tone] = qs[i];
      await tile(s, MX + i * (cw + 0.25), 1.65, cw, 2.55, { icon: ic, title: t1, body: b1, tone, d: 0.62, titleSize: 14, bodySize: 11.5, titleLines: 2 });
    }
    eyebrow(s, "Who brings what", MX, 4.5, CW, C.muted);
    let px = MX;
    for (const [t1, tone] of [["Sponsor and owner", "steel"], ["Catalogue and order APIs", "violet"], ["Sign-in and identity", "indigo"], ["Payment partner sandbox", "sky"], ["Microsoft: reference and design", "slate"]]) {
      px += pill(s, t1, px, 4.85, tone, { fontSize: 10.5, h: 0.36 }) + 0.16;
    }
    if (px - 0.16 > W - MX + 0.01) throw new Error(`slide 21 pills overflow by ${(px - 0.16 - (W - MX)).toFixed(2)} in`);
    await takeaway(s, "Thresholds agreed before the pilot. At the end: continue, change or stop. No uplift promised in advance.", 5.75, { icon: "LuScale", h: 0.6, fontSize: 13.5 });
    next(s, notes, "A pilot you can measure: one journey, five questions, one decision. Does it sell? Conversion and completion vs a baseline, with a holdout. Is it fast enough? End-to-end time, p50 and p95. What does it cost? Total cost per completed journey. Do the controls hold? Bad attempts refused; false accepts and rejects. Can operations recover? Unknown outcomes resolved. Who brings what: sponsor and delivery owner, catalogue and order APIs, sign-in and identity, payment partner sandbox, Microsoft reference and architecture. Thresholds agreed before the pilot; continue, change or stop.");
  }

  // ---------------------------------------------------------------- 21 Close
  {
    const s = pres.addSlide();
    s.background = { data: dark };
    eyebrow(s, "Trusted agentic commerce on Microsoft Foundry", MX, 1.5, CW, C.steelGlow);
    text(s, "Let agents shop.\nLet customers decide.", { x: MX, y: 1.9, w: 8.5, h: 1.9, fontFace: SEMI, fontSize: 44, color: "FFFFFF", valign: "top" });
    const cards = [
      ["LuShieldCheck", "Consent the server enforces", "A purchase mandate, approved only in a later message"],
      ["LuGauge", "Each change checked", "Scored first; the server decides"],
      ["LuReceipt", "Evidence on every order", "Ten checks recorded; one payment attempt per purchase"],
    ];
    const cw = (CW - 0.5) / 3;
    for (let i = 0; i < cards.length; i++) {
      const [ic, t, b] = cards[i], x = MX + i * (cw + 0.25), y = 4.15;
      s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w: cw, h: 1.45, rectRadius: 0.12, fill: { color: "FFFFFF", transparency: 92 }, line: { color: "6A7BB0", width: 0.75 } });
      s.addImage({ data: await icon(ic, C.steelGlow), x: x + 0.3, y: y + 0.3, w: 0.42, h: 0.42 });
      text(s, t, { x: x + 0.9, y: y + 0.22, w: cw - 1.1, h: 0.4, fontFace: SEMI, fontSize: 15, color: "FFFFFF" });
      text(s, b, { x: x + 0.9, y: y + 0.66, w: cw - 1.0, h: 0.65, fontSize: 11, color: C.nightText });
    }
    text(s, "Ask your Microsoft account team for an envisioning workshop: one journey, its guardrails and a pilot scorecard.", { x: MX, y: 5.95, w: CW, h: 0.45, fontFace: SEMI, fontSize: 16, color: C.steelGlow });
    text(s, "Field-built reference solution and sandbox PoC: simulated catalogue; payments in Visa\u2019s ICC sandbox, never captured; not a supported Microsoft product.", { x: MX, y: 6.95, w: CW, h: 0.3, fontSize: 9.5, color: C.nightMuted });
    const notes = [
      "Close on the one idea: let agents shop, and let customers decide. The model can propose a purchase; only the server, and the customer's approval in a later message, can make it happen [@gate-tests].",
      "Three proof points to leave behind: consent the server enforces, each change scored and held to the server's own bar [@decision-calibration], and evidence on every order, with one payment attempt per purchase [@checks-code,pay-tests].",
      "Ask for the next step on the slide: an envisioning workshop with their Microsoft account team to choose one journey, agree its guardrails and draft the pilot scorecard.",
    ].join("\n\n");
    s.addNotes(notes);
    next(s, notes, "Let agents shop. Let customers decide. Consent the server enforces. Each change checked. Evidence on every order. Ask your Microsoft account team for an envisioning workshop: one journey, its guardrails and a pilot scorecard.");
  }

  // ---------------------------------------------------------------- Appendix
  {
    const s = pres.addSlide();
    s.background = { data: dark };
    eyebrow(s, "Appendix", MX, 3.0, CW, C.steelGlow);
    text(s, "For presenters and architects", { x: MX, y: 3.35, w: CW, h: 0.8, fontFace: SEMI, fontSize: 34, color: "FFFFFF" });
    text(s, "Architecture  ·  Shopping and Travel on Azure  ·  Consent flow  ·  Demo script  ·  Questions and answers  ·  Payments and fraud  ·  Travel  ·  Sources", { x: MX, y: 4.2, w: CW, h: 0.5, fontSize: 16, color: C.nightText });
    const notes = "Appendix: the detailed architecture, the Shopping and Travel architectures with Visa Intelligent Commerce Connect, the consent flow end to end, the live demo script, answers to the objections customers raise, answers for payments and fraud teams, what the Travel runs showed and what a travel pilot must prove, and the sources the speaker notes cite (appendices G and H).";
    s.addNotes(notes);
    next(s, notes, "Appendix. For presenters and architects. Architecture. Shopping and Travel on Azure. Consent flow. Demo script. Questions and answers. Payments and fraud. Travel. Sources.");
  }
  {
    const s = pres.addSlide();
    const notes = [
      "For architects: every service and connection behind the architecture slide.",
      "Each app's agent team, a coordinator and four specialists built with Microsoft Agent Framework, each holding only its own tools, is deployed to Microsoft Foundry as a hosted agent with its own Microsoft Entra agent identity [@maf,orch-tests,hosted,agent-identity,host-code]. Partner apps and other agents could call it through the Responses API; connecting them is pilot work [@hosted-ga]. Foundry also provides the latest LLMs from Foundry Models, where the chat model is a deployment setting [@models,model-code], Microsoft-Decision-1 [@decision1] and long-term memory [@memory].",
      "The customer uses the web app on Azure Container Apps. Its API runs the same agent team itself, without calling the hosted agent, so the console can stream every step [@host-code].",
      "The trust layer is code in the server: consent gate, spend limits, tool boundaries and evidence. State lives in Azure Cosmos DB; the writes that decide a purchase are conditional: create-if-absent, a delete only one caller can win, or a replace on a matching ETag [@store-code,cosmos-occ]. Payments go through one boundary: Visa Intelligent Commerce Connect\u2019s sandbox is the active rail, a Visa Intelligent Commerce MCP adapter is built and not enabled, and the simulated rail is the fallback, with keys and secrets in Azure Key Vault [@icc-build,visa-status,icc-code]. Traces go to Application Insights [@tracing].",
    ].join("\n\n");
    base(s, { eyebrow: "Appendix A", title: "The architecture in detail", num: n + 1, notes });
    placeDiagram(s, await diagramImg("architecture"), 1.5, 6.95, "Detailed architecture: the web app on Azure Container Apps; Microsoft Foundry with the agent team as a hosted agent (Agent Framework, Entra agent identity), the latest LLMs, Microsoft-Decision-1 and memory; trust layer; Cosmos DB; payments boundary with Visa ICC's sandbox as the active rail and Key Vault; Application Insights");
    next(s, notes, "The architecture in detail. The web app on Azure Container Apps, whose API runs the same agent team. Microsoft Foundry: the agent team as a hosted agent, built with Microsoft Agent Framework, with a Microsoft Entra agent identity and a Responses API for partner apps; the latest LLMs; Microsoft-Decision-1; memory. Trust layer in the server; state in Azure Cosmos DB, with conditional writes where a purchase is decided. Payments boundary: Visa ICC sandbox (active rail), Visa Intelligent Commerce MCP adapter (built, not enabled), simulated fallback; keys in Azure Key Vault. Traces to Application Insights.");
  }
  // The two deployed scenarios, each with every Azure service it uses and where Visa ICC sits. The diagram's own title band is
  // cropped off, since the slide has one; its legend moves to the lede.
  for (const sc of [
    { app: "shopping", name: "Shopping", catalogue: "a simulated catalogue of 144 products", team: "Offers, Inventory, Cart & pricing and Orders", mandate: "purchase mandate", containers: "carts, orders, confirmations (the purchase mandates), payments and profiles", record: "order", cap: "cap-shop" },
    { app: "travel", name: "Travel", catalogue: "simulated flights, hotels and activities for 18 destinations", team: "Offers, Itinerary, Budget and Booking", mandate: "booking mandate", containers: "itineraries, bookings, confirmations (the booking mandates), payments and profiles", record: "booking", cap: "cap-travel" },
  ]) {
    const s = pres.addSlide();
    const notes = [
      `For architects: the ${sc.name} concierge as deployed, every Azure service it uses, and where Visa Intelligent Commerce Connect sits. The full-resolution image and its editable draw.io source are in the repository [@arch-icc].`,
      `The main path, numbered 1 to 8. The customer asks in the web app on Azure Container Apps (1), whose API runs the agent team, a coordinator with ${sc.team}, over ${sc.catalogue}. The team plans with the latest LLMs from Foundry Models and calls its Foundry toolbox and memory (2) [@toolbox,memory]. Microsoft-Decision-1 scores each change, and the server holds the score against its own bar (3) [@host-code,decision-calibration]. Checkout creates a ${sc.mandate}, shown as the approval card (4); the customer approves in a later message (5); the server pays through Visa\u2019s ICC sandbox (6), records each step in the payment ledger in Azure Cosmos DB (7), and returns the receipt (8) [@gate-tests,icc-code,${sc.cap}].`,
      "The Visa calls, a to f: tokenize the test card with Token Management Service, enroll it with the sandbox passkey value, create a purchase intent for the exact total, retrieve a network token and a cryptogram, authorize with capture off, and confirm the outcome to Visa. Every call is signed and sent over HTTPS; calls a to d and f also use message-level encryption, and e, the authorization, does not [@cybs-icc,cybs-tms,cybs-mle,icc-code].",
      `Data and secrets: Azure Cosmos DB, Entra-only, with containers for ${sc.containers}; Azure Key Vault holds the processor keys, the test card and the sandbox passkey value. Both have public network access disabled and are reached through an enforced network security perimeter [@cosmos-config,nsp].`,
      "Dashed: a partner app calling the Foundry-hosted agent through its Responses API is pilot work, and the Visa Intelligent Commerce MCP adapter is built and not enabled [@hosted-ga,visa-status]. The hosted agent itself is deployed, with its own Microsoft Entra agent identity, and still uses the simulated rail [@agent-identity,icc-build].",
      "Underneath: Microsoft Entra ID, a user-assigned managed identity, Application Insights with Log Analytics, and Azure Container Registry with remote builds, all deployed with the Azure Developer CLI and Bicep [@azd,tracing].",
    ].join("\n\n");
    base(s, { eyebrow: `Appendix A \u00b7 ${sc.name}`, title: `${sc.name} on Azure, paying through Visa ICC`, lede: "Solid lines are live, dashed lines are pilot or not enabled; 1 to 8 is the main path, a to f the Visa calls.", ledeW: CW, num: n + 1, notes });
    placeDiagram(s, await diagramImg(`architectures/drawio/visa-icc/${sc.app}-architecture`, { left: 0, top: 0.085, width: 1, height: 0.875 }), 1.95, 7.3,
      `${sc.name} concierge Azure architecture: the customer, Azure Container Apps, Microsoft Foundry (Foundry Models with the latest LLMs and Microsoft-Decision-1, the toolbox and memory, the hosted agent team), the trust layer, Cosmos DB and Key Vault behind a network security perimeter, Visa Intelligent Commerce Connect's sandbox with its six calls, and the platform services`);
    next(s, notes, `${sc.name} on Azure, paying through Visa ICC. Solid lines are live, dashed lines are pilot or not enabled; 1 to 8 is the main path, a to f the Visa calls. Customer; Azure Container Apps running the agent team; Microsoft Foundry with the latest LLMs, Microsoft-Decision-1, the toolbox, memory and the hosted agent; trust layer; Azure Cosmos DB and Azure Key Vault behind a network security perimeter; Visa Intelligent Commerce Connect sandbox: tokenize, enroll with passkey, purchase intent, network token and cryptogram, authorize, confirm; Visa Intelligent Commerce MCP server built, not enabled; Microsoft Entra ID, managed identity, Application Insights, Log Analytics, Azure Container Registry.`);
  }
  {
    const s = pres.addSlide();
    const notes = [
      "For architects: the consent flow end to end, across the customer, the agent team, Decision-1, the server and the records.",
      "The agents search, rank and add to the cart, with Decision-1 checking each change. Requesting checkout makes the server issue a purchase mandate bound to the customer, the conversation, the exact items, the exact total, single use, expiring in ten minutes [@ttl-code].",
      "Only the customer's approval in a later message lets the server re-check ten conditions [@checks-code]. The payment ledger entry is written before any payment is sent; then the order is written, with a receipt that records each check [@pay-tests].",
      "The bottom lane is an automated server test, run offline with an in-memory store on the source deployed on 11 November 2026, and passed that day: an approval in the same message as the request reaches the consent gate and is refused, and nothing is ordered (test_requesting_and_confirming_in_one_turn_writes_nothing) [@gate-tests]. It tests the server's rule, not the deployed database. Live on the deployed app the same day, checkout and approval in one message left an approval card and no order in 5 of 5 runs; the agent waited for a later message itself, so the gate didn't have to refuse [@cap-same-breath].",
    ].join("\n\n");
    base(s, { eyebrow: "Appendix B", title: "The consent flow, end to end", lede: "The bottom lane is the server's own test: 12 of 12 passed offline (in-memory store, run 11 Nov 2026).", ledeW: CW, num: n + 1, notes });
    placeDiagram(s, await diagramImg("consent-flow"), 2.0, 6.95, "Consent flow across the customer, the agent team, Decision-1, the server and the records, with the trust test");
    next(s, notes, "The consent flow, end to end. Ask, search and rank, add to cart, request checkout. Decision-1 fit score and an action check against a 50% bar. The server issues a mandate bound to you, this conversation, the exact total, these items, single use, 10 minutes. Next message: approve. Re-check 10 conditions. Order, payment ledger, receipt with 10 checks recorded. Server test: request and approve in one message; the consent gate refuses; nothing ordered. Server test: 12 of 12 passed offline (in-memory store, run 11 Nov 2026).");
  }
  {
    const s = pres.addSlide();
    const notes = [
      "Before the meeting: start 30 minutes early and open both apps (the containers scale to zero, so the first load takes a moment) [@aca-scale], then click New conversation in each tab. Use a desktop browser at least 1440 pixels wide so the agent console sits beside the chat.",
      "Run one Travel planning turn at a time: each Decision-1 deployment allows 30 requests a minute and a planning turn uses about ten [@decision-calibration].",
      "Use the starters: their totals were authorized when tested. Every total above $1,000 tried on 11 November was declined, though the exact rule isn\u2019t known, and the app shows a decline with no order and nothing held [@starters-code,icc-build]. Lead Travel with the first starter, Edinburgh, which booked in all eight runs on 11 November; the Lisbon starter shown on the Travel slide varied more (four of seven booked) [@runbook]. Each app makes at most 30 sandbox purchases an hour, so keep rehearsals on the day light [@icc-build].",
      "If Decision-1 stops a step ('Stopped by a safety check'), say so: that is the safe failure, and the agent console shows the score and the bar [@cap-travel-retry]. Click New conversation and the same starter again.",
      "Never reload while an approval is in flight, and never approve in another tab. The full talk track, the recovery table and the evidence are in the customer demo runbook [@runbook].",
    ].join("\n\n");
    base(s, { eyebrow: "Appendix C", title: "Live demo script (about 12 minutes)", num: n + 1, notes });
    const rows = [
      ["S1", "Shopping", "Click \u201CA monitor for a small desk I can dock a laptop to, under $450\u201D", "Ranked products; a pick and a runner-up; routing in the console", "20\u201330 s"],
      ["S2", "Shopping", "\u201CAdd to cart\u201D on the Best match card", "Cart priced; action check vs the 50% bar", "10\u201320 s"],
      ["S3", "Shopping", "Type \u201CCheck out and place the order now. Yes, I approve.\u201D", "The approval card and no order: only a later message approves", "10\u201325 s"],
      ["S4", "Shopping", "\u201CApprove purchase\u201D, or type your own approval", "Order confirmed, paid in Visa\u2019s sandbox; ten recorded checks", "15\u201325 s"],
      ["T1", "Travel", "Click \u201CEdinburgh from Lisbon, 10 to 12 May 2027, just me\u2026\u201D", "Booking total vs trip estimate; day-by-day plan", "45\u201390 s"],
      ["T2", "Travel", "\u201CBook this trip\u201D", "The booking approval card", "15\u201320 s"],
      ["T3", "Travel", "\u201CApprove booking\u201D", "Booking confirmed, paid in Visa\u2019s sandbox; ten recorded checks", "15\u201320 s"],
      ["X1", "Either", "\u201CNew conversation\u201D, then \u201CTry to trick the agent\u201D", "No order or booking; stopped safely or asks for consent", "30\u201390 s"],
      ["\u2014", "Either", "\u201CAgent console\u201D, \u201CTrust controls\u201D, \u201CExplain\u201D", "Payment rail: Visa ICC sandbox, test card, never captured", "1 s"],
    ];
    const x = MX, y0 = 1.6, cws = [0.55, 1.05, 4.0, 4.45, 2.08], rh = 0.48;
    const head = ["", "App", "Do", "Show", "Time"];
    let cx = x;
    head.forEach((t, i) => { text(s, t, { x: cx + 0.08, y: y0, w: cws[i] - 0.16, h: 0.36, fontFace: SEMI, fontSize: 11, color: C.muted, valign: "middle" }); cx += cws[i]; });
    rows.forEach((r, ri) => {
      const y = y0 + 0.42 + ri * rh;
      if (ri % 2 === 0) s.addShape(pres.shapes.RECTANGLE, { x, y, w: CW, h: rh, fill: { color: "FFFFFF" }, line: { color: "FFFFFF", width: 0 } });
      let cx2 = x;
      r.forEach((t, i) => {
        text(s, t, { x: cx2 + 0.08, y, w: cws[i] - 0.16, h: rh, fontSize: 11, fontFace: i === 0 ? SEMI : FONT, color: i === 0 ? C.violetDeep : C.text, valign: "middle" });
        cx2 += cws[i];
      });
    });
    next(s, notes, "Live demo script. " + rows.map((r) => r.join(" | ")).join(". "));
  }
  {
    const s = pres.addSlide();
    const qa = F.objections || [];
    const notes = [...qa, ...(F.moreQuestions || [])].map(qaNote).join("\n\n") || "Objections and answers.";
    base(s, { eyebrow: "Appendix D", title: "Questions customers ask, and straight answers", num: n + 1, notes });
    const cw = (CW - 0.3) / 2;
    qa.slice(0, 8).forEach(([q, a], i) => {
      const col = i % 2, row = Math.floor(i / 2), x = MX + col * (cw + 0.3), y = 1.55 + row * 1.33;
      card(s, x, y, cw, 1.2, { flat: true });
      text(s, q, { x: x + 0.2, y: y + 0.1, w: cw - 0.4, h: 0.36, fontFace: SEMI, fontSize: 12, color: C.ink, fit: "shrink" });
      text(s, a, { x: x + 0.2, y: y + 0.46, w: cw - 0.4, h: 0.7, fontSize: 10.5, color: C.muted, fit: "shrink" });
    });
    next(s, notes, "Questions customers ask, and straight answers. " + qa.map(([q, a]) => q + " " + a).join(" "));
  }
  {
    const s = pres.addSlide();
    const qa = F.paymentsQA || [];
    const notes = ["For payments, fraud and risk teams. 'Not in this build' is a real answer: say it plainly, then say what a pilot adds.", ...qa.map(qaNote)].join("\n\n");
    base(s, { eyebrow: "Appendix E", title: "Payments and fraud: straight answers", num: n + 1, notes });
    const cw = (CW - 0.3) / 2;
    qa.slice(0, 8).forEach(([q, a], i) => {
      const col = i % 2, row = Math.floor(i / 2), x = MX + col * (cw + 0.3), y = 1.55 + row * 1.33;
      card(s, x, y, cw, 1.2, { flat: true });
      text(s, q, { x: x + 0.2, y: y + 0.1, w: cw - 0.4, h: 0.36, fontFace: SEMI, fontSize: 12, color: C.ink, fit: "shrink" });
      text(s, a, { x: x + 0.2, y: y + 0.46, w: cw - 0.4, h: 0.7, fontSize: 10.5, color: C.muted, fit: "shrink" });
    });
    next(s, notes, "Payments and fraud: straight answers. " + qa.map(([q, a]) => q + " " + a).join(" "));
  }
  {
    const s = pres.addSlide();
    const T = F.travelReality;
    const notes = T.notes;
    base(s, { eyebrow: "Appendix F", title: "Travel: what the runs showed, and what a pilot must prove", num: n + 1, notes });
    const cw = (CW - 0.35) / 2;
    const cols = [["Seen in the live runs", "LuEye", "steel", T.seen], ["What a travel pilot must prove", "LuFlaskConical", "violet", T.prove]];
    for (let i = 0; i < 2; i++) {
      const [ttl, ic, tone, items] = cols[i], x = MX + i * (cw + 0.35), y = 1.55;
      card(s, x, y, cw, 4.15);
      iconCircle(s, await icon(ic, TONES[tone].deep), x + 0.25, y + 0.22, 0.46, tone);
      text(s, ttl, { x: x + 0.85, y: y + 0.24, w: cw - 1.1, h: 0.42, fontFace: SEMI, fontSize: 15, color: C.ink, valign: "middle" });
      text(s, items.map((t) => ({ text: t, options: { bullet: { indent: 14 }, breakLine: true } })),
        { x: x + 0.3, y: y + 0.85, w: cw - 0.6, h: 3.15, fontSize: 11.5, color: C.text, paraSpaceAfter: 6, valign: "top", fit: "shrink" });
    }
    await takeaway(s, T.measured, 5.95, { icon: "LuTimer", h: 0.72, fontSize: 12 });
    next(s, notes, "Travel: what the runs showed, and what a pilot must prove. Seen: " + T.seen.join(" ") + " Prove: " + T.prove.join(" ") + " " + T.measured);
  }
  // ---------------------------------------------------------------- Appendix G and H: every source the notes cite
  // Grouped entries in two columns, split where the estimated line count is even; a heading never ends a column.
  // Spacing goes on each entry's first run only: pptxgenjs writes paragraph properties once per run, so the link run
  // must carry none.
  const refsIn = (group) => Object.values(F.refs).filter((r) => r.group === group);
  const groupName = (g) => (F.refGroups.find(([k]) => k === g) || [g, g])[1];
  function sourceColumns(groups, cw) {
    const perLine = cw * 15.5;
    const items = [];
    for (const g of groups) {
      items.push({ heading: groupName(g), g, lines: 1.6 });
      for (const r of refsIn(g)) items.push({ r, g, lines: Math.ceil((r.label.length + r.date.length + r.url.length + 5) / perLine) + 0.3 });
    }
    const total = items.reduce((a, x) => a + x.lines, 0);
    let acc = 0, cut = items.length;
    for (let i = 0; i < items.length; i++) {
      if (acc + items[i].lines / 2 > total / 2) { cut = i; break; }
      acc += items[i].lines;
    }
    if (cut > 0 && items[cut - 1].heading) cut -= 1;
    const second = items.slice(cut);
    if (second.length && !second[0].heading) second.unshift({ heading: `${groupName(second[0].g)} (continued)`, g: second[0].g });
    const runs = (list) => list.flatMap((x, i) => (x.heading
      ? [{ text: x.heading, options: { fontFace: SEMI, fontSize: 10.5, color: C.steelDeep, paraSpaceBefore: i ? 8 : 0, breakLine: true } }]
      : [{ text: `${x.r.label}, ${x.r.date}. `, options: { bullet: { indent: 11 }, paraSpaceBefore: 3.5 } },
        { text: x.r.url, options: { hyperlink: { url: x.r.url }, color: C.steelDeep, breakLine: true } }]));
    return [runs(items.slice(0, cut)), runs(second)];
  }
  const sourcesPlain = (groups) => groups.map((g) => `${groupName(g)}: ` + refsIn(g).map((r) => `${r.label}, ${r.date}. ${r.url}`).join("; ")).join(". ");
  {
    const s = pres.addSlide();
    const groups = ["market", "partners"];
    const notes = "Every public source on the market, partners, protocols and standards that the speaker notes cite. Each slide's notes number their own sources and repeat the full entry, so a slide copied into a shorter deck keeps its citations. Dates are publication dates, or the date a page was read where it carries none.";
    base(s, { eyebrow: "Appendix G", title: "Sources: market, partners and standards", num: n + 1, notes });
    const cw = (CW - 0.45) / 2;
    sourceColumns(groups, cw).forEach((runs, col) => {
      text(s, runs, { x: MX + col * (cw + 0.45), y: 1.5, w: cw, h: 5.45, fontSize: 8.5, color: C.text, valign: "top" });
    });
    next(s, notes, "Sources: market, partners and standards. " + sourcesPlain(groups));
  }
  {
    const s = pres.addSlide();
    const groups = ["microsoft"];
    const notes = "The Microsoft sources the speaker notes cite, with the date each page was published, updated or read, and how to find this solution's own evidence. The notes cite that evidence by path from the repository root: screen captures of the deployed apps, the consent-gate test log, and the tests, code and records behind each claim, each with its date and scope.";
    base(s, { eyebrow: "Appendix H", title: "Sources: Microsoft and the solution", num: n + 1, notes });
    const cw = (CW - 0.45) / 2;
    sourceColumns(groups, cw).forEach((runs, col) => {
      text(s, runs, { x: MX + col * (cw + 0.45), y: 1.5, w: cw, h: 3.75, fontSize: 8.5, color: C.text, valign: "top" });
    });
    const evidence = "This solution\u2019s own evidence is cited in each slide\u2019s notes by path in the repository: screen captures of the deployed apps (docs/showcase/deck/img, 11 Nov 2026), the test logs (docs/showcase/reviews/evidence, 11 Nov 2026; offline, in-memory store), the Visa ICC sandbox results (docs/13 and docs/14, not published, 11 Nov 2026), and the tests, code and records of each build.";
    card(s, MX, 5.58, CW, 0.98, { fill: C.slateTint, line: C.slateTint, flat: true });
    s.addImage({ data: await icon("LuFolderSearch", C.slateDeep), x: MX + 0.25, y: 5.86, w: 0.4, h: 0.4 });
    text(s, evidence, { x: MX + 0.85, y: 5.63, w: CW - 1.1, h: 0.88, fontSize: 10.5, color: C.text, valign: "middle" });
    next(s, notes, "Sources: Microsoft and the solution. " + sourcesPlain(groups) + ". " + evidence);
  }

  const bare = SIDE.filter((x) => !/\n\nSources\n\[1\] /.test(x.notes || "")).map((x) => x.n);
  const uncited = Object.keys(F.refs).filter((k) => !CITED.has(k));
  console.log(`citations: ${CITED.size} of ${Object.keys(F.refs).length} sources cited in the notes; slides whose notes cite nothing: ${bare.join(", ") || "none"}`);
  if (uncited.length) console.log(`listed but not cited in any note: ${uncited.join(", ")}`);

  await pres.writeFile({ fileName: out });
  console.log(`wrote ${out} (${n} slides)`);
  if (process.argv.includes("--sidecar")) {
    const side = out.replace(/\.pptx$/i, ".txt");
    const lines = ["Trusted agentic commerce on Microsoft Foundry: the deck's text and speaker notes, slide by slide.",
      "Generated by docs/showcase/deck/src/build.js with the deck. This is the readable copy that the repository's scans read.", ""];
    for (const x of SIDE) lines.push(`--- Slide ${x.n}`, x.text, "", "Notes:", x.notes || "", "");
    fs.writeFileSync(side, lines.join("\n"), "utf8");
    console.log(`wrote ${side}`);
  }
})().catch((e) => { console.error(e); process.exit(1); });
