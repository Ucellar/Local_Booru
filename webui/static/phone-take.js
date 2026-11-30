// Local Booru — «Взять с собой» (v5.44.234; the owner chose it from the list of ideas, 29.11.2026: «манга и манхва
// делай все»): chapters of a manga or a manhwa kept on the phone and read without the computer.
// A title's page of the phone has the box (webui/pages/phone.py take_box): «Взять непрочитанные», «Взять все»,
// «Убрать с телефона».  Taking a chapter is asking its reader's page and everything that page shows — its pictures,
// styles and scripts — and putting them into the browser's box (Cache Storage, TAKE); the phone's service worker
// (static/phone-sw.js) gives them back when the computer does not answer.  What is taken is noted in the phone's
// own memory (localStorage «m-taken»: the reader's address → the title, the chapter, its size and what was kept for
// it), and «С собой» (/m/taken) lists it — that page is kept by the service worker too.
// The browser keeps such a box only for a page opened by a protected address (https — the owner's server, Tailscale
// HTTPS): by a plain http address the box says so and takes nothing.
// What is read without the computer is not noted as read on it (the reader's word of the place does not reach it).
(() => {
  "use strict";
  const TAKE = "lb-phone-take-v1";
  const KEY = "m-taken";
  const can = !!(window.isSecureContext && window.caches && navigator.serviceWorker);
  const CANNOT = "Телефон открыл программу по незащищённому адресу (http) — браузер не даёт страницам хранить главы. "
    + "По защищённому адресу (https) «Взять с собой» работает.";
  const $ = (selector, root) => (root || document).querySelector(selector);
  const $$ = (selector, root) => Array.from((root || document).querySelectorAll(selector));
  const pathOf = (href) => new URL(href, location.href).pathname;

  function taken() {
    try {
      const data = JSON.parse(localStorage.getItem(KEY) || "{}");
      return data && typeof data === "object" ? data : {};
    } catch (_) {
      return {};
    }
  }
  function keep(data) {
    try { localStorage.setItem(KEY, JSON.stringify(data)); } catch (_) { /* the box is full: said by the taking */ }
  }
  function sizeWords(bytes) {
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(bytes >= 10485760 ? 0 : 1).replace(".", ",") + " МБ";
    return Math.max(1, Math.round(bytes / 1024)) + " КБ";
  }
  function plural(n, one, few, many) {
    const d = n % 10, h = n % 100;
    return n + " " + (d === 1 && h !== 11 ? one : d >= 2 && d <= 4 && (h < 12 || h > 14) ? few : many);
  }
  const chapters = (n) => plural(n, "глава", "главы", "глав");

  // ── a chapter into the box ──
  async function takeOne(item, title, kind, step, halted) {
    const box = await caches.open(TAKE);
    const path = pathOf(item.href);
    const answer = await fetch(path, { credentials: "same-origin" });
    if (!answer.ok) throw new Error("компьютер ответил " + answer.status);
    const text = await answer.clone().text();
    const page = new DOMParser().parseFromString(text, "text/html");
    const urls = new Set();
    const add = (value) => {
      if (!value) return;
      const address = new URL(value, location.origin + path);
      if (address.origin === location.origin) urls.add(address.pathname + address.search);
    };
    $$('link[rel="stylesheet"][href]', page).forEach((node) => add(node.getAttribute("href")));
    $$("script[src]", page).forEach((node) => add(node.getAttribute("src")));
    $$("img", page).forEach((node) => { add(node.getAttribute("src")); add(node.getAttribute("data-src")); });
    let data = {};
    try { data = JSON.parse(($(".rd-data", page) || {}).textContent || "{}") || {}; } catch (_) { data = {}; }
    (data.pages || []).forEach((p) => add(p && p.src));
    const list = [...urls];
    let bytes = text.length;
    for (let k = 0; k < list.length; k++) {          // one after another: the computer serves the reading too
      if (halted()) throw new Error("остановлено");
      const url = list[k];
      const there = await box.match(url);
      if (there) {
        if (!url.startsWith("/static/")) bytes += (await there.blob()).size;
      } else {
        const got = await fetch(url, { credentials: "same-origin" });
        if (!got.ok) throw new Error("страница главы не пришла (" + got.status + ")");
        const blob = await got.blob();
        if (!url.startsWith("/static/")) bytes += blob.size;
        await box.put(url, new Response(blob, {
          headers: { "Content-Type": got.headers.get("Content-Type") || blob.type || "application/octet-stream" } }));
      }
      if (step) step(k + 1, list.length);
    }
    await box.put(path, answer);                     // the reader's page last: a chapter in the box is whole
    const all = taken();
    all[path] = { title, kind, label: item.label, pages: (data.pages || []).length, bytes, at: Date.now(),
      urls: list.filter((url) => !url.startsWith("/static/")) };
    keep(all);
  }

  async function drop(paths) {
    const all = taken();
    const gone = paths.filter((path) => all[path]);
    const urls = new Set();
    gone.forEach((path) => { (all[path].urls || []).forEach((url) => urls.add(url)); delete all[path]; });
    Object.values(all).forEach((entry) => (entry.urls || []).forEach((url) => urls.delete(url)));
    keep(all);
    if (!window.caches) return;
    const box = await caches.open(TAKE);
    await Promise.all([...gone, ...urls].map((url) => box.delete(url)));
  }

  // ── the box of a title's page ──
  function titleBox(root) {
    let data = {};
    try { data = JSON.parse($("[data-take-data]", root).textContent || "{}") || {}; } catch (_) { data = {}; }
    const items = (data.items || []).map((item) => Object.assign({ path: pathOf(item.href) }, item));
    const open = $("[data-take-open]", root);
    const more = $("[data-take-more]", root);
    const said = $("[data-take-said]", root);
    const word = $("[data-take-word]", root);
    const buttons = { unread: $('[data-take="unread"]', root), all: $('[data-take="all"]', root),
      drop: $('[data-take="drop"]', root), stop: $('[data-take="stop"]', root) };
    let busy = false;
    let halt = false;

    function paint() {
      const all = taken();
      const have = items.filter((item) => all[item.path]);
      const left = items.filter((item) => !all[item.path]);
      const unread = left.filter((item) => !item.read);
      const bytes = have.reduce((sum, item) => sum + (all[item.path].bytes || 0), 0);
      word.textContent = have.length ? "С собой: " + (items.length > 1 ? have.length + " из " + items.length : "взято")
        + " · " + sizeWords(bytes) : "Взять с собой";
      root.classList.toggle("has-taken", have.length > 0);
      const one = items.length === 1;
      buttons.unread.hidden = busy || !can || one || !unread.length || unread.length === left.length;
      buttons.unread.textContent = "Взять непрочитанные: " + chapters(unread.length);
      buttons.all.hidden = busy || !can || !left.length;
      buttons.all.textContent = one ? "Взять на телефон" : left.length === items.length
        ? "Взять все: " + chapters(left.length) : "Взять остальные: " + chapters(left.length);
      buttons.drop.hidden = busy || !have.length;
      buttons.drop.textContent = one ? "Убрать с телефона" : "Убрать с телефона: " + chapters(have.length);
      buttons.stop.hidden = !busy;
      // the rows of the chapters: «с собой»
      $$(".m-ch > a").forEach((link) => {
        const row = link.closest(".m-ch");
        row.classList.toggle("taken", !!all[pathOf(link.getAttribute("href"))]);
      });
      if (!can && !busy && !said.textContent) said.textContent = CANNOT;
    }

    async function take(list) {
      if (busy || !list.length) return;
      busy = true;
      halt = false;
      paint();
      if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
      let done = 0;
      try {
        for (const item of list) {
          said.textContent = "Беру с собой: " + item.label + " (" + (done + 1) + " из " + list.length + ")…";
          await takeOne(item, data.title || "", data.kind || "", (k, n) => {
            said.textContent = "Беру с собой: " + item.label + " (" + (done + 1) + " из " + list.length
              + ") — " + Math.round(100 * k / Math.max(1, n)) + "%";
          }, () => halt);
          done += 1;
          paint();
        }
        said.textContent = "Готово: " + (list.length === 1 ? "взято на телефон" : "взято " + chapters(done))
          + ". Читается и без связи с компьютером — «С собой».";
      } catch (error) {
        const why = error && error.name === "QuotaExceededError" ? "на телефоне не хватило места"
          : (error && error.message) || "нет связи с компьютером";
        said.textContent = (halt ? "Остановлено" : "Не получилось: " + why) + ". Взято: " + chapters(done) + ".";
      } finally {
        busy = false;
        paint();
      }
    }

    open.addEventListener("click", () => {
      more.hidden = !more.hidden;
      open.setAttribute("aria-expanded", more.hidden ? "false" : "true");
    });
    root.addEventListener("click", (event) => {
      const button = event.target.closest("[data-take]");
      if (!button) return;
      const all = taken();
      const left = items.filter((item) => !all[item.path]);
      if (button.dataset.take === "unread") take(left.filter((item) => !item.read));
      else if (button.dataset.take === "all") take(left);
      else if (button.dataset.take === "stop") halt = true;
      else if (button.dataset.take === "drop") {
        drop(items.map((item) => item.path)).then(() => { said.textContent = "Убрано с телефона."; paint(); },
          () => { said.textContent = "Не убралось — попробуйте ещё раз."; paint(); });
      }
    });
    paint();
  }

  // ── «С собой»: everything taken, by its titles ──
  function takenPage(root) {
    const list = $("[data-taken-list]", root);
    const none = $("[data-taken-none]", root);
    const total = $("[data-taken-size]", root);
    const cannot = $("[data-taken-cannot]", root);
    function el(tag, cls, text) {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    }
    function paint() {
      const all = taken();
      const paths = Object.keys(all).sort((a, b) => (all[a].at || 0) - (all[b].at || 0));
      list.textContent = "";
      none.hidden = paths.length > 0;
      if (!can && !paths.length) { cannot.textContent = CANNOT; cannot.hidden = false; }
      const groups = new Map();
      paths.forEach((path) => {
        const name = all[path].title || "Без названия";
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(path);
      });
      let bytes = 0;
      groups.forEach((members, name) => {
        const section = el("section", "m-taken-title");
        const head = el("div", "m-taken-head");
        head.append(el("h2", "m-sub", name));
        const away = el("button", "m-link m-taken-drop", "Убрать");
        away.type = "button";
        away.addEventListener("click", () => { drop(members).then(paint, paint); });
        head.append(away);
        section.append(head);
        const rows = el("ol", "m-chapters");
        members.forEach((path) => {
          const entry = all[path];
          bytes += entry.bytes || 0;
          const row = el("li", "m-ch taken");
          const link = el("a");
          link.href = path;
          const text = el("span", "m-ch-text");
          text.append(el("span", "mh-ch-label", entry.label || name));
          text.append(el("span", "m-ch-note", [entry.pages ? plural(entry.pages, "страница", "страницы", "страниц") : "",
            sizeWords(entry.bytes || 0)].filter(Boolean).join(" · ")));
          link.append(text);
          row.append(link);
          rows.append(row);
        });
        section.append(rows);
        list.append(section);
      });
      total.hidden = !paths.length;
      total.textContent = "Всего на телефоне: " + chapters(paths.length) + " · " + sizeWords(bytes)
        + ". Прочитанное без связи на компьютере не отмечается.";
    }
    paint();
  }

  $$("[data-take-box]").forEach(titleBox);
  $$("[data-taken-page]").forEach(takenPage);
  // «Компьютер не отвечает»: the way to what was taken
  const link = $("[data-taken-link]");
  if (link && Object.keys(taken()).length) link.hidden = false;
})();
