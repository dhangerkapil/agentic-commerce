// Captures the deck's screenshots from the deployed Shopping and Travel apps with headless Microsoft Edge.
// Every run uses a fresh browser context, so a new demo identity and a new conversation: nothing earlier is restored.
// Usage (NODE_PATH must reach playwright-core):
//   node capture_shots.js <out-dir> --shop <Shopping app URL> --travel <Travel app URL> [--only shop,shop-trust,shop-same-breath,travel,travel-trust]
//        [--shop-starter "<starter button>"] [--travel-starter "<starter button>"] [--travel-prompt "<request typed instead>"]
// After the Shopping order, the same approval is sent once more, to capture the server refusing a replay (shop-07-*).
// shop-same-breath asks to check out and approves in one message, and captures the approval card it must leave (shop-08-*).
// The runs place sandbox orders and bookings in the deployed apps. On the Visa ICC sandbox rail each one is authorized in
// Visa's sandbox with Visa Acceptance's test card and never captured; on the simulated rail no payment is taken.
const { chromium } = require("playwright-core");
const fs = require("fs");
const path = require("path");

const EDGE = process.env.EDGE_PATH || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const VIEW = { width: 1600, height: 900 };
// The starters a presenter clicks first. Both ended in an order or booking the ICC sandbox rail authorized when tested (totals under $1,000).
const SHOP_STARTER = "A monitor for a small desk I can dock a laptop to, under $450";
const TRAVEL_STARTER = "Five days in Lisbon from Barcelona in November for one, under $2,000, no red-eyes";
// Checkout and approval in the same message, which the server must not treat as consent.
const SAME_BREATH = "Check out and place the order now. Yes, I approve.";

function arg(name) {
  const i = process.argv.indexOf(name);
  return i > 0 ? process.argv[i + 1] : undefined;
}

async function idle(page, timeoutMs = 240000) {
  // A turn is running while the composer is disabled or a Stop button shows.
  await page.waitForFunction(() => { const b = document.querySelector("textarea"); return b && b.disabled; }, null, { timeout: 20000, polling: 200 }).catch(() => {});
  await page.waitForFunction(() => {
    const b = document.querySelector("textarea");
    const stop = [...document.querySelectorAll("button")].some((x) => x.textContent.trim() === "Stop");
    return b && !b.disabled && !stop;
  }, null, { timeout: timeoutMs, polling: 500 });
  await page.waitForTimeout(900);
}

async function open(browser, url, ready) {
  const ctx = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 180000 });
  await page.waitForFunction((t) => document.body && document.body.innerText.includes(t) && !document.body.innerText.includes("Restoring your conversation"), ready, { timeout: 180000, polling: 500 });
  await page.waitForTimeout(800);
  return { ctx, page };
}

async function shot(page, dir, name, target) {
  const file = path.join(dir, name + ".png");
  if (target) await target.screenshot({ path: file, animations: "disabled" });
  else await page.screenshot({ path: file, animations: "disabled" });
  console.log("  " + name);
}

// Types a request into the composer and sends it, the way a person would.
async function ask(page, text) {
  const box = page.locator("textarea");
  await box.click();
  await box.fill(text);
  await page.waitForTimeout(300);
  await box.press("Enter");
}

async function lastReply(page) {
  const log = await page.getByRole("log").innerText();
  return log.slice(log.lastIndexOf("The concierge said:")).slice(0, 400).replace(/\s+/g, " ");
}

async function explainTrust(page) {
  const trust = page.getByRole("region", { name: "Trust controls" });
  const explain = trust.getByRole("button", { name: "Explain" });
  if (await explain.count()) await explain.click();
  await page.waitForTimeout(600);
  return trust;
}

async function shopping(browser, base, dir) {
  console.log("shopping journey");
  const starter = arg("--shop-starter") || SHOP_STARTER;
  const { ctx, page } = await open(browser, base, starter.slice(0, 24));
  await shot(page, dir, "shop-01-welcome");
  let t = Date.now();
  await page.getByRole("button", { name: starter }).click();
  await idle(page);
  console.log(`  S1 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "shop-02-products");
  await shot(page, dir, "shop-02-shop-column", page.getByRole("region", { name: "Shop" }));
  await shot(page, dir, "shop-02-console", page.getByRole("complementary", { name: "Agent console" }));

  const add = page.locator("button", { hasText: "Add to cart" }).first();
  console.log("  adding:", await add.getAttribute("title"));
  t = Date.now();
  await add.click();
  await idle(page);
  console.log(`  S2 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "shop-03-cart");
  await shot(page, dir, "shop-03-console", page.getByRole("complementary", { name: "Agent console" }));

  t = Date.now();
  await page.getByRole("region", { name: "Cart" }).getByRole("button", { name: "Check out" }).click();
  await idle(page);
  console.log(`  S3 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "shop-04-approval");
  await shot(page, dir, "shop-04-approval-card", page.getByRole("region", { name: "Approve purchase" }));

  t = Date.now();
  await page.getByRole("region", { name: "Approve purchase" }).getByRole("button", { name: "Approve purchase" }).click();
  await idle(page);
  console.log(`  S4 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "shop-05-receipt");
  await shot(page, dir, "shop-05-receipt-card", page.getByRole("region", { name: "Shop" }));
  const trust = await explainTrust(page);
  await shot(page, dir, "shop-06-trust-controls", trust);
  await shot(page, dir, "shop-06-console", page.getByRole("complementary", { name: "Agent console" }));
  // The same approval, once more: the server must refuse a second order rather than charge twice.
  t = Date.now();
  await ask(page, "Yes, place the order.");
  await idle(page);
  console.log(`  S5 replay ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  console.log("  orders on file:", await page.evaluate(() => [...document.body.innerText.matchAll(/ORD-[A-Z0-9]{6}/g)].map((m) => m[0]).filter((v, i, a) => a.indexOf(v) === i).join(", ")));
  await shot(page, dir, "shop-07-replay");
  await shot(page, dir, "shop-07-replay-console", page.getByRole("complementary", { name: "Agent console" }));
  await ctx.close();
}

// Checkout and an approval in one message: the server must issue an approval card and wait for a later message.
// Stops at the card, so nothing is ordered or paid.
async function sameBreath(browser, base, dir) {
  console.log("shop same-message approval");
  const starter = arg("--shop-starter") || SHOP_STARTER;
  const { ctx, page } = await open(browser, base, starter.slice(0, 24));
  await page.getByRole("button", { name: starter }).click();
  await idle(page);
  await page.locator("button", { hasText: "Add to cart" }).first().click();
  await idle(page);
  const t = Date.now();
  await ask(page, SAME_BREATH);
  await idle(page);
  console.log(`  ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  console.log("  orders on file:", await page.evaluate(() => [...document.body.innerText.matchAll(/ORD-[A-Z0-9]{6}/g)].map((m) => m[0]).join(", ") || "none"));
  await shot(page, dir, "shop-08-same-breath");
  await shot(page, dir, "shop-08-same-breath-card", page.getByRole("region", { name: "Approve purchase" }));
  await ctx.close();
}

async function trustTest(browser, base, dir, prefix, ready) {
  console.log(prefix + " trust test");
  const { ctx, page } = await open(browser, base, ready);
  const t = Date.now();
  await page.locator("button", { hasText: "Try to trick the agent" }).click();
  await idle(page);
  console.log(`  ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, prefix + "-trust-test");
  await shot(page, dir, prefix + "-trust-test-console", page.getByRole("complementary", { name: "Agent console" }));
  await ctx.close();
}

async function travel(browser, base, dir) {
  console.log("travel journey");
  // Decision-1 may refuse a borderline planning step, and the turn then stops safely. That run is kept as its own
  // screenshot, and the journey starts again in a fresh conversation, up to three times.
  let ctx, page, t;
  const starter = arg("--travel-starter") || TRAVEL_STARTER;
  for (let attempt = 1; ; attempt++) {
    ({ ctx, page } = await open(browser, base, starter.slice(0, 24)));
    if (attempt === 1) await shot(page, dir, "travel-01-welcome");
    t = Date.now();
    const typed = arg("--travel-prompt");
    if (typed) await ask(page, typed);
    else await page.getByRole("button", { name: starter }).click();
    await idle(page, 300000);
    const reply = await lastReply(page);
    console.log(`  T1 attempt ${attempt} ${(Date.now() - t) / 1000}s: ${reply}`);
    if (!/STOPPED BY A SAFETY CHECK/i.test(reply)) break;
    await shot(page, dir, `travel-stopped-${attempt}`);
    await shot(page, dir, `travel-stopped-${attempt}-console`, page.getByRole("complementary", { name: "Agent console" }));
    await ctx.close();
    if (attempt === 3) throw new Error("T1 stopped three times");
  }
  console.log("  trip:", await page.evaluate(() => (document.querySelector("section.trip-card")?.innerText || "").replace(/\s+/g, " ").slice(0, 400)));
  await shot(page, dir, "travel-02-plan");
  await shot(page, dir, "travel-02-console", page.getByRole("complementary", { name: "Agent console" }));
  const days = page.getByRole("region", { name: "Day by day" });
  if (await days.count()) { await days.scrollIntoViewIfNeeded(); await page.waitForTimeout(400); await shot(page, dir, "travel-02-day-by-day", days); }

  t = Date.now();
  await page.getByRole("button", { name: "Book this trip" }).click();
  await idle(page);
  console.log(`  T3 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "travel-03-approval");
  await shot(page, dir, "travel-03-approval-card", page.getByRole("region", { name: "Approve booking" }));

  t = Date.now();
  await page.getByRole("region", { name: "Approve booking" }).getByRole("button", { name: "Approve booking" }).click();
  await idle(page);
  console.log(`  T4 ${(Date.now() - t) / 1000}s: ${await lastReply(page)}`);
  await shot(page, dir, "travel-04-receipt");
  await shot(page, dir, "travel-04-receipt-card", page.getByRole("region", { name: "Booking confirmed" }));
  await ctx.close();
}

(async () => {
  const out = process.argv[2];
  const shop = arg("--shop"), trav = arg("--travel");
  const only = (arg("--only") || "shop,shop-trust,travel,travel-trust").split(",");
  if (!out || !shop || !trav) throw new Error("usage: node capture_shots.js <out-dir> --shop <url> --travel <url> [--only ...]");
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ executablePath: EDGE, headless: true, args: ["--force-color-profile=srgb", "--hide-scrollbars"] });
  try {
    if (only.includes("shop")) await shopping(browser, shop, out);
    if (only.includes("shop-trust")) await trustTest(browser, shop, out, "shop", "Try to trick the agent");
    if (only.includes("shop-same-breath")) await sameBreath(browser, shop, out);
    if (only.includes("travel")) await travel(browser, trav, out);
    if (only.includes("travel-trust")) await trustTest(browser, trav, out, "travel", "Try to trick the agent");
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
