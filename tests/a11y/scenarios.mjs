// Playwright scenarios of the RGAA engine (MAIR-318). Each one returns its failures
// ({ target, html, message }); criteria.yaml maps them to criteria as `scenario:<id>`.
// They run on a reached state, in this order: read-only DOM checks, then layout checks (each one
// restores the viewport and styles it changes), then keyboard and hover, which move the focus.

const DESKTOP = { width: 1280, height: 800 };

const dom = (fn, arg) => (page) => page.evaluate(fn, arg);

// --- Read-only DOM checks --------------------------------------------------------------------

const doctype = dom(() =>
  document.doctype?.name?.toLowerCase() === "html"
    ? []
    : [{ target: "html", html: "", message: "missing <!DOCTYPE html>" }],
);

const duplicateIds = dom(() => {
  const seen = new Map();
  for (const el of document.querySelectorAll("[id]")) {
    if (!el.id) continue;
    seen.set(el.id, [...(seen.get(el.id) ?? []), el]);
  }
  return [...seen.entries()]
    .filter(([, els]) => els.length > 1)
    .map(([id, els]) => window.__rgaa.failure(els[1], `id "${id}" is used ${els.length} times`));
});

const langFr = dom(() => {
  const lang = document.documentElement.getAttribute("lang") ?? "";
  return /^fr(-|$)/i.test(lang)
    ? []
    : [{ target: "html", html: `<html lang="${lang}">`, message: `default language is "${lang || "missing"}", the content is French` }];
});

const pageTitle = dom(() => {
  const title = document.title.trim();
  return title.length >= 3 && !/^(untitled|document|home|page|create next app)$/i.test(title)
    ? []
    : [{ target: "title", html: `<title>${title}</title>`, message: "the page title is missing or generic" }];
});

const PRESENTATIONAL = ["align", "bgcolor", "background", "cellpadding", "cellspacing", "valign", "hspace", "vspace"];
const presentationalAttrs = dom((attrs) => {
  const out = [];
  for (const el of document.body.querySelectorAll("*")) {
    if (el.closest("svg")) continue;
    if (["font", "center", "big", "strike", "tt", "basefont", "marquee", "blink"].includes(el.localName)) {
      out.push(window.__rgaa.failure(el, `presentational element <${el.localName}>`));
      continue;
    }
    const found = attrs.filter((a) => el.hasAttribute(a));
    if ((el.hasAttribute("width") || el.hasAttribute("height")) && !["img", "svg", "canvas", "video", "iframe", "input", "object", "embed", "source", "col", "colgroup"].includes(el.localName)) {
      found.push(el.hasAttribute("width") ? "width" : "height");
    }
    if (el.hasAttribute("border") && el.localName !== "table") found.push("border");
    if (found.length) out.push(window.__rgaa.failure(el, `presentational attribute(s): ${found.join(", ")}`));
  }
  return out;
}, PRESENTATIONAL);

const newWindow = dom(() =>
  [...document.querySelectorAll('a[target="_blank"], area[target="_blank"], form[target="_blank"]')]
    .filter((el) => {
      const text = `${el.textContent} ${el.getAttribute("aria-label") ?? ""} ${el.getAttribute("title") ?? ""} ${
        [...(el.getAttribute("aria-describedby") ?? "").split(/\s+/)].map((id) => document.getElementById(id)?.textContent ?? "").join(" ")
      }`;
      return !/nouvel(le)?\s+(onglet|fen[eê]tre)|new\s+(tab|window)/i.test(text);
    })
    .map((el) => window.__rgaa.failure(el, "opens a new window without saying so in its name or description")),
);

const decorativeSvg = dom(() =>
  [...document.querySelectorAll("svg")]
    .filter((svg) => !svg.parentElement?.closest("svg") && window.__rgaa.visible(svg))
    .filter((svg) => {
      const named = svg.getAttribute("role") === "img" && (svg.getAttribute("aria-label") || svg.getAttribute("aria-labelledby") || svg.querySelector(":scope > title"));
      return !named && svg.getAttribute("aria-hidden") !== "true" && !svg.closest('[aria-hidden="true"]');
    })
    .map((svg) => window.__rgaa.failure(svg, 'svg without role="img" and a name, nor aria-hidden="true"')),
);

const figureCaption = dom(() =>
  [...document.querySelectorAll('figure, [role="figure"]')]
    .filter((fig) => fig.querySelector("figcaption") || fig.getAttribute("role") === "figure")
    .filter((fig) => {
      const caption = fig.querySelector("figcaption")?.textContent.trim();
      const name = fig.getAttribute("aria-label") || (fig.getAttribute("aria-labelledby") && document.getElementById(fig.getAttribute("aria-labelledby"))?.textContent);
      return fig.getAttribute("role") === "figure" ? !name : caption && !(fig.getAttribute("aria-label") ?? "").includes(caption);
    })
    .map((fig) => window.__rgaa.failure(fig, 'figure with a caption: needs role="figure" and an aria-label repeating the caption')),
);

export const DATA_TABLES = 'table:not([role="presentation"]):not([role="none"]), [role="table"], [role="grid"]';

// 5.4: the title of a data table is associated with it: a non-empty <caption> as its first child, or
// a title, aria-label or aria-labelledby whose referenced elements hold text.
const tableTitle = dom((selector) =>
  [...document.querySelectorAll(selector)]
    .filter((t) => window.__rgaa.visible(t))
    .flatMap((t) => {
      const caption = t.querySelector(":scope > caption");
      if (caption && caption !== t.firstElementChild) return [window.__rgaa.failure(t, "the <caption> of a data table must be its first child")];
      const labelledby = (t.getAttribute("aria-labelledby") ?? "").trim();
      if (labelledby) {
        const text = labelledby.split(/\s+/).map((id) => document.getElementById(id)?.textContent.trim() ?? "").join("");
        return text ? [] : [window.__rgaa.failure(t, "aria-labelledby of a data table references no element with text")];
      }
      const named = caption?.textContent.trim() || t.getAttribute("aria-label")?.trim() || t.getAttribute("title")?.trim();
      return named ? [] : [window.__rgaa.failure(t, "data table without a title (caption, aria-labelledby or aria-label)")];
    }),
DATA_TABLES);

// 5.7 (tests 5.7.1 to 5.7.5): each header cell is associated with its data cells. A header applies to
// the whole column (its row holds only headers) or the whole row (first cell of its row): it then
// needs a unique id, a scope or a role rowheader / columnheader. Any other header applies to part of
// the table only: it needs a unique id, no scope nor role, and the data cells it heads list it in
// their headers attribute.
const headerAssociation = dom((selector) => {
  const out = [];
  for (const table of [...document.querySelectorAll(selector)].filter((t) => t.localName === "table" && window.__rgaa.visible(t))) {
    const rows = [...table.rows];
    const referenced = new Set(
      [...table.querySelectorAll("td[headers], th[headers]")].flatMap((c) => c.getAttribute("headers").trim().split(/\s+/)),
    );
    for (const row of rows) {
      const cells = [...row.cells];
      // A row of headers may start with an empty corner cell.
      const headerRow = cells.some((c) => c.localName === "th") && cells.filter((c) => c.localName !== "th").every((c) => !c.textContent.trim());
      cells.forEach((cell, index) => {
        if (cell.localName !== "th") return;
        const id = cell.id && document.querySelectorAll(`#${CSS.escape(cell.id)}`).length === 1 ? cell.id : "";
        const scope = cell.getAttribute("scope");
        const role = ["rowheader", "columnheader"].includes(cell.getAttribute("role")) ? cell.getAttribute("role") : "";
        if (headerRow || index === 0) {
          if (!id && !scope && !role) out.push(window.__rgaa.failure(cell, "header cell without a unique id, a scope nor a role rowheader / columnheader"));
          return;
        }
        if (scope || role) out.push(window.__rgaa.failure(cell, "header of part of the table only: no scope nor role rowheader / columnheader, use an id and headers"));
        else if (!id) out.push(window.__rgaa.failure(cell, "header of part of the table only without a unique id"));
        else if (!referenced.has(id)) out.push(window.__rgaa.failure(cell, `no data cell lists the header "${id}" in its headers attribute`));
      });
    }
  }
  return out.slice(0, 20);
}, DATA_TABLES);

const layoutTable = dom(() =>
  [...document.querySelectorAll('table[role="presentation"], table[role="none"]')]
    .filter((t) => window.__rgaa.visible(t))
    .filter((t) => t.querySelector("caption, th, thead, tfoot, [scope], [headers]") || t.hasAttribute("summary"))
    .map((t) => window.__rgaa.failure(t, "layout table with data table markup (caption, th, scope, headers)")),
);

const groupLegend = dom(() => [
  ...[...document.querySelectorAll("fieldset")]
    .filter((f) => window.__rgaa.visible(f))
    .filter((f) => !f.querySelector(":scope > legend")?.textContent.trim())
    .map((f) => window.__rgaa.failure(f, "fieldset without a legend")),
  ...[...document.querySelectorAll('[role="group"], [role="radiogroup"]')]
    .filter((g) => window.__rgaa.visible(g))
    .filter((g) => !(g.getAttribute("aria-label") || g.getAttribute("aria-labelledby")))
    .map((g) => window.__rgaa.failure(g, "group without a name (aria-labelledby or aria-label)")),
]);

const invalidFields = dom(() =>
  [...document.querySelectorAll('[aria-invalid="true"]')]
    .filter((field) => {
      const refs = `${field.getAttribute("aria-describedby") ?? ""} ${field.getAttribute("aria-errormessage") ?? ""}`.trim();
      return !refs || !refs.split(/\s+/).some((id) => document.getElementById(id)?.textContent.trim());
    })
    .map((field) => window.__rgaa.failure(field, "invalid field without an error message linked by aria-describedby or aria-errormessage")),
);

// Status messages (7.5), from what status-observer.js recorded while the steps ran: a live region
// inserted together with its text is never announced (failure); text that appeared outside any
// live region, without the focus moving into it nor a dialog opening, may be a status message
// that is not announced (review).
const statusMessages = dom(() => {
  const events = window.__rgaaStatus?.events() ?? [];
  const failures = [];
  const review = [];
  const seen = new Set();
  for (const event of events) {
    const key = `${event.kind}|${event.text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const quoted = event.text.length > 120 ? `${event.text.slice(0, 117)}...` : event.text;
    const item = window.__rgaa.failure(event.element, "");
    if (event.kind === "region-with-text") {
      failures.push({ ...item, message: `live region inserted with its message, so it is not announced (after step ${event.step + 1}): "${quoted}"` });
      continue;
    }
    const el = event.element;
    const focusedInside = el.isConnected && el.contains(document.activeElement);
    const inDialog = el.isConnected && el.closest('dialog, [role="dialog"], [role="alertdialog"], [aria-modal="true"]');
    if (focusedInside || inDialog || review.length >= 20) continue;
    review.push({ ...item, message: `text appeared after step ${event.step + 1} outside any live region (status message?): "${quoted}"` });
  }
  return { failures, review };
});

// --- Layout checks ---------------------------------------------------------------------------

async function settleLayout(page) {
  await page.waitForTimeout(150);
}

async function reflow320(page, { screenshot }) {
  // Back to the state's own size afterwards (a mobile state keeps its layout for the next checks).
  const before = page.viewportSize() ?? DESKTOP;
  // Same orientation as the state: a portrait (mobile) state turned landscape could close what it
  // opened (a drawer, a menu) and the checks after this one would run on another rendering.
  const portrait = before.height > before.width;
  const marks = () => page.evaluate(() => ({
    dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open]')].filter((el) => window.__rgaa.visible(el)).length,
    focus: document.activeElement?.outerHTML.slice(0, 200) ?? "",
  }));
  const reached = await marks();
  await page.setViewportSize({ width: 320, height: portrait ? Math.round((320 * before.height) / before.width) : 256 });
  await settleLayout(page);
  if (screenshot) await screenshot("mobile-320");
  const failures = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth <= width + 1) return [];
    const out = [...document.body.querySelectorAll("*")].filter((el) => {
      if (!window.__rgaa.visible(el)) return false;
      const box = el.getBoundingClientRect();
      if (box.right <= width + 1) return false;
      // Content allowed to scroll in its own container (data tables, code...).
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (["auto", "scroll"].includes(getComputedStyle(p).overflowX)) return false;
      }
      return true;
    });
    const outermost = out.filter((el) => !out.some((o) => o !== el && o.contains(el)));
    return outermost.slice(0, 20).map((el) => window.__rgaa.failure(el, `overflows a 320 px viewport (horizontal scroll of ${document.documentElement.scrollWidth}px)`));
  });
  await page.setViewportSize(before);
  await settleLayout(page);
  const after = await marks();
  if (after.dialogs === reached.dialogs && after.focus === reached.focus) return failures;
  // The page reacted to the resize: say so instead of letting the next checks run on a state
  // that is no longer the reached one.
  return {
    failures,
    review: [{ target: "html", html: "", message: `the 320 px reflow check changed the state (open dialogs ${reached.dialogs} -> ${after.dialogs}${after.focus === reached.focus ? "" : ", focus moved"}): the checks that follow ran on another rendering` }],
  };
}

async function withStyle(page, css, check) {
  const handle = await page.addStyleTag({ content: css });
  await settleLayout(page);
  try {
    return await check();
  } finally {
    await handle.evaluate((node) => node.remove());
    await settleLayout(page);
  }
}

const clippedText = (message) => (page) =>
  page.evaluate((m) => window.__rgaa.clipped().slice(0, 20).map((el) => window.__rgaa.failure(el, m)), message);

const zoom200 = (page) =>
  withStyle(page, "html { font-size: 200% !important; }", () => clippedText("text cut when the font size is doubled")(page));

const textSpacing = (page) =>
  withStyle(
    page,
    "* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; } p { margin-bottom: 2em !important; }",
    () => clippedText("text cut with the WCAG text spacing (line 1.5, letters 0.12em, words 0.16em)")(page),
  );

// Content locked to one orientation: rules under an `orientation` media query that hide or rotate
// elements of the page (a responsive layout change at a width breakpoint is not a lock).
const orientation = dom(() => {
  const out = [];
  const visit = (rules, media) => {
    for (const rule of rules) {
      if (rule instanceof CSSMediaRule) {
        visit(rule.cssRules, /orientation/i.test(rule.conditionText) ? rule.conditionText : media);
      } else if (media && rule instanceof CSSStyleRule) {
        const { display, visibility, transform, rotate } = rule.style;
        const locks = display === "none" || visibility === "hidden" || /rotate/i.test(transform) || (rotate && rotate !== "none");
        if (!locks) continue;
        let element = null;
        try {
          element = document.querySelector(rule.selectorText);
        } catch {
          continue;
        }
        if (element) out.push(window.__rgaa.failure(element, `"${rule.selectorText}" is hidden or rotated under @media ${media}`));
      }
    }
  };
  for (const sheet of document.styleSheets) {
    try {
      visit(sheet.cssRules, null);
    } catch {
      // Cross-origin stylesheet: not readable, axe css-orientation-lock still applies.
    }
  }
  return out;
});

// 13.8: content that moves or blinks for more than 5 s, started by itself, can be stopped. A running
// animation of a visible element that never stops or lasts more than 5 s, or an autoplaying video
// without controls, fails when it keeps moving with "reduce motion" (the context's setting) and the
// page offers no pause / stop control. One that only moves with motion allowed stops through the
// system setting: review, like one next to a pause control (it may not control that content).
// Loading indicators (spinners, skeletons, role status / progressbar, aria-busy) are not moving
// content to control. An animated image cannot be told from a still one: review.
const longAnimations = (page) =>
  page.evaluate(() => {
    const loading = (el) =>
      Boolean(el.closest('[role="status"], [role="progressbar"], [aria-busy="true"]')) ||
      [el, el.parentElement].some((e) => e && /spin|skeleton|loading|loader|progress/i.test(`${e.getAttribute("class") ?? ""} ${e.getAttribute("data-m360-component") ?? ""}`));
    const out = [];
    const seen = new Set();
    for (const animation of document.getAnimations()) {
      const el = animation.effect?.target;
      if (!(el instanceof Element) || seen.has(el) || !window.__rgaa.visible(el) || animation.playState !== "running" || loading(el)) continue;
      const timing = animation.effect.getComputedTiming();
      const total = timing.iterations === Infinity ? Infinity : (timing.duration || 0) * timing.iterations;
      if (total <= 5000) continue;
      seen.add(el);
      el.dataset.rgaaMoving = String(out.length);
      out.push({ ...window.__rgaa.failure(el, ""), forever: timing.iterations === Infinity, seconds: Math.round(total / 1000) });
    }
    return out;
  });

async function movingContent(page) {
  await page.waitForTimeout(100);
  const reduced = await longAnimations(page);
  await page.emulateMedia({ reducedMotion: "no-preference" });
  try {
    await page.waitForTimeout(150);
    const allowed = await longAnimations(page);
    return await page.evaluate(({ reduced, allowed }) => {
      document.querySelectorAll("[data-rgaa-moving]").forEach((el) => delete el.dataset.rgaaMoving);
      const failures = [];
      const review = [];
      const text = (s) => (s ?? "").replace(/\s+/g, " ").trim().toLowerCase();
      const control = [...document.querySelectorAll('button, [role="button"], input[type="button"]')].some(
        (b) => window.__rgaa.visible(b) && /pause|stop|arr[eê]ter|suspendre/.test(text(`${b.textContent} ${b.getAttribute("aria-label") ?? ""} ${b.getAttribute("title") ?? ""}`)),
      );
      const what = (a) => (a.forever ? "animation that never stops" : `animation of ${a.seconds} s`);
      const keeps = new Set(reduced.map((a) => a.target));
      for (const a of reduced) {
        const { forever, seconds, ...item } = a;
        if (control) review.push({ ...item, message: `${what(a)}; a pause / stop control exists: does it control it?` });
        else failures.push({ ...item, message: `${what(a)} with no way to pause it, even with reduced motion` });
      }
      for (const a of allowed.filter((x) => !keeps.has(x.target))) {
        const { forever, seconds, ...item } = a;
        if (review.length < 20) review.push({ ...item, message: `${what(a)} that stops only with the system setting "reduce motion": is there another way to pause it?` });
      }
      for (const video of document.querySelectorAll("video[autoplay]")) {
        if (!window.__rgaa.visible(video) || video.controls) continue;
        const item = window.__rgaa.failure(video, control ? "video that plays by itself; a pause / stop control exists: does it control it?" : "video that plays by itself without controls");
        (control ? review : failures).push(item);
      }
      for (const img of document.querySelectorAll('img[src*=".gif" i], img[src^="data:image/gif" i], img[src*=".apng" i], img[src*=".webp" i]')) {
        if (window.__rgaa.visible(img) && img.naturalWidth > 1 && review.length < 20) review.push(window.__rgaa.failure(img, "image that may be animated: does it move for more than 5 s?"));
      }
      return { failures: failures.slice(0, 20), review };
    }, { reduced, allowed });
  } finally {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.waitForTimeout(100);
  }
}

// --- Keyboard and hover (they move the focus) -------------------------------------------------

// Walks the page with Tab and records three verdicts at once. Results are memoized per page so
// that the three scenarios share one walk.
async function keyboardWalk(page) {
  const prepared = await page.evaluate(() => {
    const modal = window.__rgaa.modalRoot();
    if (modal) modal.dataset.rgaaModal = "";
    // Start the walk at the top of the page (of the open modal, where a user's focus is). blur()
    // is not enough: Chromium resumes Tab from the element the steps focused last.
    const start = document.createElement("span");
    start.tabIndex = -1;
    start.dataset.rgaaStart = "";
    (modal ?? document.body).prepend(start);
    start.focus();
    const list = window.__rgaa.tabbables();
    list.forEach((el, i) => {
      el.dataset.rgaaTab = String(i);
      el.dataset.rgaaStyle = window.__rgaa.focusStyle(el);
    });
    return list.length;
  });
  const visits = [];
  // Tab through one full cycle: until the focus has left the page (body / browser UI) twice, the
  // second time after wrapping around (a modal can only be escaped backwards). The page can hold Tab
  // stops tabbables() does not count (Chromium makes scroll containers without focusable content
  // focusable), so the bound leaves room for them before concluding to a trap.
  const max = Math.min(prepared * 2 + 20, 400);
  let exits = 0;
  for (let i = 0; i < max; i += 1) {
    // One exit per move from the page to the outside, however many Tab stops the browser UI takes.
    if (visits.length > 0 && !visits.at(-1).failure && (visits.length === 1 || visits.at(-2).failure)) exits += 1;
    if (exits === 2) break;
    await page.keyboard.press("Tab");
    visits.push(
      await page.evaluate(() => {
        const el = document.activeElement;
        const modal = document.querySelector("[data-rgaa-modal]");
        // Focus outside the keyboard scope: on the body / browser UI, or behind the open modal.
        const outside = !el || el === document.body || (modal !== null && !modal.contains(el));
        if (!el || el === document.body) return { index: null, outside };
        const style = window.__rgaa.focusStyle(el);
        const ring = getComputedStyle(el, ":focus-visible");
        return {
          outside,
          index: el.dataset.rgaaTab ?? null,
          failure: window.__rgaa.failure(el, ""),
          visible: style !== el.dataset.rgaaStyle || (ring.outlineStyle !== "none" && parseFloat(ring.outlineWidth) > 0),
          skip: el.localName === "a" && (el.getAttribute("href") ?? "").startsWith("#") && window.__rgaa.visible(el)
            ? document.getElementById(decodeURIComponent(el.getAttribute("href").slice(1))) !== null
            : false,
        };
      }),
    );
  }
  const modal = await page.evaluate(() => {
    const root = document.querySelector("[data-rgaa-modal]");
    const failure = root ? window.__rgaa.failure(root, "") : null;
    delete root?.dataset.rgaaModal;
    document.querySelector("[data-rgaa-start]")?.remove();
    document.querySelectorAll("[data-rgaa-tab]").forEach((el) => {
      delete el.dataset.rgaaTab;
      delete el.dataset.rgaaStyle;
    });
    return failure;
  });
  return { count: prepared, visits, modal };
}

const walks = new WeakMap();
const walk = (page) => {
  if (!walks.has(page)) walks.set(page, keyboardWalk(page));
  return walks.get(page);
};

// Keyboard trap: the focus keeps cycling inside part of the scope and never gets out of it, while
// other controls are never reached. Leaving the scope (body, browser UI) is the normal way out.
async function keyboard(page) {
  const { count, visits, modal } = await walk(page);
  if (count === 0) return [];
  const reached = new Set(visits.map((v) => v.index).filter((i) => i !== null));
  if (reached.size >= count) return [];
  // An open modal that lets the focus out is a broken dialog (modal-focus, 7.1), not a trap.
  if (visits.some((v) => v.outside)) return [];
  if (modal) return [];
  // Focus stuck on a few elements while others were never reached.
  const tail = visits.slice(-Math.min(visits.length, 5)).filter((v) => v.failure);
  const stuck = [...new Map(tail.map((v) => [v.failure.target, v.failure])).values()];
  return stuck.map((f) => ({ ...f, message: `keyboard focus loops here: ${reached.size} of ${count} focusable elements reached with Tab` }));
}

// An open modal dialog must keep the keyboard focus inside it (WAI-ARIA dialog pattern, 7.1).
async function modalFocus(page) {
  const { visits, modal } = await walk(page);
  if (!modal) return [];
  const escaped = visits.find((v) => v.outside && v.failure);
  return escaped
    ? [{ ...modal, message: `the keyboard focus leaves the open modal dialog with Tab (reaches ${escaped.failure.target})` }]
    : [];
}

async function focusVisible(page) {
  const { visits } = await walk(page);
  const seen = new Set();
  return visits
    .filter((v) => v.failure && !v.visible && !seen.has(v.failure.target) && seen.add(v.failure.target))
    .map((v) => ({ ...v.failure, message: "no visible change when this element gets the keyboard focus" }));
}

async function skipLink(page) {
  const { count, visits } = await walk(page);
  if (count === 0) return [];
  // Nothing to bypass when the keyboard already starts in the main content (a login form alone on
  // its page): a skip link is only required in front of repeated blocks (header, navigation).
  const startsInMain = await page.evaluate(() => Boolean(window.__rgaa.tabbables()[0]?.closest('main, [role="main"]')));
  if (startsInMain) return [];
  return visits[0]?.skip
    ? []
    : [{ ...(visits[0]?.failure ?? { target: "body", html: "" }), message: "the first focusable element is not a visible skip link to the main content" }];
}

// Hovers each tabbable element and checks what appears: dismissable with Escape and kept while
// the pointer moves onto it (10.13), and also shown on keyboard focus (12.11).
async function hoverContent(page) {
  const count = await page.evaluate(() => {
    const list = window.__rgaa.tabbables().slice(0, 40);
    list.forEach((el, i) => (el.dataset.rgaaHover = String(i)));
    return list.length;
  });
  const visibleSet = () =>
    page.evaluate(() => [...document.body.querySelectorAll("*")].filter((el) => window.__rgaa.visible(el)).map((el) => window.__rgaa.target(el)));
  const failures = [];
  for (let i = 0; i < count; i += 1) {
    const trigger = page.locator(`[data-rgaa-hover="${i}"]`);
    await page.mouse.move(0, 0);
    await page.waitForTimeout(100);
    const before = new Set(await visibleSet());
    if (!(await trigger.isVisible())) continue;
    await trigger.hover({ timeout: 2000 }).catch(() => {});
    await page.waitForTimeout(300);
    const appeared = (await visibleSet()).filter((t) => !before.has(t));
    if (appeared.length === 0) continue;
    const triggerFailure = await trigger.evaluate((el) => window.__rgaa.failure(el, ""));
    const popup = appeared[0];
    const box = await page.locator(popup).first().boundingBox().catch(() => null);
    if (box) {
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 5 });
      await page.waitForTimeout(200);
      if (!(await page.locator(popup).first().isVisible().catch(() => false))) {
        failures.push({ ...triggerFailure, message: "content shown on hover disappears when the pointer moves onto it" });
      }
    }
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    if (await page.locator(popup).first().isVisible().catch(() => false)) {
      failures.push({ ...triggerFailure, message: "content shown on hover is not dismissed with Escape" });
    }
    await page.mouse.move(0, 0);
    await page.waitForTimeout(150);
    await trigger.focus().catch(() => {});
    await page.waitForTimeout(300);
    if (!(await page.locator(popup).first().isVisible().catch(() => false))) {
      failures.push({ ...triggerFailure, message: "content shown on hover is not shown on keyboard focus" });
    }
    await trigger.blur().catch(() => {});
  }
  await page.evaluate(() => document.querySelectorAll("[data-rgaa-hover]").forEach((el) => delete el.dataset.rgaaHover));
  return failures;
}

// Order matters: see the header.
export const SCENARIOS = {
  doctype,
  "duplicate-ids": duplicateIds,
  "lang-fr": langFr,
  "page-title": pageTitle,
  "presentational-attrs": presentationalAttrs,
  "new-window": newWindow,
  "decorative-svg": decorativeSvg,
  "figure-caption": figureCaption,
  "table-title": tableTitle,
  "header-association": headerAssociation,
  "layout-table": layoutTable,
  "group-legend": groupLegend,
  "invalid-fields": invalidFields,
  "status-messages": statusMessages,
  "reflow-320": reflow320,
  "zoom-200": zoom200,
  "text-spacing": textSpacing,
  orientation,
  "moving-content": movingContent,
  keyboard,
  "modal-focus": modalFocus,
  "focus-visible": focusVisible,
  "skip-link": skipLink,
  "hover-content": hoverContent,
};
