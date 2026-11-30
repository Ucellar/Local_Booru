// Local Booru (v5.44.117) — the one reader of the program (webui/pages/reader.py; the owner's approved mockup B «Одна
// читалка»): the downloaded manga, the downloaded manhwa and the chapters of a site read without downloading them, on
// the computer and on the phone.  Until then six readers had their own scripts (booru.js for the manga, manhwa.js for
// the strip, online.js for the pages one at a time, phone.js for the phone's manga).
//
// «По страницам»: one page at a time — its left or right half (the phone: its sides; the middle shows and hides the
// panels), ← → (right to left — ← goes on), Space / PageDown — on, PageUp — back, Shift+← → — the chapter, Home / End —
// the first and the last page; a swipe and the slider on the phone; a double click — ×2.5 where it was made, then the
// page is dragged (the phone: a double tap in the middle — its sides turn a page at each tap, however quick); the next
// pages are asked ahead; «Лента страниц» under the page, beside it or none; after the last
// page — one screen «Глава закончилась» (→ or Space — the next chapter, ← — the last page again).  The address keeps
// the page (?p=), the place goes to the program a moment after a turn; «назад» from the first page — the chapter
// before, at its last page.
// «Прокруткой»: the strip of «Манхва» — the place found again (a page and a part of it), the chapter at the top
// followed by the panel and the address, a chapter read to its end ticked, the next chapter brought below by itself
// with the words between the chapters, the panel hiding while the strip is read down; ↑ ↓ Space scroll, Shift+← → —
// the chapter, Home / End — the start and the end of the chapter.
// The way is kept for the title (data.modeApi); the left-to-right / right-to-left switch needs no new page.
(() => {
  "use strict";
  const root = document.querySelector("[data-rd]");
  if (!root) return;
  let data;
  try {
    data = JSON.parse(root.querySelector(".rd-data").textContent);
  } catch (_) {
    return;                                        // the reader without its script: its links still turn its pages
  }
  const LB = window.LocalBooru || {};
  const say = LB.say || (() => {});
  const phone = !!data.phone;
  const pages = data.pages || [];
  const total = pages.length;
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";     // the place is the reader's own

  // ── talking to the program ─────────────────────────────────────────────────────────────────────────────────
  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) })
      .then((r) => r.json().catch(() => ({})).then((d) => {
        if (!r.ok || d.ok === false) throw new Error(d.error || "программа ответила ошибкой " + r.status);
        return d;
      }));
  }
  function postLast(url, body) {                   // the page is going away: the request outlives it
    try {
      fetch(url, { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    } catch (_) { /* nothing to do: the page is gone */ }
  }
  const withP = (href, p) => href + (href.includes("?") ? "&" : "?") + "p=" + p;
  const chapterHref = (key) => data.base.replace("{key}", encodeURIComponent(key));

  // ‹ › of the chapters: a link to a chapter, or none
  function arrow(rel, href) {
    const old = root.querySelector('[data-rd-arrow="' + rel + '"]');
    if (!old) return;
    const words = rel === "prev" ? "Предыдущая глава" : "Следующая глава";
    const el = document.createElement(href ? "a" : "span");
    el.className = old.className;
    el.textContent = old.textContent;
    el.dataset.rdArrow = rel;
    if (href) {
      el.href = href;
      el.rel = rel;
      el.title = words + (phone ? "" : rel === "prev" ? " (Shift+←)" : " (Shift+→)");
      el.setAttribute("aria-label", words);
    } else {
      el.setAttribute("aria-disabled", "true");
      el.setAttribute("aria-label", rel === "prev" ? "Предыдущей главы нет" : "Следующей главы нет");
    }
    old.replaceWith(el);
  }

  // ── the panel ──────────────────────────────────────────────────────────────────────────────────────────────
  const bars = Array.from(root.querySelectorAll("[data-rd-bar]"));
  const list = root.querySelector(".rd-list");
  const listButton = root.querySelector('[data-rd="list"]');
  const select = root.querySelector('select[data-rd="page"]');
  const slider = root.querySelector('[data-rd="slider"]');
  const atText = root.querySelector("[data-rd-at]");
  const label = root.querySelector("[data-rd-label]");
  const endWords = Array.from(root.querySelectorAll("[data-rd-endword]"));

  function barsShown(on) {
    root.classList.toggle("rd-bare", !on);
    bars.forEach((b) => b.classList.toggle("rd-away", !on && !phone));
  }

  function openList(open) {
    if (!list) return;
    list.hidden = !open;
    if (listButton) listButton.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      barsShown(true);
      const here = list.querySelector("li.current");
      if (here) list.scrollTop = here.offsetTop - (list.clientHeight - here.offsetHeight) / 2;
      if (siteState === "asking") list.querySelector("[data-rd-site-wait]").hidden = false;
    }
  }

  // the page shown in the panel: «Страница N из M» (the computer — its list, the phone — its slider)
  function counter(n, count, atEnd) {
    const shown = Math.min(n + 1, Math.max(1, count));
    if (select) {
      if (select.options.length !== Math.max(1, count)) {
        select.textContent = "";
        for (let k = 1; k <= Math.max(1, count); k++) select.append(new Option(String(k), String(k)));
      }
      select.value = String(shown);
    }
    if (slider) {
      slider.max = String(Math.max(1, count));
      slider.value = String(shown);
    }
    if (atText) atText.textContent = String(shown);
    root.querySelectorAll("[data-rd-total]").forEach((el) => { el.textContent = String(count); });
    endWords.forEach((el) => { el.hidden = !atEnd; });
    const here = list && list.querySelector("li.current .rd-st.here");
    if (here) here.textContent = "сейчас · стр. " + shown + " из " + count;
  }

  // the way it is read: kept for the title; the strip and the pages are two pages of the program (the place kept)
  let leaving = null;                              // set by the way of reading: where the reader goes now
  async function chooseWay(button, way) {
    try {
      await post(data.modeApi, { mode: way });
    } catch (err) {
      say(button, err.message, true);
      return;
    }
    if (leaving) leaving(way);
  }

  // ── the clicks of the panel and of the list ──
  root.addEventListener("click", (event) => {
    const el = event.target.closest("[data-rd]");
    if (!el || !root.contains(el)) return;
    const what = el.dataset.rd;
    if (what === "list") {
      event.preventDefault();
      openList(list.hidden);
    } else if (what === "mode") {
      event.preventDefault();
      if (el.getAttribute("aria-pressed") === "true" && el.dataset.mode === data.mode) return;
      chooseWay(el, el.dataset.mode);
    }
  });
  document.addEventListener("click", (event) => {
    if (list && !list.hidden && !event.target.closest(".rd-list, [data-rd='list']")) openList(false);
  });
  // a click of the mouse (or a tap) leaves no focus on the reader's buttons and links: Space and Enter go on to the
  // reader («Назад к страницам», then → and Space — the next chapter, not that button again)
  root.addEventListener("click", (event) => {
    const el = event.target.closest && event.target.closest("button, a");
    if (el && event.detail > 0) el.blur();
  }, true);

  // ── a folder's title of a site: its chapters there (the list, the end of the chapter) ──
  let siteState = data.siteApi ? "asking" : "none";
  const siteHooks = [];                            // the way of reading takes the answer too
  function askSite(tries) {
    if (!data.siteApi) return;
    fetch(data.siteApi, { credentials: "same-origin" })
      .then((r) => r.json())
      .then((reply) => {
        if (reply.pending && tries < 24) {
          setTimeout(() => askSite(tries + 1), 1500);
          return;
        }
        siteState = "done";
        const wait = list && list.querySelector("[data-rd-site-wait]");
        if (wait) wait.hidden = true;
        if (!reply.ok || reply.pending || !reply.list) return;
        const rows = list && list.querySelector("[data-rd-rows]");
        if (rows) {
          const current = rows.querySelector("li.current");
          const key = current ? current.dataset.chapter : data.chapter;
          const said = current && current.querySelector(".rd-st.here");
          rows.innerHTML = reply.list;
          rows.querySelectorAll("li").forEach((li) => li.classList.toggle("current", li.dataset.chapter === key));
          const now = rows.querySelector("li.current .rd-st.here");
          if (now && said) now.textContent = said.textContent;
        }
        if (reply.next) {
          data.next = reply.next;
          const old = root.querySelector('[data-rd-arrow="next"]');
          if (old && old.getAttribute("aria-disabled") === "true") arrow("next", reply.next.href);
        }
        siteHooks.forEach((hook) => hook(reply));
      })
      .catch(() => { siteState = "done"; });
  }

  // ── «По страницам» ─────────────────────────────────────────────────────────────────────────────────────────
  function pagesMode() {
    const stage = root.querySelector("[data-rd-stage]");
    const img = stage.querySelector(".rd-page");
    const img2 = stage.querySelector(".rd-page2");   // (v5.44.233) the page beside it in a spread
    const sheet = stage.querySelector("[data-rd-sheet]");
    const end = root.querySelector("[data-rd-end]");
    const problem = stage.querySelector("[data-rd-problem]");
    const book = root.querySelector("[data-rd-book]");
    const thumbs = root.querySelector("[data-rd-thumbs]");
    const zoneL = stage.querySelector(".rd-zone-l");
    const zoneR = stage.querySelector(".rd-zone-r");
    const AHEAD = 4;                               // pages asked for ahead
    const kept = new Map();
    let rtl = data.mode === "rtl";
    let n = Math.max(0, Math.min(Number(data.page) || 0, total));        // total — the end screen
    let saveTimer = 0;
    let turned = false;
    let zoom = { on: false, scale: 2.5, x: 0, y: 0, dx: 0, dy: 0, moved: false };
    // (v5.44.233) the spread — two pages side by side, as in a book (the owner, 29.11.2026: «для телефонов раскладушек
    // и планшетов и широких экранов»): «авто» — when the stage is wide enough for two upright pages, «всегда»,
    // «выкл» (prefs.manga_spread).  The first page stands alone (a cover), and so does a page wider than tall (a
    // spread drawn as one picture) or a long slice (a manhwa read by pages).  ``n`` stays the first page of what is
    // shown — the place kept, the counter and the address go by it; ``second`` — the page beside it (-1 — none).
    let spread = ["auto", "on", "off"].includes(data.spread) ? data.spread : "auto";
    let second = -1;
    const SPREAD_WORDS = { auto: "авто", on: "всегда", off: "выкл" };
    function roomForTwo() {
      if (spread === "off") return false;
      if (spread === "on") return true;
      const box = stage.hidden ? book.getBoundingClientRect() : stage.getBoundingClientRect();
      const height = box.height || window.innerHeight;
      return box.width >= 560 && box.width >= height * 1.05;
    }
    const upright = (k) => {
      const page = pages[k];
      return !(page.w > 0 && page.h > 0) || (page.w < page.h * 0.95 && page.h < page.w * 2.2);
    };
    function views() {                             // the chapter as it is turned: [[0], [1, 2], [3, 4], [5], …]
      const two = roomForTwo();
      const out = [];
      for (let k = 0; k < total;) {
        if (two && k > 0 && k + 1 < total && upright(k) && upright(k + 1)) { out.push([k, k + 1]); k += 2; }
        else { out.push([k]); k += 1; }
      }
      return out;
    }
    const viewOf = (k) => views().find((view) => view.includes(k)) || [k];
    const lastShown = () => (second >= 0 ? second : n);

    // ── (v5.44.235) the leaf: a page turned as in a book ──────────────────────────────────────────────────────────
    // The owner sent two videos of what he had meant by «перелистывание … а не просто клик» (29.11.2026), and said
    // of the first try (a stiff leaf swung over the spine): «как будто ты сворачиваешь страницу, а если палец
    // переставляешь выше, она идёт выше, а не просто тупое перелистывание блока».  In the videos the page is
    // *folded*: its edge is under the finger, the paper is creased half-way between where that edge lay and where
    // the finger holds it, the part behind the crease lies turned over (its back seen — the page that comes), and
    // the pages under show where it was lifted.  A finger that goes up or down takes the edge with it — the crease
    // leans, a corner comes first.
    //
    // So a turn is drawn by a layer above the sheet (the sheet itself stays what the rest of this mode knows):
    //   base — the pages that lie under the leaf;  cast — the fold's shadow on them;
    //   keep — the pages with the leaf's page on them, cut along the crease;
    //   back — the turned-over part: the leaf's other side (a spread — the page that comes to lie on the other
    //          half; one page — the page itself seen from behind, through paper), laid as it lies when the leaf is
    //          turned over and moved by one matrix: over the spine and back over the crease;  glow — its roundness.
    // All of it is counted in the leaf's own measure: ``u`` from the spine to the page's edge, ``v`` down the page.
    // The paper does not stretch: the held point stays no farther from the two ends of the spine than it lay.
    // One page alone hangs on its far edge; the page before comes back over that edge (the same turn run backwards).
    // «Листать как книгу: да / нет» (prefs.manga_flip); the system's «less motion» — no leaf.
    let flip = data.flip === "off" ? "off" : "book";
    const WAKE = 4000;                             // (v5.44.237) half the length of the box that keeps the shadow
    const FLIP_MS = 520;
    const calm = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
    const flips = () => flip === "book" && !calm.matches && !zoom.on;
    let drawn = [Math.min(n, total - 1)];          // the view the sheet shows (``n`` runs ahead of it while pages come)
    let leafNow = null;                            // the turn on the screen
    let leafOnly = false;                          // the next pages put on the sheet are the ones a pulled leaf showed
    let carried = "";                              // the way of a turn whose pages are laid anew (a wide one among them)
    const div = (cls) => { const el = document.createElement("div"); el.className = cls; return el; };
    const clamp = (x, low, high) => Math.max(low, Math.min(high, x));
    // (v5.44.237) a page whose size is not known yet (not come: the pages before the one a chapter was opened at) is
    // taken as large as a known one of the turn — not as the whole room of its half: the leaf was as wide as that room,
    // and the part of it beyond the page came over black
    let guess = null;
    function copyOf(view) {                        // the pages of a view laid as the sheet lays them
      const copy = div("rd-flip-sheet" + (view.length > 1 ? " two" : ""));
      view.forEach((k) => {
        const pic = document.createElement("img");
        // «reader-image»: a page of the reader — the pictures' fade of «Плавные переходы» (booru.css: a picture hidden
        // until it has come, then faded in) is not for it; the leaf's copies were faded so: at every turn the spread
        // went black for a frame and came back grey (the owner's video, 29.11.2026)
        pic.className = "reader-image rd-flip-page";
        pic.alt = "";
        pic.draggable = false;
        if (pages[k].w > 0 && pages[k].h > 0) { pic.width = pages[k].w; pic.height = pages[k].h; }
        else if (guess) { pic.width = guess.w; pic.height = guess.h; }
        pic.src = pages[k].src;
        copy.append(pic);
      });
      return copy;
    }
    function laid(view, box, copy) {               // where the sheet lays the pages of a view: [{x, y, w, h}] in the stage
      const two = view.length > 1;
      const room = two ? box.width / 2 : box.width;
      const pics = copy.querySelectorAll("img");
      const sizes = view.map((k, i) => {
        const page = pages[k];
        let w = page.w, h = page.h;
        if (!(w > 0 && h > 0) && pics[i] && pics[i].naturalWidth > 0) { w = pics[i].naturalWidth; h = pics[i].naturalHeight; }
        if (!(w > 0 && h > 0) && guess) { w = guess.w; h = guess.h; }
        if (!(w > 0 && h > 0)) return { w: room, h: box.height };       // not known at all: the room it may take
        const scale = Math.min(1, room / w, box.height / h);
        return { w: w * scale, h: h * scale };
      });
      let x = (box.width - sizes.reduce((sum, size) => sum + size.w, 0)) / 2;
      const out = [];
      (two && rtl ? [1, 0] : sizes.map((_, i) => i)).forEach((i) => {
        out[i] = { x, y: (box.height - sizes[i].h) / 2, w: sizes[i].w, h: sizes[i].h };
        x += sizes[i].w;
      });
      return out;
    }
    function dropLeaf() {
      if (!leafNow) return;
      const it = leafNow;
      clearTimeout(it.timer);
      cancelAnimationFrame(it.frame);
      leafNow = null;
      stage.classList.remove("rd-flipping");
      // (v5.44.237) the sheet is shown under the leaf first, the leaf is taken away a few frames later: the sheet,
      // not drawn while the leaf hid it, is drawn anew when shown — the leaf taken away at once left a frame of a sheet
      // not drawn yet (the owner, 30.11.2026: «моргает при отпускании», «иногда багается»).  The leaf at its end shows
      // just what the sheet shows (turned over — the new pages, lain back — the old ones): nothing changes on the screen
      let frames = 3;
      const away = () => { if (--frames > 0) requestAnimationFrame(away); else it.root.remove(); };
      requestAnimationFrame(away);
    }
    // from, to — views; dir: 1 — the leaf goes from the right to the left, -1 — from the left to the right;
    // ``held`` — how far down the stage the page was taken (none — it turns by itself: a key, a click)
    function makeLeaf(from, to, dir, held) {
      dropLeaf();
      const box = stage.getBoundingClientRect();
      const two = from.length > 1 || to.length > 1;
      const side = two ? dir : rtl ? -1 : 1;       // the side of the spine the leaf lies on
      const unturn = !two && dir !== side;         // one page: the page before comes back over the far edge
      const over = unturn ? to : from;             // the pages the leaf's page is on,
      const under = unturn ? from : to;            // … the pages under it
      guess = [...from, ...to].map((k) => pages[k]).find((page) => page && page.w > 0 && page.h > 0) || null;
      const root = div("rd-flip" + (!two ? " one" : from.length !== to.length ? " mixed" : ""));
      root.dataset.rdFlip = dir > 0 ? "left" : "right";
      const base = div("rd-flip-base");
      const keep = div("rd-flip-keep");
      const back = div("rd-flip-back");
      const lift = div("rd-flip-over");
      const cast = div("rd-flip-cast");
      const glow = div("rd-flip-glow");
      const overCopy = copyOf(over), underCopy = copyOf(under);
      base.append(underCopy);
      keep.append(overCopy);
      // (v5.44.237) the shadow the turned part casts: one page-sized sheet with a soft shadow all round it
      // (``rd-flip-fall``), turned over the crease just as the part is, under it; the shadow is kept on the part's
      // side of the crease (``rd-flip-wake``: a large box whose one side lies along the crease, cutting what is
      // beyond — moved and turned, not cut anew: the browser draws neither of them again at every frame).  One piece: it goes round the corners as one shadow does (the four
      // bands of the edges met at a corner as a cross, the corners added later left seams — the owner: «посмотри на
      // угол»); its size never changes — only moved, it is not drawn anew at every frame
      const wake = div("rd-flip-wake"), fall = div("rd-flip-fall");
      wake.append(fall);
      lift.append(wake, back, glow);
      root.append(base, cast, keep, lift);
      stage.append(root);
      stage.classList.add("rd-flipping");
      const overAt = laid(over, box, overCopy), underAt = laid(under, box, underCopy);
      let rect, spine;
      if (!two) {
        rect = overAt[0];
        spine = side > 0 ? rect.x : rect.x + rect.w;
      } else {
        // the spine — where two pages meet (the cover lies across it); the leaf — as wide and as tall as what is on
        // its two sides: the old pages on its side of the spine, the new ones on the other (they come on its back)
        const seam = (rects) => (rects.length > 1 ? Math.max(rects[0].x, rects[1].x) : box.width / 2);
        spine = from.length > 1 ? seam(overAt) : seam(underAt);
        const reach = (rects, way) => rects.map((r) => ({ r, far: way > 0 ? r.x + r.w - spine : spine - r.x }))
          .filter((one) => one.far > 1);
        const parts = reach(overAt, side).concat(reach(underAt, -side));
        const w = Math.max(1, ...parts.map((one) => one.far));
        const top = parts.length ? Math.min(...parts.map((one) => one.r.y)) : 0;
        const bottom = parts.length ? Math.max(...parts.map((one) => one.r.y + one.r.h)) : box.height;
        rect = { x: side > 0 ? spine : spine - w, y: top, w, h: bottom - top };
      }
      if (two) back.append(copyOf(to));
      else {                                       // the page seen from behind: itself, the other way round, through paper
        const ghost = copyOf(over), paper = div("rd-flip-paper");
        ghost.style.transformOrigin = "0 0";
        ghost.style.transform = "matrix(-1, 0, 0, 1, " + (2 * spine).toFixed(2) + ", 0)";
        paper.style.cssText = "left: " + (side > 0 ? spine - rect.w : spine).toFixed(1) + "px; top: " + rect.y.toFixed(1)
          + "px; width: " + rect.w.toFixed(1) + "px; height: " + rect.h.toFixed(1) + "px;";
        back.append(ghost, paper);
        lift.style.clipPath = side > 0 ? "inset(0 0 0 " + spine.toFixed(1) + "px)"       // beyond its edge the leaf is
          : "inset(0 " + (box.width - spine).toFixed(1) + "px 0 0)";                     // … gone (no other half there)
      }
      fall.style.width = rect.w.toFixed(1) + "px";
      fall.style.height = rect.h.toFixed(1) + "px";
      // taken nearer a corner than the middle — by the corner: the page comes corner first, as in the hand
      let grip = rect.h * 0.82;
      if (held !== undefined) grip = clamp(rect.h / 2 + (clamp(held - rect.y, 0, rect.h) - rect.h / 2) * 1.6, 0, rect.h);
      const q = unturn ? { u: -rect.w, v: grip } : { u: rect.w, v: grip };
      leafNow = { root, keep, back, lift, cast, glow, wake, fall, dir, side, spine, rect, unturn, grip, q, want: null, run: null,
                  W: box.width, H: box.height, at: 0, frame: 0, seen: 0, timer: 0 };
      drawLeaf();
      return leafNow;
    }
    function cut(shape, mx, my, nx, ny) {          // the part of a shape (no dents) on the side (nx, ny) of a line
      const out = [];
      for (let k = 0; k < shape.length; k++) {
        const a = shape[k], b = shape[(k + 1) % shape.length];
        const da = (a[0] - mx) * nx + (a[1] - my) * ny, db = (b[0] - mx) * nx + (b[1] - my) * ny;
        if (da >= 0) out.push(a);
        if ((da >= 0) !== (db >= 0)) out.push([a[0] + (b[0] - a[0]) * da / (da - db), a[1] + (b[1] - a[1]) * da / (da - db)]);
      }
      return out;
    }
    const corners = (shape) => shape.map((p) => p[0].toFixed(1) + "px " + p[1].toFixed(1) + "px").join(", ");
    // a shade that lies along a line through (px, py): ``stops`` — [[px from the line towards (gx, gy), colour], …]
    function band(it, px, py, gx, gy, stops) {
      const long = Math.abs(it.W * gx) + Math.abs(it.H * gy);
      const at = (px - it.W / 2) * gx + (py - it.H / 2) * gy + long / 2;
      return "linear-gradient(" + (Math.atan2(gx, -gy) * 180 / Math.PI).toFixed(2) + "deg, "
        + stops.map((stop) => stop[1] + " " + (at + stop[0]).toFixed(1) + "px").join(", ") + ")";
    }
    function drawLeaf() {
      const it = leafNow;
      if (!it) return;
      const w = it.rect.w, h = it.rect.h, grip = it.grip;
      let u = it.q.u, v = it.q.v;
      // the paper does not stretch: the held point is no farther from either end of the spine than it lay — the
      // nearest such point to the finger: itself, on one of the two circles, or where they meet (the edge as it lay,
      // or turned over).  (Six steps between the circles were not enough: a finger beyond the page's edge, in the
      // margin, folded a corner up before it came onto the page.)
      const reach1 = Math.hypot(w, grip), reach2 = Math.hypot(w, h - grip);
      const inTop = (a, b) => Math.hypot(a, b) <= reach1 + 0.01, inFoot = (a, b) => Math.hypot(a, b - h) <= reach2 + 0.01;
      if (!(inTop(u, v) && inFoot(u, v))) {
        const top = Math.hypot(u, v), foot = Math.hypot(u, v - h);
        const toTop = top > 0 ? [u * reach1 / top, v * reach1 / top] : null;
        const toFoot = foot > 0 ? [u * reach2 / foot, h + (v - h) * reach2 / foot] : null;
        if (!inTop(u, v) && toTop && inFoot(toTop[0], toTop[1])) [u, v] = toTop;
        else if (!inFoot(u, v) && toFoot && inTop(toFoot[0], toFoot[1])) [u, v] = toFoot;
        else [u, v] = [u < 0 ? -w : w, grip];
      }
      const du = w - u, dv = grip - v, pulled = Math.hypot(du, dv);
      const way = clamp(du / (2 * w), 0, 1);       // 0 — the page lies, 1 — turned over
      it.at = it.unturn ? 1 - way : way;
      it.root.dataset.rdHeld = (it.spine + it.side * u).toFixed(1) + "," + (it.rect.y + v).toFixed(1);   // (the checks read it)
      const whole = [[0, 0], [w, 0], [w, h], [0, h]];
      const nu = pulled > 0.5 ? du / pulled : 1, nv = pulled > 0.5 ? dv / pulled : 0;
      const mu = (w + u) / 2, mv = (grip + v) / 2; // the crease: through here, across (nu, nv)
      const onStage = (p) => [it.spine + it.side * p[0], it.rect.y + p[1]];
      const lifted = pulled > 0.5 ? cut(whole, mu, mv, nu, nv).map(onStage) : [];
      const lies = pulled > 0.5 ? cut(whole, mu, mv, -nu, -nv).map(onStage) : whole.map(onStage);
      const folded = lifted.length > 2;
      it.cast.hidden = it.lift.hidden = !folded;
      it.root.dataset.rdLean = folded ? (Math.atan2(nv, nu) * 180 / Math.PI).toFixed(1) : "";
      if (it.unturn) {
        it.keep.hidden = lies.length < 3;
        it.keep.style.clipPath = "polygon(" + corners(lies.length > 2 ? lies : whole.map(onStage)) + ")";
      } else {
        it.keep.style.clipPath = !folded ? "none" : "polygon(evenodd, 0 0, " + it.W + "px 0, " + it.W + "px " + it.H
          + "px, 0 " + it.H + "px, 0 0, " + corners(lifted.concat([lifted[0]])) + ")";
      }
      if (!folded) return;
      const nx = it.side * nu, ny = nv, m = onStage([mu, mv]);
      const a00 = 1 - 2 * nx * nx, a01 = -2 * nx * ny, a11 = 1 - 2 * ny * ny, lie = 2 * (m[0] * nx + m[1] * ny);
      const across = (p) => {                      // a point of the page — where it lies turned over the crease
        const d = 2 * ((p[0] - m[0]) * nx + (p[1] - m[1]) * ny);
        return [p[0] - d * nx, p[1] - d * ny];
      };
      it.cast.style.clipPath = "polygon(" + corners(lifted) + ")";
      it.back.style.clipPath = "polygon(" + corners(lifted.map((p) => [2 * it.spine - p[0], p[1]])) + ")";
      it.back.style.transform = "matrix(" + [-a00, -a01, a01, a11, 2 * it.spine * a00 + lie * nx, 2 * it.spine * a01 + lie * ny]
        .map((x) => x.toFixed(4)).join(", ") + ")";
      const turned = lifted.map(across);
      it.glow.style.clipPath = "polygon(" + corners(turned) + ")";
      // the fold's light and shadow: none while the page still lies or already lies turned (nothing jumps at the ends)
      const deep = Math.min(1, pulled / (0.3 * w), Math.hypot(u + w, v - grip) / (0.3 * w));
      const ink = (a) => "rgb(0 0 0 / " + (a * deep).toFixed(3) + ")";
      const lit = (a) => "rgb(255 255 255 / " + (a * deep).toFixed(3) + ")";
      const round = clamp(pulled / 2, 0.16 * w, 0.5 * w);
      it.glow.style.background = band(it, m[0], m[1], -nx, -ny, [[0, ink(0.34)], [0.07 * round, ink(0.07)],
        [0.2 * round, lit(0.3)], [0.46 * round, lit(0.04)], [0.78 * round, ink(0.1)], [1.25 * round, ink(0)]]);
      it.cast.style.background = band(it, m[0], m[1], nx, ny, [[0, ink(0.46)], [0.05 * w, ink(0.22)],
        [0.17 * w, ink(0.07)], [0.32 * w, ink(0)]]);
      // … and the shadow of the turned part on what lies under it: the page's sheet turned over the crease as the part
      // is (the same reflection), its shadow kept on the part's side of the crease
      // the box: its top side along the crease, inside it — the part's side (its axes: e1 along the crease, e2 = −n)
      const e1x = -ny, e1y = nx, e2x = -nx, e2y = -ny, L = WAKE;
      it.wake.style.transform = "matrix(" + [e1x, e1y, e2x, e2y, m[0] - L * e1x, m[1] - L * e1y]
        .map((x) => x.toFixed(4)).join(", ") + ")";
      // the sheet: the page reflected over the crease (a00 … lie, as the part), told in the box's own axes
      const x0 = it.side > 0 ? it.spine : it.spine - w;
      const tx = a00 * x0 + a01 * it.rect.y + lie * nx - m[0], ty = a01 * x0 + a11 * it.rect.y + lie * ny - m[1];
      it.fall.style.transform = "matrix(" + [e1x * a00 + e1y * a01, e2x * a00 + e2y * a01, e1x * a01 + e1y * a11,
        e2x * a01 + e2y * a11, e1x * tx + e1y * ty + L, e2x * tx + e2y * ty].map((x) => x.toFixed(4)).join(", ") + ")";
      it.fall.style.opacity = deep.toFixed(3);
    }
    function stepLeaf(now) {
      const it = leafNow;
      if (!it) return;
      it.frame = 0;
      if (it.run) {
        const run = it.run;
        if (!run.t0) run.t0 = now;
        const part = clamp((now - run.t0) / run.ms, 0, 1), e = run.ease(part);
        it.q = { u: run.from.u + (run.to.u - run.from.u) * e,
                 v: run.from.v + (run.to.v - run.from.v) * e - run.arc * Math.sin(Math.PI * e) };
        drawLeaf();
        if (part < 1) it.frame = requestAnimationFrame(stepLeaf);
        else endLeaf(it);
      } else if (it.want) {                        // the page's edge comes to the finger, quickly but not at a jump
        const k = 1 - Math.exp(-Math.min(64, it.seen ? now - it.seen : 16) / 45);
        it.seen = now;
        it.q = { u: it.q.u + (it.want.u - it.q.u) * k, v: it.q.v + (it.want.v - it.q.v) * k };
        if (Math.hypot(it.want.u - it.q.u, it.want.v - it.q.v) < 0.4) { it.q = it.want; it.want = null; it.seen = 0; }
        else it.frame = requestAnimationFrame(stepLeaf);
        drawLeaf();
      }
    }
    function endLeaf(it) {
      const after = it.run && it.run.after;
      clearTimeout(it.timer);
      it.run = null;
      if (after) after(); else dropLeaf();
    }
    function pullLeaf(x, y) {                      // the finger is at (x, y) of the window: the page's edge goes there
      const it = leafNow;
      if (!it) return;
      const box = stage.getBoundingClientRect();
      it.want = { u: it.side * (x - box.left - it.spine), v: y - box.top - it.rect.y };
      it.run = null;
      clearTimeout(it.timer);
      if (!it.frame) it.frame = requestAnimationFrame(stepLeaf);
    }
    function runLeaf(to, after) {                  // the leaf goes on to ``to`` by itself (1 — turned, 0 — back), then
      const it = leafNow;                          // ``after`` (none — the layer is gone)
      if (!it) { if (after) after(); return; }
      const lying = { u: it.rect.w, v: it.grip }, turned = { u: -it.rect.w, v: it.grip };
      const end = (to > 0.5) !== it.unturn ? turned : lying;
      const gap = Math.min(1, Math.hypot(end.u - it.q.u, end.v - it.q.v) / (2 * it.rect.w));
      const whole = gap > 0.97;                    // from where it lay — by itself: the held point goes in an arc, the
      const ms = Math.max(170, Math.round(FLIP_MS * (whole ? 1 : 0.35 + 0.65 * gap)));     // corner comes first
      it.want = null;
      it.seen = 0;
      it.run = { from: { u: it.q.u, v: it.q.v }, to: end, t0: 0, ms, after,
                 arc: whole ? it.rect.w * 0.34 * (it.grip > it.rect.h / 2 ? 1 : -1) : 0,
                 ease: whole ? (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2)
                   : (t) => 1 - Math.pow(1 - t, 3) };
      cancelAnimationFrame(it.frame);
      it.frame = requestAnimationFrame(stepLeaf);
      clearTimeout(it.timer);                      // a window that draws no frames (hidden, minimised): the end anyway
      it.timer = setTimeout(() => {
        if (leafNow !== it || !it.run) return;
        cancelAnimationFrame(it.frame);
        it.frame = 0;
        it.q = end;
        drawLeaf();
        endLeaf(it);
      }, ms + 400);
    }

    function ahead() {
      // (v5.44.237) … and the two before the page on the screen: a turn back (its leaf) has them and their sizes
      const near = [];
      for (let k = Math.max(0, n - 2); k < n; k++) near.push(k);
      for (let k = lastShown() + 1; k <= Math.min(total - 1, lastShown() + AHEAD); k++) near.push(k);
      for (const k of near) {
        if (kept.has(k)) continue;
        const pic = new Image();
        pic.decoding = "async";
        pic.addEventListener("load", () => {
          const page = pages[k];
          if (!(page.w > 0 && page.h > 0) && pic.naturalWidth > 0) { page.w = pic.naturalWidth; page.h = pic.naturalHeight; }
        }, { once: true });
        pic.src = pages[k].src;
        kept.set(k, pic);
      }
      for (const k of [...kept.keys()]) if (k < n - 3 || k > lastShown() + AHEAD) kept.delete(k);
    }
    function place() {
      return { chapter: data.chapter, page: Math.min(n, total - 1), part: 0, done: lastShown() >= total - 1 };
    }
    function save(now) {
      clearTimeout(saveTimer);
      // (v5.44.234) the end of the chapter is said at once: «К тайтлу» pressed right after it found the title's page
      // still saying «Продолжить» (the word of the place and that page's question raced on a slow computer)
      if (now) post(data.progress, place()).catch(() => {});
      else saveTimer = setTimeout(() => { post(data.progress, place()).catch(() => {}); }, 700);
    }
    function unzoom() {
      zoom = { on: false, scale: 2.5, x: 0, y: 0, dx: 0, dy: 0, moved: false };
      sheet.style.transform = "";
      stage.classList.remove("rd-zoomed");
    }
    function links() {                             // the halves' own links (the page works without its script too)
      const back = n >= total ? withP(data.href, total) : n > 0 ? withP(data.href, n)
        : (data.prev ? data.prev.last : data.home);
      const on = n >= total ? (data.next ? data.next.href : data.home)
        : withP(data.href, lastShown() + 1 < total ? lastShown() + 2 : "end");
      zoneL.href = rtl ? on : back;
      zoneR.href = rtl ? back : on;
      zoneL.setAttribute("aria-label", rtl ? "Дальше" : "Назад");
      zoneR.setAttribute("aria-label", rtl ? "Назад" : "Дальше");
    }
    function marks() {                             // the strip of pages: the page shown, kept in view
      if (!thumbs) return;
      let shown = null;
      thumbs.querySelectorAll(".rd-thumb").forEach((a) => {
        const on = Number(a.dataset.n) === n + 1 || (second >= 0 && Number(a.dataset.n) === second + 1);
        a.classList.toggle("current", on);
        if (on) { a.setAttribute("aria-current", "page"); shown = a; } else a.removeAttribute("aria-current");
      });
      if (shown && thumbs.offsetParent) {
        thumbs.scrollLeft = shown.offsetLeft - (thumbs.clientWidth - shown.offsetWidth) / 2;
        thumbs.scrollTop = shown.offsetTop - (thumbs.clientHeight - shown.offsetHeight) / 2;
      }
    }
    function paint() {
      const atEnd = n >= total;
      counter(Math.min(n, total - 1), total, atEnd);
      marks();
      links();
      const name = data.single ? data.name : data.label + " — " + data.name;
      const shown = second >= 0 ? (n + 1) + "–" + (second + 1) : String(n + 1);
      document.title = (atEnd ? "Конец" : shown + "/" + total) + " — " + name + " — Local Booru";
      history.replaceState(history.state, "", withP(data.href, atEnd ? "end" : n + 1));
    }
    function show(k, quiet) {
      k = Math.max(0, Math.min(k, total));
      const was = n;
      const atEnd = k >= total;
      unzoom();
      stage.hidden = atEnd;
      end.hidden = !atEnd;
      const view = atEnd ? null : viewOf(k);       // the page asked for, with the one it stands beside
      n = view ? view[0] : total;
      second = view && view.length > 1 ? view[1] : -1;
      if (view) {
        problem.hidden = true;
        if (want !== keyOf(view)) {
          const way = carried || (quiet || n === was ? "" : n > was ? "next" : "prev");
          carried = "";
          put(view, way);
        }
        ahead();
      }
      paint();
      if (!quiet) {
        save(atEnd);
        if (phone && !turned) { turned = true; barsShown(false); }
      }
    }
    // A page is put on the screen when it has come whole and is decoded (the page before stays, dimmed, meanwhile):
    // a big picture drawn while it arrives goes in stripes, and on some graphics drivers such a half-drawn frame
    // stayed on the screen (booru.js setupPicture keeps a card's picture back for the same reason).
    let ticket = 0;
    const keyOf = (view) => view.map((k) => pages[k].src).join("\n");
    let want = img.getAttribute("src");           // the pages asked for last (on the screen, or still coming)
    function onScreen(view) {
      if (img.getAttribute("src") !== pages[view[0]].src) return false;
      return view.length > 1 ? !img2.hidden && img2.getAttribute("src") === pages[view[1]].src : img2.hidden;
    }
    function set(el, k) {
      const page = pages[k];
      delete el.dataset.failed;
      el.src = page.src;
      el.alt = "Страница " + (k + 1) + " из " + total;
      if (page.w > 0 && page.h > 0) { el.width = page.w; el.height = page.h; }
      else { el.removeAttribute("width"); el.removeAttribute("height"); }
      if (el.complete && el.naturalWidth) el.classList.remove("loading");
    }
    function put(view, way) {
      const mine = ++ticket;
      want = keyOf(view);
      if (onScreen(view)) {                        // back to what is on the screen: what is still coming is not wanted
        img.classList.remove("loading");
        img2.classList.remove("loading");
        return;
      }
      if (!leafOnly) {                             // (v5.44.237) under a leaf let go its pages are not «coming»: dimmed
        img.classList.add("loading");              // … there, the sheet came back from under the leaf half transparent
        if (!img2.hidden) img2.classList.add("loading");    // and brightened — a blink (the owner, 30.11.2026)
      }
      const come = (k) => {
        const page = pages[k];
        const pic = kept.get(k) || new Image();
        pic.decoding = "async";
        if (pic.getAttribute("src") !== page.src) pic.src = page.src;
        const sized = () => {                      // a page whose size the program did not know: as it came
          if (!(page.w > 0 && page.h > 0) && pic.naturalWidth > 0) { page.w = pic.naturalWidth; page.h = pic.naturalHeight; }
        };
        return pic.decode().then(sized, sized);    // a page that does not open: its own «error» says so
      };
      const swap = () => {
        if (mine !== ticket) return;
        if (view.length > 1 && !(upright(view[0]) && upright(view[1]))) {
          carried = way;                           // (v5.44.235) … turned the same way: its leaf is not lost
          show(view[0], true);                     // one of the two turned out wide (a spread of its own): one page
          carried = "";
          return;
        }
        set(img, view[0]);
        if (view.length > 1) {
          set(img2, view[1]);
          img2.hidden = false;
        } else {
          img2.hidden = true;
          img2.classList.remove("loading");
          img2.removeAttribute("src");
        }
        stage.classList.toggle("rd-spread", view.length > 1);
        const from = drawn;
        drawn = view.slice();
        if (leafOnly) {                            // these pages were shown by the leaf a finger pulled: it is done
          leafOnly = false;
          dropLeaf();
        } else if (way && flips() && keyOf(from) !== keyOf(view)) {
          makeLeaf(from, view, (way === "next") !== rtl ? 1 : -1);
          runLeaf(1);
        } else {
          dropLeaf();
          if (way && document.documentElement.dataset.motion === "on") {
            stage.dataset.turn = "";               // the page comes from the side it was turned to
            void stage.offsetWidth;
            stage.dataset.turn = way;
          }
        }
      };
      Promise.all(view.map(come)).then(swap, swap);
    }
    const forward = () => { if (n >= total) nextChapter(); else show(lastShown() + 1); };
    const back = () => { if (n >= total) show(total - 1); else if (n > 0) show(n - 1); else prevChapter(true); };
    function nextChapter() { if (data.next) location.href = data.next.href; }
    function prevChapter(last) { if (data.prev) location.href = last ? data.prev.last : data.prev.href; }

    [img, img2].forEach((el) => {
      el.addEventListener("load", () => el.classList.remove("loading"));
      el.addEventListener("error", () => {
        if (!el.getAttribute("src")) return;       // the second page taken off the screen
        el.classList.remove("loading");
        el.dataset.failed = "1";
        problem.textContent = data.src === "site" ? "Страница не пришла с сайта — щёлкните по ней, чтобы попробовать ещё раз"
          : "Страница не открылась — щёлкните по ней, чтобы попробовать ещё раз";
        problem.hidden = false;
      });
    });

    // ── the halves (the phone: its sides, the middle — the panels); a double click zooms ──
    let clickTimer = 0;
    stage.addEventListener("click", (event) => {
      event.preventDefault();
      if (zoom.on || zoom.moved) { zoom.moved = false; return; }
      if (!problem.hidden) {                       // a page that did not come: asked again
        [[img, n], [img2, second]].forEach(([el, k]) => {
          if (k < 0 || k >= total || !(el.dataset.failed || el === img && second < 0)) return;
          delete el.dataset.failed;
          el.src = pages[k].src + (pages[k].src.includes("?") ? "&" : "?") + "again=" + Date.now();
        });
        problem.hidden = true;
        return;
      }
      const box = stage.getBoundingClientRect();
      const x = (event.clientX - box.left) / Math.max(1, box.width);
      const middle = phone && x >= 0.3 && x <= 0.7;
      clearTimeout(clickTimer);
      if (phone && !middle) {                      // the phone's sides: the page at once (two quick taps — two pages)
        if (x < 0.3) (rtl ? forward : back)();
        else (rtl ? back : forward)();
        return;
      }
      clickTimer = setTimeout(() => {              // not the first click of a double click
        if (middle) { barsShown(root.classList.contains("rd-bare")); return; }
        if (x < 0.5) (rtl ? forward : back)();
        else (rtl ? back : forward)();
      }, 200);
    });
    const sideOf = (event) => {
      const box = stage.getBoundingClientRect();
      const x = (event.clientX - box.left) / Math.max(1, box.width);
      return x < 0.3 || x > 0.7;
    };
    stage.addEventListener("dblclick", (event) => {
      if (phone && sideOf(event)) return;          // the phone: a double tap zooms in the middle (its sides turn pages)
      clearTimeout(clickTimer);
      if (zoom.on) { unzoom(); return; }
      const box = sheet.getBoundingClientRect();
      zoom = { on: true, scale: 2.5, x: event.clientX - box.left, y: event.clientY - box.top, dx: 0, dy: 0, moved: false };
      sheet.style.transformOrigin = zoom.x + "px " + zoom.y + "px";
      sheet.style.transform = "scale(" + zoom.scale + ")";
      stage.classList.add("rd-zoomed");
    });
    // a zoomed page is dragged; a swipe turns a page that is not zoomed — (v5.44.233) the mouse too: the page is
    // taken and pulled aside (the owner: «перелистывание сделать а не просто клик»); a click stays a click
    let down = null;
    stage.addEventListener("pointerdown", (event) => {
      down = { x: event.clientX, y: event.clientY, dx: zoom.dx, dy: zoom.dy, t: Date.now() };
      zoom.moved = false;                          // the click of this press is its own (a swipe before may have none)
      if (zoom.on) stage.setPointerCapture(event.pointerId);
    });
    stage.addEventListener("pointermove", (event) => {
      if (!down) return;
      if (zoom.on) {
        zoom.dx = down.dx + event.clientX - down.x;
        zoom.dy = down.dy + event.clientY - down.y;
        if (Math.abs(event.clientX - down.x) + Math.abs(event.clientY - down.y) > 6) zoom.moved = true;
        sheet.style.transform = "translate(" + zoom.dx + "px, " + zoom.dy + "px) scale(" + zoom.scale + ")";
      } else {
        if (event.pointerType === "mouse" && !(event.buttons & 1)) {      // let go outside the page
          if (down.leaf && leafNow === down.leaf) runLeaf(0);
          down = null;
          sheet.style.translate = "";
          return;
        }
        const dx = event.clientX - down.x;
        if (down.leaf) {                           // (v5.44.235) the page's edge follows the finger, up and down too
          if (leafNow === down.leaf) pullLeaf(event.clientX, event.clientY);
        } else if (Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(event.clientY - down.y)) {
          const on = (dx < 0) !== rtl;             // pulled towards the next pages
          const to = n >= total ? null : on ? (lastShown() + 1 < total ? viewOf(lastShown() + 1) : null)
            : (n > 0 ? viewOf(n - 1) : null);
          if (to && flips() && !down.plain && keyOf(drawn) === keyOf(second >= 0 ? [n, second] : [n])) {
            down.leaf = makeLeaf(drawn, to, dx < 0 ? 1 : -1, down.y - stage.getBoundingClientRect().top);
            down.on = on;
            if (stage.hasPointerCapture && !stage.hasPointerCapture(event.pointerId)) {
              try { stage.setPointerCapture(event.pointerId); }       // the finger may leave the page with its edge
              catch (error) { console.debug("reader: the pointer is not held", error); }
            }
            pullLeaf(event.clientX, event.clientY);
          } else {
            down.plain = true;                     // the end of the chapter, pages still coming, no leaf: as before
            sheet.style.translate = dx / 2 + "px 0";
          }
        }
      }
    });
    stage.addEventListener("pointerup", (event) => {
      const was = down;
      down = null;
      sheet.style.translate = "";
      if (!was || zoom.on) return;
      const mouse = event.pointerType === "mouse";
      const dx = event.clientX - was.x;
      const dy = event.clientY - was.y;
      // a page pulled keeps no focus on the half it was taken by (a key pressed next would draw its outline)
      if ((was.leaf || Math.abs(dx) > 12) && document.activeElement && stage.contains(document.activeElement)) {
        document.activeElement.blur();
      }
      if (was.leaf) {                              // (v5.44.235) the leaf let go: on, or back where it lay
        clearTimeout(clickTimer);
        zoom.moved = true;                         // the click of this press turns nothing
        if (leafNow !== was.leaf) return;          // another turn took its place meanwhile (a key)
        const far = Math.abs(dx) > (mouse ? 80 : 50) && (dx < 0) === (was.leaf.dir > 0);
        if (!far) { runLeaf(0); return; }
        runLeaf(1, () => {
          const it = leafNow;
          leafOnly = true;
          (was.on ? forward : back)();
          setTimeout(() => { if (leafNow === it) { leafOnly = false; dropLeaf(); } }, 1500);
        });
        return;
      }
      if (Math.abs(dx) > (mouse ? 80 : 50) && Math.abs(dy) < (mouse ? 120 : 80) && (mouse || Date.now() - was.t < 900)) {
        clearTimeout(clickTimer);
        if (dx < 0) (rtl ? back : forward)();
        else (rtl ? forward : back)();
        zoom.moved = true;                         // the click that follows a swipe does nothing (said after the page
      }                                            // is turned: a new page starts unzoomed, unmoved)
    });
    stage.addEventListener("pointercancel", () => {
      if (down && down.leaf && leafNow === down.leaf) runLeaf(0);
      down = null;
      sheet.style.translate = "";
    });
    // the end screen: a swipe on it too (the phone), its buttons
    end.addEventListener("click", (event) => {
      const button = event.target.closest('[data-rd="back-to-pages"]');
      if (button) { event.preventDefault(); show(total - 1); }
    });
    let endDown = null;
    end.addEventListener("pointerdown", (event) => { endDown = { x: event.clientX, y: event.clientY }; });
    end.addEventListener("pointerup", (event) => {
      const was = endDown;
      endDown = null;
      if (!was || event.pointerType === "mouse") return;
      const dx = event.clientX - was.x;
      if (Math.abs(dx) > 50 && Math.abs(event.clientY - was.y) < 80) {
        if ((dx < 0) !== rtl) nextChapter(); else show(total - 1);
      }
    });

    // ── the strip of pages and its place ──
    if (thumbs) {
      thumbs.addEventListener("click", (event) => {
        const a = event.target.closest(".rd-thumb");
        if (!a) return;
        event.preventDefault();
        show(Number(a.dataset.n) - 1);
      });
    }
    root.addEventListener("click", (event) => {
      const el = event.target.closest('[data-rd="place"], [data-rd="page-prev"], [data-rd="page-next"]');
      if (!el) return;
      event.preventDefault();
      if (el.dataset.rd === "page-prev") { if (n > 0) show(Math.min(n, total) - 1); return; }
      if (el.dataset.rd === "page-next") { if (n < total) show(lastShown() + 1); return; }
      const where = el.dataset.place;
      book.classList.remove("strip-bottom", "strip-side", "strip-off");
      book.classList.add("strip-" + where);
      root.querySelectorAll('[data-rd="place"]').forEach((b) => {
        const on = b === el;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      fit();
      marks();
      post("/api/prefs", { manga_strip: where }).catch(() => {});
    });
    // (v5.44.233) «Две страницы: авто → всегда → выкл» — kept for every manga (prefs.manga_spread)
    root.addEventListener("click", (event) => {
      const button = event.target.closest('[data-rd="spread"]');
      if (!button) return;
      event.preventDefault();
      spread = { auto: "on", on: "off", off: "auto" }[spread];
      root.querySelectorAll('[data-rd="spread"]').forEach((b) => {
        b.dataset.spread = spread;
        b.setAttribute("aria-pressed", spread === "off" ? "false" : "true");
        const word = b.querySelector("[data-rd-spread-word]");
        if (word) word.textContent = SPREAD_WORDS[spread];
      });
      if (n < total) show(n, true);
      post("/api/prefs", { manga_spread: spread }).catch(() => {});
    });
    root.addEventListener("click", (event) => {
      const button = event.target.closest('[data-rd="flip"]');
      if (!button) return;
      event.preventDefault();
      flip = flip === "book" ? "off" : "book";
      dropLeaf();
      root.querySelectorAll('[data-rd="flip"]').forEach((b) => {
        b.dataset.flip = flip;
        b.setAttribute("aria-pressed", flip === "book" ? "true" : "false");
        const word = b.querySelector("[data-rd-flip-word]");
        if (word) word.textContent = flip === "book" ? "да" : "нет";
      });
      post("/api/prefs", { manga_flip: flip }).catch(() => {});
    });
    if (select) select.addEventListener("change", () => show(Number(select.value) - 1));
    if (slider) {
      slider.addEventListener("input", () => { if (atText) atText.textContent = slider.value; });
      slider.addEventListener("change", () => show(Number(slider.value) - 1));
    }

    // ── the keys ──
    document.addEventListener("keydown", (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.defaultPrevented) return;
      const target = event.target;
      if (target.closest && target.closest("input, select, textarea") && target !== slider) return;
      const key = event.key;
      if ((key === " " || key === "Enter") && target.closest && target.closest("button, a, summary")) return;
      if (target === slider && (key === "ArrowLeft" || key === "ArrowRight")) return;     // the slider's own
      if (key === "Escape" && list && !list.hidden) { openList(false); if (listButton) listButton.focus(); }
      else if (key === "ArrowLeft" && event.shiftKey) (rtl ? nextChapter : () => prevChapter(false))();
      else if (key === "ArrowRight" && event.shiftKey) (rtl ? () => prevChapter(false) : nextChapter)();
      else if (key === "ArrowLeft") (rtl ? forward : back)();
      else if (key === "ArrowRight") (rtl ? back : forward)();
      else if (key === " " && event.shiftKey) back();
      else if (key === " " || key === "PageDown") forward();
      else if (key === "PageUp") back();
      else if (key === "Home") show(0);
      else if (key === "End") show(total - 1);
      else return;
      event.preventDefault();
    });

    // ── right to left and back: the same page, the other way (no new page) ──
    function turnWay(way) {
      rtl = way === "rtl";
      data.mode = way;
      root.dataset.dir = way;
      root.querySelectorAll('[data-rd="mode"]').forEach((b) => {
        if (b.closest(".rd-seg") && b.dataset.mode !== "strip") b.dataset.mode = way;   // «По страницам» goes on so
        const on = b.dataset.mode === way;
        b.setAttribute("aria-pressed", on ? "true" : "false");
        b.classList.toggle("active", on && !!b.closest(".rd-dir"));
      });
      if (slider) slider.dir = rtl ? "rtl" : "ltr";
      root.querySelectorAll("[data-rd-on]").forEach((k) => { k.textContent = rtl ? "←" : "→"; });
      root.querySelectorAll("[data-rd-back-key]").forEach((k) => { k.textContent = rtl ? "→" : "←"; });
      root.querySelectorAll("[data-rd-swipe]").forEach((s) => { s.textContent = rtl ? "вправо" : "влево"; });
      links();
    }
    leaving = (way) => {
      if (way === "strip") {
        clearTimeout(saveTimer);
        post(data.progress, place()).catch(() => {}).finally(() => location.replace(withP(data.href, Math.min(n, total - 1) + 1)));
      } else turnWay(way);
    };
    siteHooks.push((reply) => {                    // the site's chapters: the end screen says where the next one is
      if (reply.end) end.innerHTML = reply.end;
      turnWay(data.mode);
      links();
    });

    // the page fills the window under the panel (and over the strip of pages when there is room for both)
    function fit() {
      if (phone) return;
      const panel = root.querySelector(".rd-panel");
      const places = root.querySelector(".rd-places");
      const room = window.innerHeight - (panel ? panel.offsetHeight : 0) - (places ? places.offsetHeight : 0) - 24;
      const under = book.classList.contains("strip-bottom") && thumbs ? thumbs.offsetHeight + 8 : 0;
      const height = room - under >= 420 ? room - under : room;      // a small window: the page first, the strip below
      root.style.setProperty("--rd-h", Math.max(240, Math.round(height)) + "px");
    }
    window.addEventListener("resize", () => {
      fit();
      // (v5.44.233) a window made wide or narrow, a phone unfolded or turned: two pages or one — the same place
      if (n < total && viewOf(n).length !== (second >= 0 ? 2 : 1)) show(n, true);
    });
    window.addEventListener("pagehide", () => {
      clearTimeout(saveTimer);
      postLast(data.progress, place());
    });

    fit();
    show(n, true);
    if (!phone) {                                  // the panel on top of the window: the page whole under it
      const top = root.getBoundingClientRect().top + window.scrollY;
      if (book.getBoundingClientRect().bottom > window.innerHeight && top > 0) window.scrollTo(0, top);
    }
  }

  // ── «Прокруткой» ───────────────────────────────────────────────────────────────────────────────────────────
  function stripMode() {
    const strip = root.querySelector(".rd-strip");
    const KEEP = 4;                                // chapters kept in the page at once: the oldest goes for a fifth
    const AHEAD = 2.5;                             // the next chapter is asked this many windows before the end
    const done = new Set();                        // chapters ticked in this visit
    let current = null;
    let loading = false;
    let saveTimer = 0;
    let shownPage = -1;
    const sections = () => Array.from(strip.querySelectorAll(".rd-chapter[data-chapter]"));
    const pagesOf = (section) => Array.from(section.querySelectorAll("img.rd-slice"));

    // where the strip is read: the chapter at the top of the window, its page there and how much of it is above
    function spot() {
      const edge = topEdge();
      for (const section of sections()) {
        const box = section.getBoundingClientRect();
        if (box.bottom <= edge) continue;
        const imgs = pagesOf(section);
        let index = 0;
        let lo = 0;
        let hi = imgs.length - 1;
        while (lo <= hi) {                         // the last page whose top is above the window's top (a pixel
          const mid = (lo + hi) >> 1;              // of rounding after a jump to a page's top — that page)
          if (imgs[mid].getBoundingClientRect().top <= edge + 1) { index = mid; lo = mid + 1; } else { hi = mid - 1; }
        }
        const rect = imgs[index] ? imgs[index].getBoundingClientRect() : null;
        const part = rect && rect.height > 0 ? Math.min(1, Math.max(0, (edge - rect.top) / rect.height)) : 0;
        return { section, page: index, part };
      }
      return null;
    }
    function topEdge() { return 0; }
    // the chapter after this one that the strip does not bring itself (the site's, another source's): the link of the
    // words after it ("" — none)
    function beyond(section) {
      const link = section.querySelector(".rd-between a.rd-end-next");
      return link ? link.getAttribute("href") : "";
    }
    function goTo(section, page, part) {
      const imgs = pagesOf(section);
      const img = imgs[Math.min(page, imgs.length - 1)];
      if (!img) return;
      const rect = img.getBoundingClientRect();
      window.scrollTo(0, window.scrollY + rect.top + part * rect.height - topEdge());
    }

    // the panel, the address and the title follow the chapter being read
    function follow(section) {
      if (section === current) return;
      current = section;
      const key = section.dataset.chapter;
      data.chapter = key;
      data.label = section.dataset.label;
      if (label) label.textContent = phone ? section.dataset.label : section.dataset.full;
      const all = sections();
      arrow("prev", section.dataset.prev ? chapterHref(section.dataset.prev) : (section === all[0] && data.prev ? data.prev.href : ""));
      arrow("next", section.dataset.next ? chapterHref(section.dataset.next) : beyond(section));
      if (list) list.querySelectorAll("li[data-chapter]").forEach((li) => li.classList.toggle("current", li.dataset.chapter === key));
      document.title = section.dataset.label + " — " + data.name + " — Local Booru";
      shownPage = -1;
    }

    function save(now, extra) {
      const at = spot();
      if (!at) return;
      const body = Object.assign({ chapter: at.section.dataset.chapter, page: at.page, part: Number(at.part.toFixed(4)) },
        extra || {});
      history.replaceState(history.state, "", chapterHref(body.chapter));
      if (now) postLast(data.progress, body);
      else post(data.progress, body).catch(() => {});
    }

    function tick(section) {
      const key = section.dataset.chapter;
      if (done.has(key)) return;
      done.add(key);
      post(data.progress, { chapter: key, page: Math.max(0, pagesOf(section).length - 1), part: 1, done: true })
        .catch(() => { done.delete(key); });
      const row = list && list.querySelector('li[data-chapter="' + CSS.escape(key) + '"]');
      if (row) row.classList.add("read");
    }

    // the next chapter, glued below the strip; the oldest one leaves (the place kept)
    async function more() {
      const all = sections();
      const last = all[all.length - 1];
      if (loading || !last || !last.dataset.next || !data.chapterApi) return;
      loading = true;
      try {
        const response = await fetch(data.chapterApi.replace("{key}", encodeURIComponent(last.dataset.next)),
          { credentials: "same-origin" });
        const answer = await response.json();
        if (!response.ok || !answer.ok) throw new Error(answer.error || "глава не открылась");
        if (strip.querySelector('.rd-chapter[data-chapter="' + CSS.escape(String(answer.id)) + '"]')) return;
        const section = document.createElement("section");
        section.className = "rd-chapter";
        Object.assign(section.dataset, { chapter: answer.id, label: answer.label, full: answer.full || answer.label,
          prev: answer.prev || "", next: answer.next || "", pages: String(answer.pages.length) });
        const head = document.createElement("h2");
        head.className = "rd-chapter-head";
        head.textContent = answer.full || answer.label;
        section.append(head);
        answer.pages.forEach((p, k) => {
          const img = document.createElement("img");
          img.className = "reader-image rd-slice";
          img.id = "c" + answer.id + "-p" + (k + 1);
          img.alt = "";
          img.decoding = "async";
          if (k > 1) img.loading = "lazy";
          if (p.w > 0 && p.h > 0) { img.width = p.w; img.height = p.h; }
          img.src = p.src;
          section.append(img);
        });
        if (answer.between) section.insertAdjacentHTML("beforeend", answer.between);
        strip.append(section);
        while (sections().length > KEEP) {         // the oldest leaves; what is read stays in its place
          const first = sections()[0];
          if (first === current) break;
          const before = sections()[1].getBoundingClientRect().top;
          first.remove();
          const after = sections()[0].getBoundingClientRect().top;
          window.scrollBy(0, after - before);
        }
      } catch (err) {
        say(label || root, "Следующая глава не открылась: " + err.message, true);
      } finally {
        loading = false;
      }
    }

    // ── scrolling: the panel, the place, the ticks, the next chapter ──
    let lastY = window.scrollY;
    let pending = false;
    function onScroll() {
      pending = false;
      const y = window.scrollY;
      const dy = y - lastY;
      lastY = y;
      if (!list || list.hidden) {
        const panel = bars[0];
        const low = panel ? panel.offsetHeight + 40 : 80;
        if (dy > 4 && y > low) barsShown(false);
        else if (dy < -4 || y < 40) barsShown(true);
      }
      const at = spot();
      if (at) {
        follow(at.section);
        if (at.page !== shownPage) {
          shownPage = at.page;
          counter(at.page, pagesOf(at.section).length, false);
        }
      }
      for (const section of sections()) {          // read to its end: its last page's bottom in the window
        const imgs = pagesOf(section);
        const last = imgs[imgs.length - 1];
        if (last && last.getBoundingClientRect().bottom <= window.innerHeight + 2 && window.scrollY > 0) tick(section);
      }
      if (strip.getBoundingClientRect().bottom - window.innerHeight < AHEAD * window.innerHeight) more();
      clearTimeout(saveTimer);
      saveTimer = setTimeout(() => save(false), 1200);
    }
    window.addEventListener("scroll", () => {
      if (!pending) {
        pending = true;
        requestAnimationFrame(onScroll);
      }
    }, { passive: true });
    window.addEventListener("pagehide", () => save(true));
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") save(true); });

    // a tap on the strip (the phone): the panels shown or hidden
    if (phone) {
      strip.addEventListener("click", (event) => {
        if (event.target.closest("a, button")) return;
        barsShown(root.classList.contains("rd-bare"));
      });
    }

    // ── the panel: the page of the chapter, the width ──
    const jump = (k) => { if (current) goTo(current, Math.max(0, k), 0); };
    root.addEventListener("click", (event) => {
      const el = event.target.closest('[data-rd="width"], [data-rd="page-prev"], [data-rd="page-next"]');
      if (!el) return;
      event.preventDefault();
      const at = spot();
      if (el.dataset.rd === "page-prev") { if (at) jump(at.part > 0.02 ? at.page : at.page - 1); return; }
      if (el.dataset.rd === "page-next") { if (at) jump(at.page + 1); return; }
      const width = el.dataset.width;
      strip.style.setProperty("--rd-w", width === "full" ? "100%" : width + "px");
      strip.dataset.width = width;
      root.querySelectorAll('[data-rd="width"]').forEach((b) => {
        const on = b === el;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      if (at) goTo(at.section, at.page, at.part);
      post("/api/prefs", { manhwa_width: width }).catch(() => {});
    });
    if (select) select.addEventListener("change", () => jump(Number(select.value) - 1));
    if (slider) {
      slider.addEventListener("input", () => { if (atText) atText.textContent = slider.value; });
      slider.addEventListener("change", () => jump(Number(slider.value) - 1));
    }

    // ── the keys: ↑ ↓ Space — the browser's own; Shift+← → (and ← →) — the chapter; Home / End — its start, its end ──
    document.addEventListener("keydown", (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.defaultPrevented) return;
      const target = event.target;
      if (target.closest && target.closest("input, select, textarea")) return;
      const key = event.key;
      if (key === "Escape" && list && !list.hidden) { openList(false); if (listButton) listButton.focus(); }
      else if (key === "ArrowLeft" || key === "ArrowRight") {
        const section = current;
        if (!section) return;
        const target2 = key === "ArrowLeft" ? section.dataset.prev : section.dataset.next;
        if (target2) location.href = chapterHref(target2);
        else if (key === "ArrowRight" && beyond(section)) location.href = beyond(section);
        else return;
      } else if (key === "Home" && current) goTo(current, 0, 0);
      else if (key === "End" && current) {
        const imgs = pagesOf(current);
        const last = imgs[imgs.length - 1];
        if (!last) return;
        const rect = last.getBoundingClientRect();
        window.scrollTo(0, window.scrollY + rect.bottom - window.innerHeight);
      } else return;
      event.preventDefault();
    });

    leaving = () => {                               // «По страницам»: the page at the top of the window
      clearTimeout(saveTimer);
      const at = spot();
      const key = at ? at.section.dataset.chapter : data.chapter;
      const page = at ? at.page + 1 : 1;
      post(data.progress, { chapter: key, page: page - 1, part: at ? Number(at.part.toFixed(4)) : 0 })
        .catch(() => {}).finally(() => location.replace(withP(chapterHref(key), page)));
    };
    siteHooks.push((reply) => {                     // the words after the folder's chapters the site's come after
      Object.entries(reply.betweens || {}).forEach(([key, html]) => {
        const section = strip.querySelector('.rd-chapter[data-chapter="' + CSS.escape(key) + '"]');
        const old = section && section.querySelector(".rd-between");
        if (old) old.outerHTML = html;
      });
      const now = current;                          // the panel's › — the site's next chapter too
      current = null;
      if (now) follow(now);
    });

    // ── the start: the place found again ──
    const first = sections()[0];
    if (first) {
      const page = Number(data.page || 0);
      const part = Number(data.part || 0);
      if (page > 0 || part > 0) goTo(first, page, part);
      follow(first);
      counter(page, pagesOf(first).length, false);
    }
    lastY = window.scrollY;                       // the panel is shown on arrival, wherever the strip opens
    onScroll();
  }

  if (root.dataset.mode === "strip") stripMode(); else pagesMode();
  if (data.siteApi) setTimeout(() => askSite(0), 300);
})();
