// Writes scenes/icons.js (window.ICONS, inline Lucide SVGs from react-icons), so scene pages need no network or build step.
// Usage: node gen_assets.js   (NODE_PATH must reach react, react-dom and react-icons)
const fs = require("fs");
const path = require("path");
const React = require("react");
const ReactDOMServer = require("react-dom/server");
const lu = require("react-icons/lu");

const NAMES = [
  "LuSparkles", "LuUsers", "LuUser", "LuUserCheck", "LuBot", "LuShieldCheck", "LuShield", "LuShieldQuestion", "LuShieldAlert",
  "LuScale", "LuRepeat", "LuArrowLeftRight", "LuArrowRight", "LuCheck", "LuX", "LuLock", "LuClock", "LuTimer", "LuZap",
  "LuTriangleAlert", "LuCircleCheck", "LuCircleX", "LuBan", "LuBadgeCheck", "LuTrendingUp", "LuBriefcase", "LuLandmark",
  "LuFileCheck", "LuReceipt", "LuReceiptText", "LuScrollText", "LuStamp", "LuHandshake", "LuGauge", "LuSplit", "LuChartColumn",
  "LuRoute", "LuNetwork", "LuWorkflow", "LuDatabase", "LuKeyRound", "LuActivity", "LuCloud", "LuServer", "LuServerCog",
  "LuShoppingCart", "LuShoppingBag", "LuStore", "LuLaptop", "LuPlane", "LuHotel", "LuMapPin", "LuCalendarDays", "LuTicket",
  "LuCreditCard", "LuWallet", "LuBanknote", "LuMessageSquare", "LuMessageSquareText", "LuMessagesSquare", "LuSend",
  "LuMousePointerClick", "LuHourglass", "LuHistory", "LuRefreshCw", "LuRotateCcw", "LuListChecks", "LuClipboardCheck",
  "LuPresentation", "LuLightbulb", "LuRocket", "LuCloudUpload", "LuFlaskConical", "LuBug", "LuSearchCheck", "LuEye",
  "LuFingerprint", "LuIdCard", "LuGlobe", "LuPlug", "LuLayers", "LuBlocks", "LuCpu", "LuBrain", "LuWandSparkles",
  "LuCircleHelp", "LuMessageCircleQuestion", "LuPackage", "LuPackageCheck", "LuCircleDollarSign", "LuBadgeDollarSign",
  "LuFileSignature", "LuSignature", "LuPenLine", "LuCircleSlash", "LuCircleDashed", "LuCircleDot", "LuWifiOff", "LuUnplug",
  "LuCalculator", "LuCoins", "LuTarget", "LuStar", "LuGitMerge", "LuGitFork", "LuInbox", "LuAppWindow", "LuMonitorSmartphone",
];
const out = {}, missing = [];
for (const name of NAMES) {
  if (!lu[name]) { missing.push(name); continue; }
  out[name] = ReactDOMServer.renderToStaticMarkup(React.createElement(lu[name], { size: "1em", color: "currentColor" }));
}
fs.writeFileSync(path.join(__dirname, "scenes", "icons.js"), "window.ICONS = " + JSON.stringify(out) + ";\n");
console.log("icons:", Object.keys(out).length, missing.length ? `missing: ${missing.join(", ")}` : "");
