/* MAIR-1390: injected into every captured page (artifact and front). It is the front-side twin of the
 * artifact's maquette/driver.js: same step grammar (click {click, text?, nth?, any?} · fill {fill, value} ·
 * key {key?, press} · js {js} · wait {wait} · until {until, max?} · loaded · blur), same settling (busy
 * regions, DOM quiet), same growth of page-like screens, plus the measures the report compares (texts and
 * their computed style, --mairie-* variables). No dependency: it runs in any page. */
(function () {
  'use strict';
  if (window.__designMatch) return;
  var realTimeout = window.setTimeout.bind(window);
  function sleep(ms) { return new Promise(function (resolve) { realTimeout(resolve, ms); }); }
  function visible(element) {
    var rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== 'hidden';
  }
  async function loaded(busy, max) {
    for (var t = 0; t < max; t += 100) {
      if (!busy || ![].some.call(document.querySelectorAll(busy), visible)) return null;
      await sleep(100);
    }
    return 'still loading after ' + max + ' ms';
  }
  function quiet(idle, max) {
    return new Promise(function (resolve) {
      var timer;
      var observer = new MutationObserver(function () { clearTimeout(timer); timer = realTimeout(done, idle); });
      function done() { observer.disconnect(); clearTimeout(cap); clearTimeout(timer); resolve(); }
      var cap = realTimeout(done, max);
      observer.observe(document.body, { childList: true, subtree: true, attributes: true, characterData: true });
      timer = realTimeout(done, idle);
    });
  }
  function find(selector, text, nth, any) {
    var list = [].slice.call(document.querySelectorAll(selector)).filter(function (element) { return any || visible(element); });
    if (text != null) list = list.filter(function (element) {
      var label = (element.getAttribute('aria-label') || '') + ' ' + (element.innerText || element.textContent || '');
      return label.replace(/\s+/g, ' ').indexOf(text) >= 0;
    });
    var found = list[nth || 0];
    if (!found) throw new Error('not found: ' + selector + (text != null ? ' «' + text + '»' : ''));
    return found;
  }
  function fire(element, type, init) {
    var Kind = /^key/.test(type) ? KeyboardEvent : /^(mouse|click)/.test(type) ? MouseEvent : /^pointer/.test(type) && window.PointerEvent ? PointerEvent : Event;
    element.dispatchEvent(new Kind(type, Object.assign({ bubbles: true, cancelable: true, view: window }, init || {})));
  }
  function setValue(element, value) {
    var proto = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : element instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(element, value);
    fire(element, 'input'); fire(element, 'change');
  }
  var run = {
    click: function (step) { var element = find(step.click, step.text, step.nth, step.any); fire(element, 'pointerdown'); fire(element, 'mousedown'); fire(element, 'pointerup'); fire(element, 'mouseup'); element.click(); },
    fill: function (step) { var element = find(step.fill, null, step.nth); element.focus(); setValue(element, step.value); },
    key: function (step) { var element = step.key ? find(step.key) : document.activeElement || document.body; fire(element, 'keydown', { key: step.press }); fire(element, 'keyup', { key: step.press }); },
    js: function (step) { return (0, eval)(step.js); },
    wait: function (step) { return sleep(step.wait); },
    until: async function (step) {
      for (var t = 0; t < (step.max || 5000); t += 100) { try { if ((0, eval)(step.until)) return; } catch (e) { /* not yet */ } await sleep(100); }
      throw new Error('never true: ' + step.until);
    },
    loaded: function () { return null; },
    blur: function () { if (document.activeElement) document.activeElement.blur(); },
  };
  /** Settles the page, replays the steps; returns the errors met. */
  async function play(options) {
    var errors = [];
    await sleep(options.settle || 300);
    if (!options.hold) { var late = await loaded(options.busy, 8000); if (late) errors.push(late); }
    await quiet(350, 4000);
    var steps = options.steps || [];
    for (var i = 0; i < steps.length; i++) {
      var step = steps[i];
      var kind = Object.keys(run).filter(function (k) { return k in step; })[0];
      try {
        if (!kind) throw new Error('unknown step ' + JSON.stringify(step));
        if (kind === 'loaded') { var still = await loaded(options.busy, 8000); if (still) throw new Error(still); } else await run[kind](step);
      } catch (error) { errors.push('step ' + (i + 1) + ': ' + (error && error.message || error)); }
      await sleep(step.then != null ? step.then : 180);
    }
    if (!options.keepFocus) run.blur();
    await quiet(300, 3000);
    if (document.fonts && document.fonts.ready) await document.fonts.ready;
    return errors;
  }
  /** Height the viewport lacks to show the content element whole (it, or an ancestor, scrolls). */
  function overflow(selector) {
    var root = document.documentElement;
    var element = document.querySelector(selector);
    var extra = Math.max(0, root.scrollHeight - window.innerHeight);
    for (var e = element; e && e !== root; e = e.parentElement) extra = Math.max(extra, e.scrollHeight - e.clientHeight);
    return extra;
  }
  function clip(selector, shell) {
    if (shell) return { x: 0, y: 0, w: window.innerWidth, h: window.innerHeight };
    var element = document.querySelector(selector);
    if (!element) return null;
    var rect = element.getBoundingClientRect();
    return { x: Math.round(rect.left), y: Math.round(rect.top), w: Math.round(rect.width), h: Math.round(rect.height) };
  }
  function firstFamily(value) { return String(value || '').split(',')[0].replace(/["']/g, '').trim().toLowerCase(); }
  /** Every visible text of the region with its computed style and the lib component that renders it. */
  function measure(region) {
    var texts = [];
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    for (var element = walker.currentNode; element; element = walker.nextNode()) {
      var own = '';
      for (var child = element.firstChild; child; child = child.nextSibling) if (child.nodeType === 3) own += child.nodeValue;
      own = own.replace(/\s+/g, ' ').trim();
      if (!own || !visible(element)) continue;
      var rect = element.getBoundingClientRect();
      if (region && (rect.right <= region.x || rect.bottom <= region.y || rect.left >= region.x + region.w || rect.top >= region.y + region.h)) continue;
      var style = getComputedStyle(element);
      var marked = element.closest('[data-m360-component]');
      texts.push({
        text: own.slice(0, 200),
        box: { x: Math.round(rect.left - (region ? region.x : 0)), y: Math.round(rect.top - (region ? region.y : 0)), w: Math.round(rect.width), h: Math.round(rect.height) },
        style: { 'font-family': firstFamily(style.fontFamily), 'font-size': style.fontSize, 'font-weight': style.fontWeight, 'line-height': style.lineHeight, color: style.color, 'letter-spacing': style.letterSpacing },
        component: marked ? marked.getAttribute('data-m360-component').split(/\s+/)[0] : null,
      });
    }
    return texts;
  }
  /** The --mairie-* custom properties the page's own stylesheets declare, with their computed value. */
  function variables() {
    var names = {};
    [].forEach.call(document.styleSheets, function (sheet) {
      var rules; try { rules = sheet.cssRules; } catch (e) { return; }
      (function walk(list) {
        [].forEach.call(list || [], function (rule) {
          if (rule.style) for (var i = 0; i < rule.style.length; i++) if (/^--mairie-/.test(rule.style[i])) names[rule.style[i]] = true;
          if (rule.cssRules) walk(rule.cssRules);
        });
      })(rules);
    });
    // Read on <body>: it inherits the variables of :root, and the lib declares some on `body.mairie-ui`.
    var computed = getComputedStyle(document.body);
    var probe = document.createElement('span');
    probe.style.position = 'absolute';
    probe.style.visibility = 'hidden';
    // The capture gives every element a 1 ms transition: without this, each colour set on the probe is read at the
    // start of its transition, so every variable came out as the text colour of the page.
    probe.style.setProperty('transition', 'none', 'important');
    document.body.appendChild(probe);
    var out = {};
    Object.keys(names).sort().forEach(function (name) { out[name] = normalize(probe, computed.getPropertyValue(name).trim()); });
    probe.remove();
    return out;
  }
  // The same value written two ways (#fff and #ffffff, a shadow colour in hex or rgb(), 0s and 0ms) is one value:
  // the browser's own serialization is compared, not the text of the sheets.
  function normalize(probe, value) {
    if (!value) return value;
    var time = /^(-?[\d.]+)(m?s)$/.exec(value);
    if (time) return (parseFloat(time[1]) * (time[2] === 's' ? 1000 : 1)) + 'ms';
    var property = CSS.supports('color', value) ? 'color' : CSS.supports('box-shadow', value) ? 'box-shadow' : null;
    if (!property) return value;
    probe.style.setProperty(property, value);
    var serialized = getComputedStyle(probe).getPropertyValue(property);
    probe.style.removeProperty(property);
    return serialized || value;
  }
  window.__designMatch = { play: play, overflow: overflow, clip: clip, measure: measure, variables: variables, quiet: quiet };
})();
