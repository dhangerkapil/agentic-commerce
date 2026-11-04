// Deterministic, beat-driven animation runtime for the video scenes.
// Elements declare animations in HTML; the renderer calls __init(timeline) once and __seek(t) before every frame.
//   data-in="fade-up"  data-at="beat+0.4"  data-dur="0.7"       entrance (CSS keyframes in base.css)
//   data-out="beat+3"  data-out-anim="fade-out" data-out-dur="0.5" exit
//   data-count="235" data-count-at="beat+0.2" data-count-dur="1.2" data-dec="0" data-pre="" data-suf=" ms"
//   data-type-at="beat+0.5" data-cps="45"                            typewriter (text content revealed over time)
//   data-icon="FaRobot"                                              inline SVG from icons.js
// Time specs: "beat", "beat+0.5", "beat-0.3", "beat@end", "beat@end-0.4" or a number of seconds.
(function () {
  const EASE = "cubic-bezier(.2,.75,.2,1)";
  const state = { beats: {}, duration: 0, counters: [], typers: [], hooks: [] };
  window.__scene = state;

  function resolve(spec) {
    if (spec == null || spec === "") return 0;
    if (/^-?\d+(\.\d+)?$/.test(spec)) return parseFloat(spec);
    const e = /^end([+-]\d+(\.\d+)?)?$/.exec(spec.trim());
    if (e) return state.duration + (e[1] ? parseFloat(e[1]) : 0);
    // "beat%0.4" is 40% of the way through the beat's narration, so a visual can land on a phrase inside a sentence.
    const f = /^([\w-]+)%(\d+(\.\d+)?)([+-]\d+(\.\d+)?)?$/.exec(spec.trim());
    if (f && state.beats[f[1]]) {
      const b = state.beats[f[1]];
      return b.start + parseFloat(f[2]) * (b.end - b.start) + (f[4] ? parseFloat(f[4]) : 0);
    }
    // "beat~a team chat" is where that phrase starts in the beat's text, estimated from its character position.
    const p = /^([\w-]+)~(.+?)(\s[+-]\d+(\.\d+)?)?$/.exec(spec.trim());
    if (p && state.beats[p[1]] && state.beats[p[1]].text) {
      const b = state.beats[p[1]], i = b.text.indexOf(p[2]);
      if (i < 0) throw new Error("phrase not in beat " + p[1] + ": " + p[2]);
      return b.start + (i / b.text.length) * (b.end - b.start) + (p[3] ? parseFloat(p[3]) : 0);
    }
    const m = /^([\w-]+)(@end)?([+-]\d+(\.\d+)?)?$/.exec(spec.trim());
    if (!m || !state.beats[m[1]]) throw new Error("unknown time spec " + spec);
    const b = state.beats[m[1]];
    return (m[2] ? b.end : b.start) + (m[3] ? parseFloat(m[3]) : 0);
  }
  window.__at = resolve;

  const ease = (x) => (x <= 0 ? 0 : x >= 1 ? 1 : 1 - Math.pow(1 - x, 3));

  window.__init = function (timeline) {
    state.beats = timeline.beats;
    state.duration = timeline.duration;
    document.documentElement.style.setProperty("--scene-duration", timeline.duration + "s");
    if (window.ICONS) document.querySelectorAll("[data-icon]").forEach((el) => { el.innerHTML = window.ICONS[el.dataset.icon] || ""; });
    // Drawn paths dash exactly their own length, so they are invisible before the draw starts and whole when it ends.
    document.querySelectorAll('path[data-in="draw"]').forEach((p) => {
      const len = Math.ceil(p.getTotalLength()) + 2;
      p.style.strokeDasharray = `${len} ${len}`;
      p.style.setProperty("--len", len);
    });
    document.querySelectorAll("[data-in], [data-out]").forEach((el) => {
      const parts = [];
      if (el.dataset.in) parts.push(`${el.dataset.in} ${parseFloat(el.dataset.dur || 0.7)}s ${el.dataset.ease || EASE} ${resolve(el.dataset.at)}s both`);
      if (el.dataset.out) parts.push(`${el.dataset.outAnim || "fade-out"} ${parseFloat(el.dataset.outDur || 0.5)}s ease-in ${resolve(el.dataset.out)}s forwards`);
      el.style.animation = parts.join(", ");
    });
    state.counters = [...document.querySelectorAll("[data-count]")].map((el) => ({
      el, to: parseFloat(el.dataset.count), from: parseFloat(el.dataset.from || 0), at: resolve(el.dataset.countAt),
      dur: parseFloat(el.dataset.countDur || 1.2), dec: parseInt(el.dataset.dec || 0, 10), pre: el.dataset.pre || "", suf: el.dataset.suf || "",
      sep: el.dataset.sep !== "none",
    }));
    state.typers = [...document.querySelectorAll("[data-type-at]")].map((el) => ({
      el, full: el.textContent, at: resolve(el.dataset.typeAt), cps: parseFloat(el.dataset.cps || 40), caret: el.dataset.caret !== "none",
    }));
    state.typers.forEach((t) => { t.el.textContent = ""; });
    if (window.__setup) window.__setup(state, resolve);
    window.__seek(0);
    return { duration: state.duration, animations: document.getAnimations().length };
  };

  window.__seek = function (t) {
    for (const a of document.getAnimations()) {
      if (a.playState !== "paused") a.pause();
      a.currentTime = t * 1000;
    }
    for (const c of state.counters) {
      const v = c.from + (c.to - c.from) * ease((t - c.at) / c.dur);
      const txt = c.sep ? v.toLocaleString("en-US", { minimumFractionDigits: c.dec, maximumFractionDigits: c.dec }) : v.toFixed(c.dec);
      c.el.textContent = c.pre + txt + c.suf;
    }
    for (const ty of state.typers) {
      const n = Math.max(0, Math.min(ty.full.length, Math.floor((t - ty.at) * ty.cps)));
      const typing = t >= ty.at && n < ty.full.length;
      ty.el.textContent = ty.full.slice(0, n);
      ty.el.classList.toggle("typing", ty.caret && typing);
    }
    for (const h of state.hooks) h(t);
  };
})();
