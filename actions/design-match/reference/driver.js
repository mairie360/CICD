/* Mairie360 mockup ("Maquette") driver.
 * Loaded by every screen of the artifact, right after <body>.
 * - Simulation mode (default): only adds the "Simulation | Maquette" switch.
 * - Frame mode (window.name = "m360-frame:<id>", set by maquette.html): freezes the clock, removes motion and
 *   the simulation chrome, replays the frame recipe from maquette/frames.js, then reports "ready" to the gallery.
 * A frame is always laid out in a 1440px wide viewport; content-only frames are cropped to <main> by the gallery. */
(function () {
  'use strict';
  var M = window.M360_MAQUETTE;
  if (!M) return;
  var PREFIX = 'm360-frame:';
  var id = String(window.name || '').indexOf(PREFIX) === 0 ? window.name.slice(PREFIX.length) : null;
  var file = (location.pathname.split('/').pop() || 'index.html');
  var screen = M.screens.filter(function (s) { return s.file === file || (s.aliases || []).indexOf(file) >= 0; })[0];

  if (!id) { addSwitch(); return; }

  var frame = M.frames.filter(function (f) { return f.id === id; })[0];
  var errors = [];
  var root = document.documentElement;
  root.setAttribute('data-m360-frame', id);

  /* Fixed clock: greetings, "today" markers and relative dates must not move between two captures. */
  var RealDate = Date;
  var FIXED = new RealDate(M.clock).getTime();
  window.Date = class extends RealDate {
    constructor() { if (arguments.length) super(...arguments); else super(FIXED); }
    static now() { return FIXED; }
  };

  /* `hold: true` frames keep the simulated loading on screen: long timers set by the page never fire. */
  var realTimeout = window.setTimeout.bind(window);
  if (frame && frame.hold) window.setTimeout = function (fn, ms) { return ms >= 250 ? 0 : realTimeout.apply(null, arguments); };

  var css = '*,*::before,*::after{animation-duration:.001s!important;animation-delay:0s!important;animation-iteration-count:1!important;' +
    'transition-duration:.001s!important;transition-delay:0s!important;caret-color:transparent!important;scroll-behavior:auto!important}' +
    'html{scrollbar-width:none}::-webkit-scrollbar{display:none}' +
    (M.hide || []).concat(screen && screen.hide || []).join(',') + '{display:none!important}';
  var st = document.createElement('style');
  st.id = 'm360-maquette-frame-css';
  st.textContent = css;
  (document.head || root).appendChild(st);

  function post(msg) { msg.m360Frame = id; try { parent.postMessage(msg, '*'); } catch (e) { /* standalone */ } }
  function sleep(ms) { return new Promise(function (r) { realTimeout(r, ms); }); }
  function visible(e) { var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; }
  /* Waits for the simulated loading to end: no visible skeleton or busy region left. */
  async function loaded(max) {
    for (var t = 0; t < max; t += 100) {
      if (![].some.call(document.querySelectorAll(M.busy), visible)) return;
      await sleep(100);
    }
    errors.push('still loading after ' + max + ' ms');
  }
  async function until(expr, max) {
    for (var t = 0; t < max; t += 100) { try { if ((0, eval)(expr)) return; } catch (e) { /* not there yet */ } await sleep(100); }
    throw new Error('never true: ' + expr);
  }
  function find(sel, text, nth, any) {
    /* `any` also reaches the hidden simulation controls, which stay the way to set a scenario. */
    var list = [].slice.call(document.querySelectorAll(sel)).filter(function (e) {
      var r = e.getBoundingClientRect();
      return any || (r.width > 0 && r.height > 0);
    });
    if (text != null) list = list.filter(function (e) {
      var t = (e.getAttribute('aria-label') || '') + ' ' + (e.innerText || e.textContent || '');
      return t.replace(/\s+/g, ' ').indexOf(text) >= 0;
    });
    var el = list[nth || 0];
    if (!el) throw new Error('not found: ' + sel + (text != null ? ' «' + text + '»' : ''));
    return el;
  }
  function fire(el, type, init) {
    var C = /^key/.test(type) ? KeyboardEvent : /^(mouse|click|pointer)/.test(type) ? MouseEvent : Event;
    el.dispatchEvent(new C(type, Object.assign({ bubbles: true, cancelable: true, view: window }, init || {})));
  }
  function setValue(el, value) {
    var proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value); /* also reaches React-controlled fields */
    fire(el, 'input'); fire(el, 'change');
  }
  var run = {
    click: function (s) { var el = find(s.click, s.text, s.nth, s.any); fire(el, 'pointerdown'); fire(el, 'mousedown'); fire(el, 'pointerup'); fire(el, 'mouseup'); el.click(); },
    fill: function (s) { var el = find(s.fill, null, s.nth); el.focus(); setValue(el, s.value); },
    key: function (s) { var el = s.key ? find(s.key) : document.activeElement || document.body; fire(el, 'keydown', { key: s.press }); fire(el, 'keyup', { key: s.press }); },
    js: function (s) { return (0, eval)(s.js); },
    wait: function (s) { return sleep(s.wait); },
    until: function (s) { return until(s.until, s.max || 5000); },
    loaded: function () { return loaded(8000); },
    blur: function () { if (document.activeElement) document.activeElement.blur(); }
  };
  /* Resolves once the DOM has stopped changing (simulated loadings, staged renders), or after `max` ms. */
  function quiet(idle, max) {
    return new Promise(function (resolve) {
      var t, obs = new MutationObserver(function () { clearTimeout(t); t = realTimeout(done, idle); });
      function done() { obs.disconnect(); clearTimeout(cap); clearTimeout(t); resolve(); }
      var cap = realTimeout(done, max);
      obs.observe(document.body, { childList: true, subtree: true, attributes: true, characterData: true });
      t = realTimeout(done, idle);
    });
  }
  /* Height the viewport lacks to show the whole page: the content element or one of its ancestors scrolls. */
  function overflow(el) {
    var extra = Math.max(0, root.scrollHeight - window.innerHeight);
    for (var e = el; e && e !== root; e = e.parentElement) extra = Math.max(extra, e.scrollHeight - e.clientHeight);
    return extra;
  }
  function resized() {
    return new Promise(function (resolve) {
      var t = realTimeout(resolve, 1200);
      window.addEventListener('resize', function () { clearTimeout(t); realTimeout(resolve, 60); }, { once: true });
    });
  }
  async function play() {
    await sleep(M.settle || 300);
    if (!(frame && frame.hold)) await loaded(8000);
    await quiet(350, 4000);
    if (!frame) errors.push('unknown frame id');
    var steps = frame && frame.steps || [];
    for (var i = 0; i < steps.length; i++) {
      var s = steps[i], kind = Object.keys(run).filter(function (k) { return k in s; })[0];
      try { await run[kind](s); } catch (e) { errors.push('step ' + (i + 1) + ': ' + (e && e.message || e)); }
      await sleep(s.then != null ? s.then : 180);
    }
    if (frame && !frame.keepFocus) run.blur();
    await quiet(300, frame && frame.live ? 600 : 3000);
    var contentSel = (screen && screen.content) || 'main';
    var content = document.querySelector(frame && frame.content || contentSel);
    if (!content) errors.push('content element not found: ' + contentSel);
    /* Page-like screens grow to their full height; overlays and app-like screens keep the base viewport. */
    if (content && screen && screen.grow && !(frame && frame.viewport)) {
      for (var pass = 0; pass < 3; pass++) {
        var extra = overflow(content);
        if (extra <= 0) break;
        post({ state: 'resize', height: window.innerHeight + extra });
        await resized();
        await quiet(200, 1000);
      }
    }
    var clip = { x: 0, y: 0, w: window.innerWidth, h: window.innerHeight };
    if (content && !(frame && frame.shell)) {
      var r = content.getBoundingClientRect();
      clip = { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
    }
    root.setAttribute(errors.length ? 'data-m360-frame-error' : 'data-m360-frame-ready', errors.join(' | ') || id);
    post({ state: errors.length ? 'error' : 'ready', errors: errors, viewport: { w: window.innerWidth, h: window.innerHeight }, clip: clip });
  }
  if (document.readyState === 'complete') play(); else window.addEventListener('load', play);

  /* Simulation mode: a discreet switch to the mockup gallery of this screen. */
  function addSwitch() {
    if (window.top !== window.self && /maquette\.html/.test(document.referrer || '')) return;
    var ready = function () {
      var s = document.createElement('style');
      s.textContent = '.m360-mode{position:fixed;right:16px;bottom:64px;z-index:9000;display:inline-flex;padding:3px;gap:2px;border-radius:999px;' +
        'background:#fff;border:1px solid #d8dce2;box-shadow:0 2px 12px rgb(23 32 51 / 12%);font:600 .75rem/1 "Geist",system-ui,sans-serif}' +
        '.m360-mode a,.m360-mode span{padding:7px 12px;border-radius:999px;color:#383f51;text-decoration:none}' +
        '.m360-mode span{background:#383f51;color:#fff}.m360-mode a:hover{background:#f1f6f5}.m360-mode a:focus-visible{outline:2px solid #2d786c;outline-offset:2px}' +
        '@media print{.m360-mode{display:none}}';
      document.head.appendChild(s);
      var nav = document.createElement('nav');
      nav.className = 'm360-mode';
      nav.setAttribute('aria-label', 'Mode de l’artefact');
      nav.innerHTML = '<span aria-current="page">Simulation</span><a href="maquette.html#' + (screen ? screen.key : '') + '">Maquette</a>';
      document.body.appendChild(nav);
    };
    if (document.body) ready(); else document.addEventListener('DOMContentLoaded', ready);
  }
})();
