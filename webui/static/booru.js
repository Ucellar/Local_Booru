// Local Booru pages: looks, the tag drawer, tag hints while typing, arrow keys, buttons on the post page.
(() => {
  "use strict";

  const root = document.documentElement;

  // (v5.44.158) While a page comes in, its content is drawn a little off its place (booru.css: lb-come…): by how much
  // right now, across and down.  What is measured from the window's edge at that moment (getBoundingClientRect) is
  // put right by it — the count of pictures that fit the window and the room of a card's picture are the same
  // whether the page still moves or stands.
  function comingOff() {
    const main = document.querySelector("main.content");
    const moved = main ? getComputedStyle(main).transform : "";
    if (!moved || moved === "none") return [0, 0];
    try {
      const m = new DOMMatrixReadOnly(moved);
      return [m.m41 || 0, m.m42 || 0];
    } catch (_) {
      return [0, 0];
    }
  }

  // The look and the thumbnail size are kept by the program (one file for the window and any browser).
  function remember(key, value) {
    postJson("/api/prefs", { [key]: value }).catch((err) => console.warn("prefs not saved:", err.message));
  }

  // ── looks ────────────────────────────────────────────────────────────────
  function skinMenu() {
    return document.querySelector(".skin-menu");
  }

  function openSkinMenu(open) {
    const menu = skinMenu();
    if (!menu) return;
    const list = menu.querySelector(".skin-list");
    const button = menu.querySelector(".skin-button");
    list.hidden = !open;
    button.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      // (v5.44.158) measured as it stands, not as it is drawn while it opens (booru.css: lb-drop — smaller and
      // higher for a moment): the opening begins when the place and the height are known
      list.style.animation = "none";
      // the list hangs from the button's right edge; a button near the left edge (a header that wrapped) — from its
      // left edge, or the list would start outside the window
      list.style.left = "";
      list.style.right = "";
      if (list.getBoundingClientRect().left < 8) {
        list.style.left = "0";
        list.style.right = "auto";
      }
      // (v5.44.59) as tall as the window has room for below it: a header that wrapped in a narrow window (one more
      // item in the menu — «Манхва») puts the list lower than the 72 px of the stylesheet allow for
      list.style.maxHeight = "";
      const room = window.innerHeight - list.getBoundingClientRect().top - 8;
      if (room < list.getBoundingClientRect().height) list.style.maxHeight = Math.max(160, room) + "px";
      list.style.animation = "";
      const current = list.querySelector(".skin-item.active") || list.querySelector(".skin-item");
      if (current) current.focus();
    }
  }

  // The clock of the «Win98» taskbar (hidden in the other looks).
  function tick() {
    const clock = document.querySelector(".tray-clock");
    if (!clock || getComputedStyle(clock).display === "none") return;
    clock.textContent = new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }
  setInterval(tick, 15000);
  document.addEventListener("DOMContentLoaded", tick);

  // (v5.44.159) The window of tabs colours its strip as the page shown in it (ui/web_tabs.py): when the look of a page
  // is changed, the window is told — the tab asks the page its colours again.  The main window and a browser have no
  // strip: the first has nothing to do, the second is not asked.
  let lookTold = 0;
  function lookChanged() {
    if (!navigator.userAgent.includes("QtWebEngine")) return;
    clearTimeout(lookTold);
    lookTold = setTimeout(() => { postJson("/api/app/look", {}).catch(() => { /* no window to tell */ }); }, 120);
  }

  // Every page of the menu keeps a look of its own (data-skin-key); «gallery» — the page looks like the gallery.
  function showSkin(id) {
    const link = document.getElementById("skin-css");
    if (link && root.dataset.skin !== id) {
      link.addEventListener("load", tick, { once: true });
      link.addEventListener("load", lookChanged, { once: true });
      link.href = "/static/skins/" + id + ".css";
    }
    root.dataset.skin = id;
  }

  function markSkin(choice) {
    document.querySelectorAll(".skin-item[data-skin]").forEach((item) => {
      const on = item.dataset.skin === choice;
      item.classList.toggle("active", on);
      item.setAttribute("aria-checked", on ? "true" : "false");
    });
  }

  function applySkin(choice) {
    const key = root.dataset.skinKey || "skin";
    const id = choice === "gallery" ? (root.dataset.gallerySkin || "auto") : choice;
    showSkin(id);
    if (key === "skin") root.dataset.gallerySkin = id;
    remember(key, choice);
    markSkin(choice);
    resetVariant(id, choice === "gallery");
  }

  // (v5.44.45–46) The side of a look just chosen: its own (dark or light), «как у галереи» — the gallery's; a side
  // chosen before for this page is forgotten (prefs: "" drops it).  The switch shows only for looks with both sides.
  function resetVariant(id, follows) {
    const item = document.querySelector(`.skin-item[data-skin="${CSS.escape(id)}"]`);
    const toggles = !!item && item.dataset.toggle === "1";
    const own = (item && item.dataset.variant) || "light";
    const side = follows && toggles && root.dataset.galleryVariant ? root.dataset.galleryVariant : own;
    showVariant(side, toggles);
    if ((root.dataset.skinKey || "skin") === "skin") root.dataset.galleryVariant = side;
    remember(root.dataset.variantKey || "skin_variant", "");
  }

  function showVariant(side, toggles) {
    root.dataset.variant = side;
    lookChanged();
    const control = document.querySelector(".skin-variant");
    if (!control) return;
    if (toggles !== undefined) control.hidden = !toggles;
    control.querySelectorAll(".skin-vbtn[data-variant]").forEach((b) => {
      const on = b.dataset.variant === side;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  // «Это оформление — на всех страницах»: the gallery gets it, the other pages look like the gallery.
  async function skinForAll() {
    const id = root.dataset.skin;
    const side = root.dataset.variant || "light";        // (v5.44.46) every page gets this side too
    try {
      await postJson("/api/prefs", { looks_all: id, skin_variant: side });
    } catch (err) {
      toast("Не сохранилось: " + err.message, true);
      return;
    }
    root.dataset.gallerySkin = id;
    root.dataset.galleryVariant = side;
    const follow = document.querySelector(".skin-follow");
    const chosen = document.querySelector(`.skin-item[data-skin="${CSS.escape(id)}"]`);
    if (follow && chosen) {
      follow.querySelector(".swatches").innerHTML = chosen.querySelector(".swatches").innerHTML;
      follow.querySelector("small").textContent = `Сейчас там «${chosen.querySelector("b").textContent}»`;
    }
    markSkin((root.dataset.skinKey || "skin") === "skin" ? id : "gallery");
    toast("Это оформление теперь на всех страницах");
  }

  // ── the tag drawer (looks that hide the tag column) ──────────────────────
  function setDrawer(open) {
    root.classList.toggle("drawer-open", open);
    const backdrop = document.querySelector(".drawer-backdrop");
    if (backdrop) backdrop.hidden = !open;
    const toggle = document.querySelector(".drawer-toggle");
    if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      const close = document.querySelector(".drawer-close");
      if (close && getComputedStyle(close).display !== "none") close.focus();
    } else if (toggle && document.activeElement && document.activeElement.closest(".sidebar")) {
      toggle.focus();
    }
  }

  // ── small helpers ────────────────────────────────────────────────────────
  async function postJson(url, body) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    let data = {};
    try { data = await response.json(); } catch (_) { data = {}; }
    if (!response.ok || data.ok === false) {
      const error = new Error(data.error || ("Сервер ответил " + response.status));
      error.data = data;                       // the whole answer (e.g. which field a form must fix)
      throw error;
    }
    return data;
  }

  function statusFor(el) {
    // the status line of the button's own block (a sidebar box, a row of tool buttons, a form)
    const box = el.closest(".box, .tool-actions, .select-bar, form, dialog");
    return box ? box.querySelector(".action-status") : null;
  }

  // Text to the clipboard: true when it is there.  First the old way — a hidden text field and «copy»: the program's
  // window lets pages do that, while its clipboard API is not given to them (asked for it, the window never answered
  // before v5.23.1, and «Скопировать» waited forever).  The API only when that fails, and not for ever.
  async function copyText(text) {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.setAttribute("aria-hidden", "true");
    area.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;";
    const focused = document.activeElement;
    document.body.appendChild(area);
    area.select();
    let done = false;
    try { done = document.execCommand("copy"); } catch (_) { done = false; }
    area.remove();
    if (focused && focused !== document.body && focused.focus) focused.focus({ preventScroll: true });
    if (done) return true;
    if (!navigator.clipboard || !navigator.clipboard.writeText) return false;
    try {
      await Promise.race([navigator.clipboard.writeText(text),
        new Promise((_, refuse) => { setTimeout(() => refuse(new Error("no answer")), 3000); })]);
      return true;
    } catch (_) {
      return false;
    }
  }

  // A short message: next to the button when it has a status line, else a note in the corner.
  function say(el, text, isError) {
    const status = (el && statusFor(el)) || document.querySelector(".action-status");
    if (status) {
      status.textContent = text;
      status.style.color = isError ? "var(--danger)" : "";
      return;
    }
    toast(text, isError);
  }

  // A note in the corner of the window (a status line in a sidebar may be out of sight).
  function toast(text, isError) {
    let note = document.querySelector(".toast");
    if (!note) {
      note = document.createElement("div");
      note.className = "toast";
      note.setAttribute("role", "status");
      document.body.appendChild(note);
    }
    note.textContent = text;
    note.classList.toggle("error", !!isError);
    note.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { note.hidden = true; }, 3500);
  }

  // The program window (Qt WebEngine) can do more: its own video player, the clipboard with files,
  // dragging files out with their tags.
  const inApp = navigator.userAgent.includes("QtWebEngine");
  if (inApp) root.dataset.app = "qt";

  async function appRequest(name, body) {
    return postJson("/api/app/" + name, body || {});
  }

  function typing(target) {
    if (!target) return false;
    const tag = target.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
  }

  // The same page once more, as it is now: (v5.44.55) by a «replace» it gives way softly (a reload just jumps); an
  // address with #… would only scroll — that one is reloaded.
  function showAgain() {
    if (location.hash) location.reload();
    else location.replace(location.href);
  }

  // (v5.44.116) the page before this one is the program's own: the history's entries before this one (the Navigation
  // API lists only the program's), without it — the page that opened this one (document.referrer: the program tells
  // its addresses only to itself — «Referrer-Policy: same-origin»)
  function programBefore() {
    if (history.length < 2) return false;
    const nav = window.navigation;
    if (nav && nav.currentEntry && typeof nav.entries === "function") {
      // (v5.44.117) the entry just before this one, and the program's: a new tab's first entry (about:blank) is not
      // a page to go back to (canGoBack said «yes» there — the button showed, the header grew after the page was laid
      // out, and the card's picture jumped when it came: webui_viewer V2)
      const index = nav.currentEntry.index;
      const before = index > 0 ? nav.entries()[index - 1] : null;
      try {
        return !!before && !!before.url && new URL(before.url).origin === location.origin;
      } catch (_) {
        return false;
      }
    }
    try {
      return new URL(document.referrer).origin === location.origin;
    } catch (_) {
      return false;
    }
  }

  // (v5.44.116) «←» of the header — shown only when there is the program's page to go back to; (v5.44.117) decided
  // here, before anything measures the page: the button can make the header a row taller, and the card's picture is
  // fitted to the room under it (fitPicture)
  const topBack = document.querySelector(".top .top-back");
  if (topBack) {
    topBack.hidden = !programBefore();
    window.addEventListener("pageshow", (event) => { if (event.persisted) topBack.hidden = !programBefore(); });
  }

  // ── buttons ──────────────────────────────────────────────────────────────
  const actions = {
    // (v5.44.116) «←» of the header: back to the program's page before (html._back_button; hidden — there is none)
    "history-back": () => history.back(),

    "skin-menu": () => openSkinMenu(skinMenu().querySelector(".skin-list").hidden),

    skin(el) {
      applySkin(el.dataset.skin);
      openSkinMenu(false);
      const button = skinMenu().querySelector(".skin-button");
      if (button) button.focus();
    },

    // (v5.44.45) the light / dark switch of this page's look — just flips the attribute, the stylesheet has both sides
    variant(el) {
      const value = el.dataset.variant;
      showVariant(value);
      if ((root.dataset.skinKey || "skin") === "skin") root.dataset.galleryVariant = value;
      remember(root.dataset.variantKey || "skin_variant", value);
    },

    "skin-all"() {
      openSkinMenu(false);
      skinForAll();
      const button = skinMenu().querySelector(".skin-button");
      if (button) button.focus();
    },

    // (v5.44.55) «Плавные переходы» — on every page (static/motion.js reads it on the next page; this one at once);
    // (v5.44.158) three positions: «Нет», «Спокойные», «Заметные»
    motion(el) {
      const level = ["none", "calm", "vivid"].includes(el.dataset.level) ? el.dataset.level : "vivid";
      const group = el.closest(".skin-motion");
      (group ? group.querySelectorAll("[data-level]") : []).forEach((b) => {
        b.classList.toggle("active", b === el);
        b.setAttribute("aria-pressed", b === el ? "true" : "false");
      });
      const still = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const on = level !== "none" && !still;
      root.dataset.motionPref = level;
      root.dataset.motion = on ? "on" : "off";
      root.dataset.motionLevel = on ? level : "off";
      remember("motion", level);
    },

    drawer: () => setDrawer(!root.classList.contains("drawer-open")),

    "thumb-size"(el) {
      const size = el.dataset.size;
      root.dataset.thumb = size;
      remember("thumbs", size);
      el.parentElement.querySelectorAll("[data-size]").forEach((b) => {
        const on = b === el;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      requestAnimationFrame(() => fitPageCount(true));    // other cells: another number of pictures fits the window
    },

    "toggle-fit": (el, event) => {
      const img = postPicture();
      if (!img) return;
      if (!img.classList.contains("fit")) { setZoom(0); return; }   // full → fit back to the window
      // fit → full: show the full size at the very spot the click landed (a click on the button — the centre)
      const onImg = !!(event && event.target === img);
      const rect = img.getBoundingClientRect();
      const fx = onImg && rect.width ? (event.clientX - rect.left) / rect.width : 0.5;
      const fy = onImg && rect.height ? (event.clientY - rect.top) / rect.height : 0.5;
      zoomToPoint(fx, fy, onImg ? event : null);
    },

    "fit-always-original": () => {
      remember("post_fit", "original");
      document.body.dataset.postFit = "original";
      setZoom(1);
    },

    "fit-always-fit": () => {
      remember("post_fit", "fit");
      document.body.dataset.postFit = "fit";
      setZoom(0);
    },

    "fit-note-off": () => {
      remember("fit_note", "off");
      document.body.dataset.fitNote = "off";
      fitPicture();
    },

    "page-jump": (el) => jumpToPage(el.closest(".page-jump")),

    // (v5.44.230) «Позже» of «Вышла новая версия» (core/release_check.py): the line goes until the next release
    async "release-later"(el) {
      try {
        await postJson("/api/release/later", { release: el.dataset.release || "" });
        const line = el.closest(".release-notice");
        if (line) line.remove();
      } catch (err) {
        say(el, err.message, true);
      }
    },

    // (v5.44.230) «Сохранённые поиски» of the gallery's side column (core/saved_searches.py)
    async "search-save"(el) {
      el.disabled = true;
      try {
        await postJson("/api/searches", { action: "save", tags: el.dataset.tags || "", section: el.dataset.section || "",
                                          source: el.dataset.source || "", order: el.dataset.order || "" });
        showAgain();
      } catch (err) {
        el.disabled = false;
        say(el, err.message, true);
      }
    },
    async "search-forget"(el) {
      el.disabled = true;
      try {
        await postJson("/api/searches", { action: "remove", id: el.dataset.id || "" });
        const row = el.closest("li");
        const box = el.closest(".saved-box");
        if (row) row.remove();
        if (box && !box.querySelector("li")) showAgain();          // the last one: the box goes (or offers to keep)
      } catch (err) {
        el.disabled = false;
        say(el, err.message, true);
      }
    },

    "nv-toggle": () => { if (nativeVideo) nativeVideo.toggle(); },
    "nv-resume": () => { if (nativeVideo) nativeVideo.resumeHere(); },
    "nv-restart": () => { if (nativeVideo) nativeVideo.restart(); },

    "nv-mute": () => { if (nativeVideo) nativeVideo.mute(); },
    "nv-gear": () => { if (nativeVideo) nativeVideo.menu(); },
    // (v5.44.228) the speed: a click — the next faster one (after the fastest — the slowest), Shift+click — slower
    "nv-rate": (el, event) => { if (nativeVideo) nativeVideo.rateStep(event && event.shiftKey ? -1 : 1, true); },

    // ⛶: this same player over the whole screen (and back)
    async "nv-full"(el) {
      try {
        if (nativeVideo) nativeVideo.fullscreen();
        else await appRequest("play-video", { id: Number(el.dataset.id) });
      } catch (err) {
        say(el, err.message, true);
      }
    },

    // the video did not open here: the window's own player (mpv where it is installed) instead
    async "nv-player"(el) {
      try {
        if (nativeVideo) await nativeVideo.inPlayer();
        else await appRequest("play-video", { id: Number(el.dataset.id) });
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async rate(el) {
      const id = el.dataset.id;
      const value = Number(el.dataset.value || 0);
      try {
        await postJson("/api/post/" + id + "/rating", { value });
        el.closest(".stars").querySelectorAll(".star").forEach((star, index) => {
          const n = index + 1;
          star.classList.toggle("on", n <= value);
          star.dataset.value = String(n === value ? 0 : n);
        });
        say(el, value ? "Оценка: " + value : "Оценка снята");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async favorite(el) {
      const value = Number(el.dataset.value || 0);
      try {
        await postJson("/api/post/" + el.dataset.id + "/favorite", { value });
        el.dataset.value = value ? "0" : "1";
        el.textContent = value ? "Убрать из избранного" : "В избранное";
        say(el, value ? "Добавлено в избранное" : "Убрано из избранного");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async "open-external"(el) {
      try {
        await postJson("/api/post/" + el.dataset.id + "/open");
        say(el, "Открыто в программе Windows");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async reveal(el) {
      try {
        await postJson("/api/post/" + el.dataset.id + "/reveal");
        say(el, "Папка открыта");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async copy(el) {
      if (await copyText(el.dataset.copy || "")) say(el, "Скопировано: " + (el.dataset.what || "текст"));
      else say(el, "Не получилось скопировать — выделите текст и нажмите Ctrl+C", true);
    },

    async "reveal-manga"(el) {
      try {
        await postJson("/api/manga/" + el.dataset.id + "/reveal");
        say(el, "Папка открыта");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async "choose-manga-folder"(el) {
      try {
        await postJson("/api/app/choose-manga-folder");
        say(el, "Выберите папку в открывшемся окне");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async "play-native"(el) {
      try {
        await appRequest("play-video", { id: Number(el.dataset.id) });
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async "copy-file"(el) {
      try {
        await appRequest("copy-file", { id: Number(el.dataset.id) });
        say(el, "Файл скопирован — его можно вставить в папку или в чат");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    async "export-results"(el) {
      try {
        await appRequest("export-results", {
          tags: el.dataset.tags || "", section: el.dataset.section || "all", source: el.dataset.source || "all",
        });
        say(el, "Выберите, куда сохранить файл");
      } catch (err) {
        say(el, err.message, true);
      }
    },

    notes(el) {
      const layer = document.querySelector(".notes");
      if (!layer) return;
      layer.hidden = !layer.hidden;
      el.setAttribute("aria-pressed", layer.hidden ? "false" : "true");
    },

    async trash(el) {
      // The old gallery asked before deleting: here the button asks — a second press within 4 s.
      if (!el.classList.contains("confirming")) {
        el.classList.add("confirming");
        el.dataset.label = el.textContent;
        el.textContent = "Точно в корзину? Нажмите ещё раз";
        clearTimeout(el.confirmTimer);
        el.confirmTimer = setTimeout(() => {
          el.classList.remove("confirming");
          el.textContent = el.dataset.label;
        }, 4000);
        return;
      }
      clearTimeout(el.confirmTimer);
      el.classList.remove("confirming");
      el.textContent = el.dataset.label;
      el.disabled = true;
      if (nativeVideo) nativeVideo.stop();       // the program's player lets go of the file first
      // A playing <video> keeps its file open, and Windows cannot move an open file.
      const videos = Array.from(document.querySelectorAll("video.post-media[src]"));
      videos.forEach((video) => {
        video.dataset.src = video.getAttribute("src");
        video.pause();
        video.removeAttribute("src");
        video.load();
      });
      try {
        await postJson("/api/post/" + el.dataset.id + "/trash");
        el.dataset.action = "restore";
        el.classList.remove("danger");
        el.textContent = "Вернуть из корзины";
        say(el, "Перемещено в корзину");
      } catch (err) {
        videos.forEach((video) => { video.setAttribute("src", video.dataset.src); });
        say(el, err.message, true);
      } finally {
        el.disabled = false;
      }
    },

    async restore(el) {
      el.disabled = true;
      try {
        await postJson("/api/post/" + el.dataset.id + "/restore");
        el.dataset.action = "trash";
        el.classList.add("danger");
        el.textContent = "Удалить в корзину";
        say(el, "Возвращено из корзины");
      } catch (err) {
        say(el, err.message, true);
      } finally {
        el.disabled = false;
      }
    },

    // (v5.44.53) «SFW / Всё / NSFW» in the header (webui/content_mode.py): the page is shown again in the new mode,
    // or — when it is hidden there — the list it belongs to (the program's first page)
    async "content-mode"(el) {
      const mode = el.dataset.mode;
      if (!mode || root.dataset.contentMode === mode) return;
      document.querySelectorAll(".mode-switch [data-mode]").forEach((b) => {
        const on = b.dataset.mode === mode;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      root.dataset.contentMode = mode;
      try {
        const answer = await postJson("/api/content-mode", { mode, path: location.pathname + location.search });
        if (answer.go) location.assign(answer.go);
        else showAgain();
      } catch (err) {
        toast("Режим не переключился: " + err.message, true);
      }
    },

    // «Это хентай» / «Это не хентай» on a title's page
    async "content-mark"(el) {
      el.disabled = true;
      try {
        const answer = await postJson("/api/content-mark", {
          kind: el.dataset.kind, id: el.dataset.id, hentai: el.dataset.value === "hentai" });
        if (answer.go) location.assign(answer.go);
        else showAgain();
      } catch (err) {
        say(el, err.message, true);
        el.disabled = false;
      }
    },
  };

  document.addEventListener("click", (event) => {
    let el = event.target.closest("[data-action]");
    // (v5.44.237) on the whole screen drawn by the window (``nv-under``) the player's own picture is hidden
    // (booru.css), and a hidden element takes no click: the click lands on its screen — it is a click on the picture
    // all the same, pause / play (the owner: «на полном экране нельзя поставить на паузу кликнув на само видео»)
    if (!el && event.target.matches && event.target.matches(".native-video.nv-under .nv-screen")) {
      el = event.target.querySelector(".nv-frame");
    }
    const menu = skinMenu();
    if (menu && !menu.contains(event.target)) openSkinMenu(false);
    if (!el || !actions[el.dataset.action]) return;
    event.preventDefault();
    actions[el.dataset.action](el, event);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const menu = skinMenu();
    if (menu && !menu.querySelector(".skin-list").hidden) {
      openSkinMenu(false);
      menu.querySelector(".skin-button").focus();
    } else if (root.classList.contains("drawer-open")) {
      setDrawer(false);
    }
  });

  // Up/down arrows move through the look menu.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const item = event.target.closest && event.target.closest(".skin-item");
    if (!item) return;
    event.preventDefault();
    const items = Array.from(document.querySelectorAll(".skin-item"));
    const next = items[(items.indexOf(item) + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
    next.focus();
  });

  // ── arrow keys: previous / next post or page ─────────────────────────────
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (typing(event.target)) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if (root.classList.contains("drawer-open") || (event.target.closest && event.target.closest(".skin-menu"))) return;
    const link = document.querySelector('a[data-key="' + event.key + '"]');
    if (link) {
      event.preventDefault();
      window.location.href = link.href;
    }
  });

  // ── a card's picture fitted to the window (all of it seen without scrolling) ──
  // The picture takes the column's width and the window's height below its top; a long strip (much taller than
  // wide) only the width — it is read by scrolling.  The «r34» look says so in a box above it, as rule34 does
  // («Картинка уменьшена под окно»), with the way to the full size and to keep it so.
  function postPicture() {
    return document.querySelector(".post-stage img.post-media");
  }

  function fitPicture() {
    const img = postPicture();
    if (!img) return;
    const stage = img.closest(".post-stage");
    const column = img.closest(".post-view") || stage.parentElement;
    // a video's frames come at the size they are shown at: its own proportions are the card's (or the poster's)
    const video = img.classList.contains("nv-frame");
    const w = (video ? Number(img.getAttribute("width")) || Number(img.dataset.w) : 0) || img.naturalWidth ||
      Number(img.getAttribute("width")) || 0;
    const h = (video ? Number(img.getAttribute("height")) || Number(img.dataset.h) : 0) || img.naturalHeight ||
      Number(img.getAttribute("height")) || 0;
    const tall = w > 0 && h / w > 2.2;
    const box = getComputedStyle(stage);
    const px = (v) => parseFloat(v) || 0;
    const across = px(box.paddingLeft) + px(box.paddingRight) + px(box.borderLeftWidth) + px(box.borderRightWidth);
    const bar = video ? img.closest(".native-video").querySelector(".nv-bar") : null;
    // (v5.44.214) the bar over the picture (as Kodik's) takes no room under it; a failed player's bar — under it
    const barUnder = bar && getComputedStyle(bar).position !== "absolute" ? bar.offsetHeight : 0;
    const under = px(box.paddingBottom) + px(box.borderBottomWidth) + barUnder;
    let width = 0;
    const place = () => {
      // from the top of the stage's inside: a look that centres the picture in a tall stage gives it all of that
      const inside = stage.getBoundingClientRect().top + px(box.paddingTop) + px(box.borderTopWidth);
      const top = Math.min(img.getBoundingClientRect().top, inside) - comingOff()[1] + window.scrollY;
      const room = Math.max(160, Math.floor(window.innerHeight - top - under - 14));
      width = Math.max(1, Math.floor(column.clientWidth - across));
      if (w > 0 && h > 0) {
        width = Math.min(width, w);
        if (!tall) width = Math.min(width, Math.floor(room * w / h));
        stage.style.setProperty("--fit-w", Math.max(40, width) + "px");
      }
      stage.style.setProperty("--fit-h", tall ? "none" : room + "px");
    };
    const note = document.querySelector(".resize-note");
    if (note) note.hidden = true;
    place();
    // decided from the card's size before the picture arrives: its place does not change when it comes
    if (!note || !w || !h) return;
    const fitted = img.classList.contains("fit");
    const scaled = fitted && w > width + 1;
    const big = !fitted && document.body.dataset.postFit === "original" &&
      (w > column.clientWidth - across + 1 || h > window.innerHeight);
    if (document.body.dataset.fitNote === "off" || !(scaled || big)) return;
    note.dataset.mode = scaled ? "scaled" : "full";
    note.hidden = false;
    place();
  }

  function pictureShown(img) {
    // the first look at a decoded picture: in its own size when chosen so, else fitted
    if (img !== postPicture()) return;
    if (document.body.dataset.postFit === "original" && !pictureShown.done) {
      pictureShown.done = true;
      setZoom(1);
      return;
    }
    fitPicture();
  }

  if (postPicture()) {
    fitPicture();                                     // before it arrives: its place (width and height of the card)
    let resizing = 0;
    window.addEventListener("resize", () => {
      clearTimeout(resizing);
      resizing = setTimeout(fitPicture, 120);
    });
  }

  // ── page numbers: a field for a page ──
  function jumpToPage(box) {
    const input = box && box.querySelector("input");
    if (!input) return;
    const pages = Number(input.max) || 1;
    let n = Math.round(Number(input.value));
    if (!n) return;
    n = Math.max(1, Math.min(pages, n));
    const first = new URL(input.dataset.first, location.href);
    const last = new URL(input.dataset.last, location.href);
    let key = "page";                          // the parameter that numbers the pages of this list
    for (const [k, v] of last.searchParams) {
      if (v === String(pages) && first.searchParams.get(k) !== v) { key = k; break; }
    }
    if (n === 1) first.searchParams.delete(key); else first.searchParams.set(key, String(n));
    location.href = first.toString();
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.closest && event.target.closest(".page-jump")) {
      event.preventDefault();
      jumpToPage(event.target.closest(".page-jump"));
    }
  });

  // ── as many pictures on a page as fit the window ──
  // Columns × rows of the look and the thumbnail size, from the top of the pictures to the page numbers at the
  // bottom of the window.  The number goes into a cookie of this browser (the server reads it, webui/pages/
  // gallery.py ``_per_page``); when it differs from the page's, the page is asked again with the same first
  // picture.  A count that keeps changing right after such a reload is left alone (no endless reloads).
  const FIT_COOKIE = "lb_fit_pp";

  function countFitting() {
    const grid = document.querySelector(".thumbs");
    if (!grid || !grid.children.length) return 0;
    const cs = getComputedStyle(grid);
    const cells = Array.from(grid.children);
    let cols = 0;
    if (cs.display.includes("grid") && cs.gridTemplateColumns && cs.gridTemplateColumns !== "none") {
      cols = cs.gridTemplateColumns.split(" ").filter(Boolean).length;
    }
    if (!cols) {
      const top0 = cells[0].offsetTop;
      cols = cells.filter((c) => Math.abs(c.offsetTop - top0) < 2).length;
    }
    const gap = parseFloat(cs.rowGap) || 0;
    let pitch = 0;
    const row = parseFloat(cs.getPropertyValue("--row")) || 0;
    if (cs.display.includes("flex") && row > 0) {
      // rows that take their width from the pictures («Лента»): how many go in a row depends on the pictures, so
      // the count is the same estimate on every page (pictures a third wider than tall, rows a little stretched)
      const across = parseFloat(cs.columnGap) || 0;
      cols = Math.max(1, Math.floor((grid.clientWidth + across) / (row * 4 / 3 + across)));
      pitch = row * 1.1 + gap;
    } else {
      if (cells.length > cols && cells[cols]) pitch = cells[cols].offsetTop - cells[0].offsetTop;
      if (!(pitch > 0)) pitch = cells[0].offsetHeight + gap;      // as it stands: not as drawn under the pointer
    }
    if (!(pitch > 0) || !cols) return 0;
    const top = grid.getBoundingClientRect().top - comingOff()[1] + window.scrollY;
    // the page numbers' line, the same on every page (a page whose numbers wrap scrolls a little rather than
    // making the count differ from page to page — and the pages ask each other again and again)
    const pager = document.querySelector(".paginator");
    const link = pager && pager.querySelector("a, b");
    const below = link ? link.getBoundingClientRect().height + (parseFloat(getComputedStyle(pager).marginTop) || 0) + 8 : 46;
    const room = window.innerHeight - top - below - 10;
    const rows = Math.max(1, Math.floor((room + gap) / pitch));
    return Math.max(2, Math.min(400, cols * rows));
  }

  function fitPageCount(asked) {
    const body = document.body;
    if (body.dataset.fitPage !== "1") return;
    const fit = countFitting();
    const per = Number(body.dataset.perPage) || 0;
    if (!fit || !per || fit === per) return;
    document.cookie = FIT_COOKIE + "=" + fit + "; path=/; max-age=31536000; SameSite=Strict";
    const total = Number(body.dataset.total) || 0;
    if (total <= Math.min(fit, per)) return;          // all of them are on this page either way
    // A count that goes back and forth right after a reload (the same look, size, window and search) is left as it
    // is: the page asked once is enough.
    const here = new URL(location.href);
    here.searchParams.delete("page");
    const key = [root.dataset.skin, root.dataset.thumb, window.innerWidth, window.innerHeight, here.search].join("|");
    let last = null;
    try { last = JSON.parse(sessionStorage.getItem("lb-fit-last") || "null"); } catch (_) { last = null; }
    if (!asked && last && last.key === key && Date.now() - last.t < 4000 && last.to === per && last.from === fit) return;
    try {
      sessionStorage.setItem("lb-fit-last", JSON.stringify({ key, from: per, to: fit, t: Date.now() }));
    } catch (_) { /* fine */ }
    const page = Number(body.dataset.page) || 1;
    const target = new URL(location.href);
    const next = Math.floor(((page - 1) * per) / fit) + 1;       // the page with the same first picture
    if (next > 1) target.searchParams.set("page", String(next)); else target.searchParams.delete("page");
    location.replace(target.toString());
  }

  // Rows that take their width from the pictures (the look «Лента»): a last row about as long as the others is
  // stretched to the edge like them; a short one (the end of the results) is left as it is.
  function stretchLastRow() {
    const grid = document.querySelector(".thumbs");
    if (!grid || !getComputedStyle(grid).display.includes("flex")) return;
    const cells = Array.from(grid.children);
    if (cells.length < 2) return;
    grid.classList.remove("full-last");
    const top0 = cells[0].offsetTop;
    const first = cells.filter((c) => Math.abs(c.offsetTop - top0) < 2).length;
    const lastTop = cells[cells.length - 1].offsetTop;
    const last = cells.filter((c) => Math.abs(c.offsetTop - lastTop) < 2).length;
    if (lastTop > top0 && last >= Math.ceil(first * 0.6)) grid.classList.add("full-last");
  }
  stretchLastRow();
  window.addEventListener("resize", () => requestAnimationFrame(stretchLastRow));

  if (document.body.dataset.fitPage === "1") {
    fitPageCount(false);
    let resizing = 0;
    window.addEventListener("resize", () => {
      clearTimeout(resizing);
      resizing = setTimeout(() => fitPageCount(false), 450);
    });
  }

  // ── (v5.44.227) the gallery shows what came by itself ──
  // The owner: «обновление не в реальном времени» — what the parser found and what was downloaded appeared only
  // after the page was opened again.  A page of the gallery carries the word of what it shows (data-live:
  // webui/data.py ``page_mark`` — its tiles in their order and how many the search has) and of the base it was read
  // from (data-live-base); every LIVE_EVERY it asks «the same?» (``/api/posts/live`` — the same base is answered
  // without a question to it).  Another word — the page is read anew and its pictures, the count, the page numbers
  // and the tags take the place of the old ones where they stand: no reload, the scroll stays.  Not while something
  // is being chosen or typed, not under a pointer that moves over the pictures (a tile must not leave from under a
  // click) and not on a page nobody sees — then as soon as it may.
  const LIVE_EVERY = 8000;
  const LIVE_CALM = 1500;             // the pointer rested this long over the pictures: they may change
  const LIVE_PARTS = [".thumbs", ".result-count", ".paginator", ".tag-chips", ".tags-box", ".filter-line"];

  // A tile that stays keeps its element and its loaded picture (a picture put in anew is hidden until it has come
  // and fades in — every tile of the page would blink at every card that came); only what the page says of it is
  // taken over: the address with the card's new place in the search, the badges, the line under it.  A tile is built
  // by webui/pages/gallery.py ``_thumb`` — a part added to it there is added here.
  function patchTile(el, now) {
    for (const name of ["untagged", "is-video", "is-set"]) el.classList.toggle(name, now.classList.contains(name));
    el.style.setProperty("--ar", now.style.getPropertyValue("--ar"));
    for (const name of ["data-set", "data-files"]) {
      const value = now.getAttribute(name);
      if (value === null) el.removeAttribute(name);
      else if (el.getAttribute(name) !== value) el.setAttribute(name, value);
    }
    const link = el.querySelector(".thumb-link");
    const link2 = now.querySelector(".thumb-link");
    if (!link || !link2) { el.innerHTML = now.innerHTML; return; }
    for (const name of ["href", "title"]) {
      if (link.getAttribute(name) !== link2.getAttribute(name)) link.setAttribute(name, link2.getAttribute(name) || "");
    }
    const img = link.querySelector("img");
    const img2 = link2.querySelector("img");
    if (img && img2 && img.getAttribute("src") !== img2.getAttribute("src")) {
      img.classList.remove("lb-in", "lb-now");                 // another file: shown when it has come
      img.setAttribute("src", img2.getAttribute("src"));
    }
    for (const part of [".thumb-caption", ".badges"]) {
      const a = link.querySelector(part);
      const b = link2.querySelector(part);
      if (a && b && a.innerHTML !== b.innerHTML) a.innerHTML = b.innerHTML;
    }
    const info = el.querySelector(".thumb-info");
    const info2 = now.querySelector(".thumb-info");
    if (info && info2 && info.innerHTML !== info2.innerHTML) info.innerHTML = info2.innerHTML;
  }

  // The tiles of the page as ``fresh`` has them: the ones that stay — where they stand now, the ones that came put
  // in, the ones that left taken out.
  function mergeTiles(grid, fresh) {
    const have = new Map();
    for (const el of Array.from(grid.children)) {
      const id = el.dataset ? el.dataset.id : "";
      if (id && !have.has(id)) have.set(id, el); else el.remove();
    }
    let cursor = grid.firstElementChild;            // the tile standing where the next one goes
    for (const now of Array.from(fresh.children)) {
      const id = now.dataset ? now.dataset.id : "";
      let el = id ? have.get(id) : null;
      if (el) {
        have.delete(id);
        patchTile(el, now);
      } else {
        el = document.importNode(now, true);
      }
      if (el === cursor) cursor = cursor.nextElementSibling;
      else grid.insertBefore(el, cursor);
    }
    for (const el of have.values()) el.remove();
  }

  function liveGallery() {
    const body = document.body;
    if (body.dataset.live === undefined || !document.querySelector(".result-bar, .thumbs, .empty")) return;
    if (new URLSearchParams(location.search).has("add_to")) return;   // cards being chosen for a сборка: as it is
    let timer = 0;
    let asking = false;
    let stale = false;                // the page shows what the base no longer says
    let movedAt = 0;                  // the pointer moved over the pictures
    document.addEventListener("pointermove", (event) => {
      if (event.target.closest && event.target.closest(".thumbs")) movedAt = Date.now();
    }, { passive: true });

    // a task of the page going («В корзину…», «Вернуть всё»: their «Остановить» is shown): it shows the page anew itself
    const BUSY = '[data-action="trash-move-stop"]:not([hidden]), [data-action="trash-restore-stop"]:not([hidden])';
    const calm = () => !document.hidden && !root.classList.contains("selecting") && !typing(document.activeElement)
      && Date.now() - movedAt >= LIVE_CALM && !document.querySelector(BUSY);

    const later = (ms) => { clearTimeout(timer); timer = setTimeout(tick, ms); };

    function put(fresh) {
      const mine = (selector) => document.querySelector("main " + selector) || document.querySelector(selector);
      const theirs = (selector) => fresh.querySelector("main " + selector) || fresh.querySelector(selector);
      // a part that is there on one side only (the first pictures of an empty search, a second page of numbers):
      // the whole page anew
      if (LIVE_PARTS.some((selector) => !!mine(selector) !== !!theirs(selector))) return false;
      for (const selector of LIVE_PARTS) {
        const old = mine(selector);
        const now = theirs(selector);
        if (!old || !now) continue;
        if (selector === ".thumbs") mergeTiles(old, now);
        else if (old.innerHTML !== now.innerHTML) old.innerHTML = now.innerHTML;
      }
      for (const key of ["live", "liveBase", "total", "page", "perPage"]) {
        if (fresh.body.dataset[key] !== undefined) body.dataset[key] = fresh.body.dataset[key];
      }
      stretchLastRow();
      document.dispatchEvent(new CustomEvent("lb-gallery-live"));
      return true;
    }

    async function refresh() {
      const reply = await fetch(location.href, { credentials: "same-origin", cache: "no-store" });
      if (!reply.ok || reply.redirected) { showAgain(); return; }       // another page now (the last one went away)
      const fresh = new DOMParser().parseFromString(await reply.text(), "text/html");
      if (!calm()) return;                                              // chosen or typed meanwhile: the next time
      if (fresh.body.dataset.live === undefined || !put(fresh)) { showAgain(); return; }
      stale = false;
    }

    async function tick() {
      clearTimeout(timer);
      if (document.hidden || asking) return;
      asking = true;
      try {
        if (!stale) {
          const query = new URLSearchParams(location.search);
          query.set("base", body.dataset.liveBase || "");
          const reply = await fetch("/api/posts/live?" + query.toString(),
                                    { credentials: "same-origin", cache: "no-store" });
          const said = reply.ok ? await reply.json() : null;
          if (said && said.ok && !said.same) {
            if (said.mark && said.mark !== body.dataset.live) stale = true;
            else if (said.base) body.dataset.liveBase = said.base;
          }
        }
        if (stale && calm()) await refresh();
      } catch (_) {
        /* the program is busy or closing: the next time */
      } finally {
        asking = false;
        later(stale ? 700 : LIVE_EVERY);      // waiting for a calm moment — looked at often, asked of nobody
      }
    }

    document.addEventListener("visibilitychange", () => { if (!document.hidden) later(300); });
    later(LIVE_EVERY);
  }
  liveGallery();

  // ── lists of covers paged by whole rows (manga, the series and long videos of «Видео») ──
  // About the list's usual number on a page (data-rows: 25 as on nhentai), as many whole rows of the columns this
  // window has as come nearest to it — 25 covers in six columns left one alone in the last row.  The number goes
  // into the list's cookie (data-rows-cookie: the server pages by it, webui/html.py ``rows_per_page``), and a page
  // made for another number is asked again with the same first item (data-page; a shelf without pages — the same
  // address).  Numbers that go back right after such a reload are left as they are (no endless reloads).
  function rowColumns(grid) {
    const cs = getComputedStyle(grid);
    if (cs.display.includes("grid") && cs.gridTemplateColumns && cs.gridTemplateColumns !== "none") {
      const tracks = cs.gridTemplateColumns.split(" ").filter(Boolean).length;      // auto-fill keeps empty tracks
      if (tracks) return tracks;
    }
    if (cs.display.includes("flex") && (parseFloat(cs.getPropertyValue("--row")) || 0) > 0) return 0;  // «Лента»
    const cells = Array.from(grid.children);
    if (cells.length < 2) return 0;
    const top0 = cells[0].offsetTop;
    const first = cells.filter((c) => Math.abs(c.offsetTop - top0) < 2).length;
    return first < cells.length ? first : 0;           // one row of all of them: how many more would fit is unknown
  }

  function fitRows() {
    const changes = [];
    let page = 0;
    for (const grid of document.querySelectorAll("[data-rows]")) {
      const usual = Number(grid.dataset.rows) || 0;
      const cookie = grid.dataset.rowsCookie || "";
      const cols = usual && /^[a-z_]+$/.test(cookie) ? rowColumns(grid) : 0;
      if (!cols) continue;
      const want = Math.max(4, Math.min(240, cols * Math.max(1, Math.round(usual / cols))));
      document.cookie = cookie + "=" + want + "; path=/; max-age=31536000; SameSite=Strict";
      const per = Number(grid.dataset.perPage) || 0;
      const total = Number(grid.dataset.total) || 0;
      if (!per || want === per || total <= Math.min(want, per)) continue;
      changes.push(cookie + ":" + per + ">" + want);
      if (grid.dataset.page) page = Math.floor(((Number(grid.dataset.page) || 1) - 1) * per / want) + 1;
    }
    if (!changes.length) return;
    const here = new URL(location.href);
    here.searchParams.delete("page");
    const key = [root.dataset.skin, window.innerWidth, here.pathname, here.search].join("|");
    let last = null;
    try { last = JSON.parse(sessionStorage.getItem("lb-rows-last") || "null"); } catch (_) { last = null; }
    const back = changes.map((c) => c.replace(/:(\d+)>(\d+)$/, ":$2>$1")).join(",");
    if (last && last.key === key && Date.now() - last.t < 4000 && last.back === changes.join(",")) return;
    try {
      sessionStorage.setItem("lb-rows-last", JSON.stringify({ key, back, t: Date.now() }));
    } catch (_) { /* fine */ }
    const target = new URL(location.href);
    if (page > 1) target.searchParams.set("page", String(page));
    else if (page === 1) target.searchParams.delete("page");
    location.replace(target.toString());
  }

  if (document.querySelector("[data-rows]")) {
    fitRows();
    let rowsResizing = 0;
    window.addEventListener("resize", () => {
      clearTimeout(rowsResizing);
      rowsResizing = setTimeout(fitRows, 450);
    });
  }

  // ── the picture of the post page: shown when it is all there (the reader's pages — reader.js, the same way) ──
  // A big picture drawn while it still arrives goes in stripes (a progressive JPEG comes as blocks first), and on
  // some graphics drivers such a half-drawn frame — even with a strip of the previous page in it — stayed on the
  // screen.  So the picture stays hidden (its thumbnail stands in) until it has come whole and is decoded; then it
  // is drawn once more a moment later.  An answer that came short, a picture that does not open, or one unlike its
  // own thumbnail in some rows (bytes of another file in it) is asked for again — twice at most, then the page
  // says so and offers to try again.
  const TROUBLE_SAY = {
    short: "Картинка пришла не целиком — загружаю заново",
    error: "Картинка не открылась — загружаю заново",
    splice: "Картинка пришла испорченной — загружаю заново",
  };

  function drawAgainSoon(img) {
    // a fresh frame of the picture after the one that showed it (a stale frame does not stay on the screen)
    [150, 700].forEach((ms) => setTimeout(() => {
      img.style.opacity = "0.999";
      requestAnimationFrame(() => requestAnimationFrame(() => { img.style.opacity = ""; }));
    }, ms));
  }

  function bodySize(img) {
    // how many bytes of the picture came (-1: the browser does not say — kept in its memory, say — or the server
    // answered with an error page, which is not the picture at all)
    try {
      const list = performance.getEntriesByName(img.currentSrc || img.src);
      const entry = list[list.length - 1];
      if (!entry || (entry.responseStatus && entry.responseStatus >= 400)) return -1;
      return entry.encodedBodySize > 0 ? entry.encodedBodySize : -1;
    } catch (_) {
      return -1;
    }
  }

  function rowsUnlike(img, thumb) {
    // how far each row of the picture is from the same row of its thumbnail (0..255), both drawn small;
    // null when they cannot be compared (no thumbnail, other proportions — turned by EXIF, say)
    if (!thumb || !thumb.complete || !thumb.naturalWidth || !img.naturalWidth) return null;
    const ratio = img.naturalWidth / img.naturalHeight;
    if (Math.abs(ratio - thumb.naturalWidth / thumb.naturalHeight) > 0.04 * ratio) return null;
    const w = 16;
    const h = Math.max(8, Math.min(40, Math.round(w / ratio)));
    const grab = (source) => {
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const g = canvas.getContext("2d", { willReadFrequently: true });
      g.imageSmoothingQuality = "medium";       // an average of the rows, not a few pixels picked out of them
      g.drawImage(source, 0, 0, w, h);
      return g.getImageData(0, 0, w, h).data;
    };
    let a, b;
    try {
      a = grab(img);
      b = grab(thumb);
    } catch (_) {
      return null;
    }
    const rows = [];
    for (let y = 0; y < h; y++) {
      let sum = 0, n = 0;
      for (let x = 0; x < w; x++) {
        const k = (y * w + x) * 4;
        if (a[k + 3] < 250) continue;          // see-through: the thumbnail has some background there
        sum += Math.abs(a[k] - b[k]) + Math.abs(a[k + 1] - b[k + 1]) + Math.abs(a[k + 2] - b[k + 2]);
        n += 3;
      }
      rows.push(n ? sum / n : 0);
    }
    return rows;
  }

  function looksSpliced(rows) {
    // a band of rows far from the thumbnail while much of the picture matches it; a picture unlike its thumbnail
    // everywhere (other colours, a CMYK JPEG) is not a broken transfer
    if (!rows || !rows.length) return false;
    const bad = rows.filter((v) => v > 48).length;
    const good = rows.filter((v) => v < 18).length;
    return bad >= 2 && good >= rows.length / 4;
  }

  function setupPicture(img, holder, problem, id) {
    const base = img.getAttribute("src");
    const bytes = Number(img.dataset.bytes || 0);
    const thumb = holder.querySelector(".post-ph");
    const fresh = () => base + (base.includes("?") ? "&" : "?") + "r=" + Date.now();
    let tries = 0;            // times the picture was asked for again
    let looked = false;       // the file was looked at once by itself (does it come whole? does it open?)
    let ticket = 0;
    let failed = false;

    function report(kind, detail) {
      if (!id) return;
      postJson("/api/post/" + id + "/picture-trouble", Object.assign({ kind, tries }, detail || {})).catch(() => {});
    }
    function giveUp(kind) {
      holder.classList.remove("loading");
      img.hidden = true;
      if (thumb) thumb.hidden = true;
      if (problem) {
        const line = problem.querySelector("p");
        line.textContent = kind === "format"
          ? "Файл пришёл целиком, но встроенный просмотр его не показывает (формат не поддерживается или файл повреждён)."
          : "Картинка не загрузилась.";
        problem.hidden = false;
        if (kind !== "format" && holder.dataset.why) {
          // a picture from a site (a part of a сборка the library has not): what the site answered
          fetch(base, { cache: "no-store", credentials: "same-origin" })
            .then((response) => (response.ok ? null : response.json()))
            .then((answer) => { if (answer && answer.error) line.textContent = "Картинка не загрузилась: " + answer.error + "."; })
            .catch(() => {});
        }
      }
      report(kind === "format" ? "format" : "gave_up");
    }
    function load(src) {
      holder.classList.add("loading");          // the thumbnail stands in again meanwhile
      img.src = src;
      wait();
    }
    function again(kind) {
      if (tries >= 2) {
        giveUp(kind);
        return;
      }
      tries += 1;
      toast(TROUBLE_SAY[kind] || TROUBLE_SAY.error);
      load(fresh());
    }
    async function lookAtFile(mine) {
      // The picture did not open: the transfer, or the file itself?  One look at the file tells.  It comes whole and
      // opens — shown from what came; it comes whole and does not open — the built-in view cannot show it (asking
      // again would not help); it does not come whole — asked for again.
      looked = true;
      let blob = null;
      try {
        const response = await fetch(fresh(), { cache: "no-store", credentials: "same-origin" });
        if (response.ok) blob = await response.blob();
      } catch (_) {
        blob = null;
      }
      if (mine !== ticket) return;
      if (blob && (!bytes || blob.size === bytes)) {
        let opens = true;
        try {
          (await createImageBitmap(blob)).close();
        } catch (_) {
          opens = false;
        }
        if (mine !== ticket) return;
        if (!opens) {
          giveUp("format");
          return;
        }
        report("error", { got: blob.size, bytes });
        tries += 1;
        toast(TROUBLE_SAY.error);
        load(URL.createObjectURL(blob));
        return;
      }
      report(blob ? "short" : "error", { got: blob ? blob.size : -1, bytes });
      again(blob ? "short" : "error");
    }
    function show() {
      holder.classList.remove("loading");
      pictureShown(img);
      drawAgainSoon(img);
      if (thumb && tries < 2) {
        setTimeout(() => {
          const rows = rowsUnlike(img, thumb);
          if (!looksSpliced(rows)) return;
          report("splice", { rows: rows.map(Math.round) });
          again("splice");
        }, 250);
      }
    }
    function short() {
      const got = bodySize(img);
      return bytes > 0 && got > 0 && got < bytes ? got : 0;
    }
    function wait() {
      const mine = ++ticket;
      failed = false;
      img.decode().then(() => {
        if (mine !== ticket) return;
        const got = short();
        if (got) {
          report("short", { got, bytes });
          again("short");
          return;
        }
        show();
      }, () => {
        // The «error» event, if any, comes around the same moment: decide a moment later.  How much came says
        // nothing here — the browser stops taking a file it cannot decode — so the file is looked at by itself.
        setTimeout(() => {
          if (mine !== ticket) return;
          if (!failed && img.complete && img.naturalWidth) {
            show();                              // too big to decode ahead: it is drawn the usual way
          } else if (!looked) {
            lookAtFile(mine);
          } else {
            report("error", { got: bodySize(img), bytes });
            again("error");
          }
        }, 0);
      });
    }
    img.addEventListener("error", () => { failed = true; });
    if (problem) {
      problem.addEventListener("click", (event) => {
        if (!event.target.closest('[data-action="picture-retry"]')) return;
        problem.hidden = true;
        img.hidden = false;
        if (thumb) thumb.hidden = false;
        tries = 0;
        looked = false;
        load(fresh());
      });
    }
    wait();
  }

  document.querySelectorAll(".media-wrap.loading img.post-media").forEach((img) => {
    const holder = img.closest(".media-wrap");
    const problem = holder.nextElementSibling && holder.nextElementSibling.matches(".picture-problem")
      ? holder.nextElementSibling : null;
    setupPicture(img, holder, problem, holder.dataset.id || "");
  });

  // ── tag hints in the search box ─────────────────────────────────────────
  function currentWord(input) {
    const caret = input.selectionStart == null ? input.value.length : input.selectionStart;
    const before = input.value.slice(0, caret);
    const start = Math.max(before.lastIndexOf(" "), before.lastIndexOf("/")) + 1;
    let end = input.value.slice(caret).search(/[\s/]/);
    end = end < 0 ? input.value.length : caret + end;
    let word = input.value.slice(start, end);
    let from = start;
    if (word.startsWith("-") && input.value[start - 1] !== "/") {
      word = word.slice(1);
      from += 1;
    }
    return { word, from, to: end };
  }

  function setupAutocomplete(input) {
    const row = input.parentElement;
    const list = document.createElement("ul");
    list.className = "ac-list";
    list.hidden = true;
    list.setAttribute("role", "listbox");
    list.id = "ac-" + Math.random().toString(36).slice(2);
    row.appendChild(list);
    input.setAttribute("aria-controls", list.id);
    input.setAttribute("aria-autocomplete", "list");

    let items = [];
    let active = -1;
    let timer = 0;
    let lastAsked = "";
    let controller = null;

    function close() {
      list.hidden = true;
      items = [];
      active = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function highlight(index) {
      active = index;
      list.querySelectorAll("li").forEach((li, n) => {
        li.classList.toggle("active", n === index);
        li.setAttribute("aria-selected", n === index ? "true" : "false");
      });
      if (index >= 0) {
        const li = list.children[index];
        input.setAttribute("aria-activedescendant", li.id);
        li.scrollIntoView({ block: "nearest" });
      }
    }

    function accept(index) {
      const item = items[index];
      if (!item) return;
      const { from, to } = currentWord(input);
      const value = input.value;
      const tail = value.slice(to).replace(/^\s+/, "");
      const head = value.slice(0, from) + item.tag + " ";
      input.value = head + tail;
      input.setSelectionRange(head.length, head.length);
      close();
      input.focus();
    }

    function render(found) {
      items = found;
      list.textContent = "";
      found.forEach((item, n) => {
        const li = document.createElement("li");
        li.id = list.id + "-" + n;
        li.setAttribute("role", "option");
        li.className = "tag-" + (item.category || "general");
        const name = document.createElement("span");
        name.className = "tag-name";
        name.textContent = item.name.replace(/_/g, " ");
        const count = document.createElement("span");
        count.className = "tag-count";
        count.textContent = item.count;
        li.append(name, count);
        li.addEventListener("mousedown", (event) => {
          event.preventDefault();
          accept(n);
        });
        list.appendChild(li);
      });
      list.hidden = found.length === 0;
      highlight(-1);
    }

    async function ask() {
      const { word } = currentWord(input);
      if (word.length < 1) {
        close();
        return;
      }
      if (word === lastAsked && !list.hidden) return;
      lastAsked = word;
      if (controller) controller.abort();
      controller = new AbortController();
      try {
        const response = await fetch("/api/autocomplete?q=" + encodeURIComponent(word), {
          credentials: "same-origin",
          signal: controller.signal,
        });
        const data = await response.json();
        // an answer that comes after the field was left (a button pressed meanwhile) opens no list
        if (currentWord(input).word === word && document.activeElement === input) render(data.items || []);
      } catch (err) {
        if (err.name !== "AbortError") close();
      }
    }

    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(ask, 110);
    });

    input.addEventListener("keydown", (event) => {
      if (list.hidden) return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        highlight(Math.min(items.length - 1, active + 1));
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        highlight(Math.max(-1, active - 1));
      } else if ((event.key === "Enter" || event.key === "Tab") && active >= 0) {
        event.preventDefault();
        accept(active);
      } else if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });

    input.addEventListener("blur", () => setTimeout(close, 120));
  }

  document.querySelectorAll("input[data-autocomplete]").forEach(setupAutocomplete);

  // (v5.44.117) the manga reader's clicks, its strip of pages and its list of pages — static/reader.js (one reader)

  // ── a video played by the program inside the page ──
  // The window's browser cannot decode H.264: the program plays the video and its frames come as pictures in the
  // poster's place (webui/video_relay.py) — the video stays where the page shows it, scrolls with it, menus open
  // over it.  The bar asks the program to pause, seek and change the sound, and reads the state back.
  // the page before was a player over the whole screen (⛶) and went on to this one (the next episode): this page's
  // player goes on over the whole screen; a page without one gives the window its usual size back at once
  // Another player of the window for this video (the address of this page with it): asked once a page — the
  // address itself says which player it is for, and that page offers the usual player if it cannot play it either.
  let switched = false;
  function switchPlayer(address) {
    if (switched || !inApp || !address) return false;
    switched = true;
    location.replace(address);
    return true;
  }
  const FULL_KEY = "lb-video-full";
  const carriedFull = (() => {
    try {
      const on = sessionStorage.getItem(FULL_KEY) === "1";
      sessionStorage.removeItem(FULL_KEY);
      return on;
    } catch (_) {
      return false;
    }
  })();
  // (v5.44.116) F puts the player on the whole screen only where F is no key of the page: the card page keeps it for
  // «В избранное» (its keys — data-hotkeys, «Горячие клавиши»); the hint of ⛶ names F only then
  function fullByF() {
    let keys = {};
    try { keys = JSON.parse(document.body.dataset.hotkeys || "{}"); } catch (_) { /* no keys of its own */ }
    return !Object.values(keys).some((k) => String(k).toUpperCase() === "F");
  }
  const nativeVideo = (() => {
    // a card's video (data-id) or an episode of the tab «Видео» (data-episode: where to start, played once);
    // (v5.44.106) an episode of a site's series (data-stream: the token of its stream on the program — series.js sets it)
    const box = document.querySelector(".native-video[data-id], .native-video[data-episode], .native-video[data-stream]");
    if (!box) return null;
    const frame = box.querySelector(".nv-frame");
    const play = box.querySelector(".nv-play");
    const time = box.querySelector(".nv-time");
    const seek = box.querySelector(".nv-seek");
    const mute = box.querySelector(".nv-mute");
    const volume = box.querySelector(".nv-volume");
    const problem = box.querySelector(".nv-problem");
    const tracksRow = box.querySelector(".nv-tracks");
    const audioMenu = box.querySelector(".nv-audio");
    const subsMenu = box.querySelector(".nv-subs");
    const resumeButton = box.querySelector(".nv-resume");
    const restartButton = box.querySelector(".nv-restart");
    const bigButton = box.querySelector(".nv-big");
    const fullButton = box.querySelector(".nv-full");
    const gear = box.querySelector(".nv-gear");
    const osdBox = box.querySelector(".nv-osd");
    const poster = frame.getAttribute("src");
    // (v5.44.214) ⚙: the voice-overs and subtitles in a menu over the bar (as Kodik's), closed by a click elsewhere,
    // Esc, or the bar hiding
    let osdTimer = 0;
    function setMenu(open) {
      if (!gear || !tracksRow) return;
      const on = !!open && !tracksRow.hidden;
      box.classList.toggle("nv-menu", on);
      gear.setAttribute("aria-expanded", on ? "true" : "false");
    }
    function osd(text) {                          // a word over the picture for a moment (the volume, a jump)
      if (!osdBox) return;
      osdBox.textContent = text;
      osdBox.hidden = false;
      clearTimeout(osdTimer);
      osdTimer = setTimeout(() => { osdBox.hidden = true; }, 900);
    }
    document.addEventListener("pointerdown", (event) => {
      if (box.classList.contains("nv-menu") && !event.target.closest(".nv-tracks, .nv-gear")) setMenu(false);
    }, true);
    let token = "";
    let state = {};
    let seeking = false;
    let starting = null;
    let timer = 0;
    // ── jumps (v5.44.224).  A jump is counted from the place the play is at NOW: the place asked for last while the
    // program is not there yet (``aim``), else the place it told last plus the time since — not the place of the last
    // poll, 0.3 s old and older: two quick presses of → were both counted from it (one jump for two), and a held key
    // jumped to nearly the same place again and again, each time a little back (owner, 28.11.2026: «сначала
    // показывает на пару кадров назад а потом перематывает … зажатием пиздец»).  One request at a time, never more
    // often than ``JUMP_EVERY`` — the newest place is the one sent last, so two jumps cannot arrive the other way round.
    const JUMP_EVERY = 110;                      // ms between two jumps sent (the program makes one in about that)
    const AIM_NEAR = 1.5;                        // seconds the program's place may be off the one asked for: it is there
    const AIM_WAIT = 4000;                       // ms a place asked for is believed without the program getting there
    let aim = null;                              // {at: seconds, when: performance.now()}
    let jumpBusy = false, jumpNext = null, jumpSent = 0, jumpTimer = 0;
    let osdJump = 0, osdJumpAt = 0;              // «+ 15 с»: presses one after another add up in the word shown
    const speed = () => Number(state.rate) || 1;   // (v5.44.228) a second of the clock is this many of the video
    function aimedAt() {                         // where the play asked to jump is by now
      return aim.at + (state.playing ? Math.max(0, performance.now() - aim.when) / 1000 * speed() : 0);
    }
    function nowAt() {                           // the place of the play this very moment, seconds
      if (aim) return aimedAt();
      const told = Number(state.position) || 0;
      if (!state.playing) return told;
      const toldAt = Number(state.position_at) || 0;
      const age = toldAt > 0 ? Date.now() / 1000 - toldAt : 0;
      return told + Math.max(0, Math.min(age, 2)) * speed();
    }
    // ── (v5.44.228) the speed of the play: 0.5 … 2 (the owner chose it from the list of ideas, 29.11.2026).  The
    // button of the bar shows it; an episode's speed is remembered for the next episodes (this browser), a card's
    // video always begins at its own speed.
    const RATES = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
    const RATE_KEY = "lb-video-rate";
    const rateButton = box.querySelector(".nv-rate");
    const keepsRate = () => box.dataset.episode !== undefined || box.dataset.stream !== undefined;
    const rateWord = (rate) => String(Math.round(rate * 100) / 100).replace(".", ",") + "×";
    function keptRate() {
      if (!keepsRate()) return 1;
      let kept = 1;
      try { kept = Number(localStorage.getItem(RATE_KEY)) || 1; } catch (_) { kept = 1; }
      return RATES.includes(kept) ? kept : 1;
    }
    function showRate() {
      if (!rateButton) return;
      const rate = token ? speed() : keptRate();
      rateButton.textContent = rateWord(rate);
      rateButton.classList.toggle("on", Math.abs(rate - 1) > 0.001);
    }
    function setRate(rate) {
      if (keepsRate()) {
        try { localStorage.setItem(RATE_KEY, String(rate)); } catch (_) { /* this play only */ }
      }
      osd(rateWord(rate));
      if (!token) { showRate(); return; }       // not playing yet: the play begins at it (an episode)
      if (aim) aim = { at: aimedAt(), when: performance.now() };   // the jump goes on from where it is, at the new speed
      state.rate = rate;
      showRate();
      command("rate", { value: rate });
    }
    function rateStep(step, round) {
      const now = token ? speed() : keptRate();
      let at = RATES.findIndex((r) => Math.abs(r - now) < 0.001);
      if (at < 0) at = RATES.indexOf(1);
      at += step;
      if (round && at >= RATES.length) at = 0;
      setRate(RATES[Math.max(0, Math.min(RATES.length - 1, at))]);
    }
    showRate();
    function sendJump() {
      if (jumpBusy || jumpNext === null) return;
      const wait = JUMP_EVERY - (performance.now() - jumpSent);
      clearTimeout(jumpTimer);
      if (wait > 0) {
        jumpTimer = setTimeout(sendJump, wait);
        return;
      }
      const value = jumpNext;
      jumpNext = null;
      jumpBusy = true;
      jumpSent = performance.now();
      command("seek", { value }).finally(() => { jumpBusy = false; sendJump(); });
    }
    function jumpTo(seconds) {
      const to = Math.max(0, Number(seconds) || 0);
      aim = { at: to, when: performance.now() };
      jumpNext = to;
      const duration = Number(state.duration) || 0;
      if (!seeking) {                            // the bar and the time are there at once, not at the next poll
        time.textContent = clock(to) + " / " + clock(duration);
        if (duration > 0) seek.value = String(Math.round(1000 * Math.min(to, duration) / duration));
      }
      sendJump();
    }
    // the furthest place reached (what was watched before, then this play): «Продолжить просмотр» when well before it
    let furthest = Math.max(Number(box.dataset.resume) || 0, Number(box.dataset.from) || 0);
    let resumeUsed = false;
    let wasPlaying = false;
    const RESUME_GAP = Number(box.dataset.resumeGap) || 15;
    const RESUME_END = box.dataset.resumeEnd !== undefined ? Number(box.dataset.resumeEnd) || 0 : 10;  // the end credits

    const clock = (value) => {
      const t = Math.max(0, Math.floor(Number(value) || 0));
      const hours = Math.floor(t / 3600), minutes = Math.floor(t / 60) % 60, seconds = t % 60;
      return (hours ? hours + ":" + String(minutes).padStart(2, "0") : String(minutes)) + ":" +
        String(seconds).padStart(2, "0");
    };
    function place() {
      const r = frame.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      return { w: Math.round(r.width * dpr), h: Math.round(r.height * dpr) };
    }
    function showProblem(text) {
      problem.querySelector("p").textContent = text;
      problem.hidden = false;
      box.classList.add("failed");
    }
    function ended() {
      token = "";
      clearTimeout(timer);
      clearTimeout(jumpTimer);
      aim = null;                                // a jump of the play that is over is not the next play's
      jumpNext = null;
      box.classList.remove("started", "playing");
      frame.src = poster;
      play.textContent = "▶";
      if (tracksRow) tracksRow.hidden = true;
      if (resumeButton) resumeButton.hidden = true;
      box.querySelectorAll(".nv-skip").forEach((b) => { b.hidden = true; });     // «Пропустить …»: while it plays
      showSaved();
    }
    // before the play: where it starts — an episode watched before goes on from its place (the bar shows it, the
    // big button says so); «Сначала» — from the beginning instead
    function showSaved() {
      if (token) return;
      const at = Number(box.dataset.from) || 0;
      const length = Number(box.dataset.length) || Number(state.duration) || 0;
      if (at > 0) {
        time.textContent = clock(at) + " / " + (length > 0 ? clock(length) : "–:––");
        if (length > 0) seek.value = String(Math.round(1000 * Math.min(at, length) / length));
      }
      if (!bigButton) return;
      bigButton.classList.toggle("resume", at > 0);
      bigButton.textContent = at > 0 ? "▶ Продолжить с " + clock(at) : "▶";
      bigButton.setAttribute("aria-label", at > 0 ? "Продолжить с " + clock(at) : "Смотреть");
      if (restartButton) restartButton.hidden = !(at > 0);
    }
    function restart() {
      box.dataset.from = "0";
      showSaved();
      if (token) jumpTo(0);
      else start();
    }
    function start() {
      if (starting) return starting;
      problem.hidden = true;
      box.classList.remove("failed");
      starting = (async () => {
        try {
          if (box.dataset.stream === "") throw new Error("выберите серию");
          const what = box.dataset.episode
            ? { cmd: "start", episode: box.dataset.episode, from: Number(box.dataset.from) || 0,
                loop: box.dataset.loop !== "0" }
            : box.dataset.stream !== undefined
              ? { cmd: "start", stream: box.dataset.stream, from: Number(box.dataset.from) || 0, loop: false }
              // (v5.44.121) a long video of the library: once, from its place (data-loop="0", data-from)
              : { cmd: "start", id: Number(box.dataset.id), from: Number(box.dataset.from) || 0,
                  loop: box.dataset.loop !== "0" };
          const reply = await appRequest("video", Object.assign(what, place()));
          token = reply.token || "";
          if (!token) throw new Error("видео не запустилось");
          aim = null;
          frame.src = "/video/live/" + token;
          box.classList.add("started");
          poll();
          const kept = keptRate();               // (v5.44.228) an episode: at the speed chosen for the one before
          if (Math.abs(kept - 1) > 0.001) {
            state.rate = kept;
            appRequest("video", { cmd: "rate", token, value: kept }).catch(() => {});
          }
          showRate();
        } catch (err) {
          showProblem(err.message);
        } finally {
          starting = null;
        }
      })();
      return starting;
    }
    async function command(cmd, extra) {
      if (!token) {
        await start();
        if (cmd === "toggle" || cmd === "play") return;
        if (!token) return;
      }
      try {
        await appRequest("video", Object.assign({ cmd, token }, extra || {}));
      } catch (err) {
        if (err.data && err.data.over) ended();
        else say(null, err.message, true);
      }
    }
    function render() {
      const width = Number(state.width) || 0, height = Number(state.height) || 0;
      if (width > 0 && height > 0 && (frame.dataset.w !== String(width) || frame.dataset.h !== String(height))) {
        frame.dataset.w = String(width);           // the video's own size: its place on the page, then its frames
        frame.dataset.h = String(height);
        fitPicture();
        command("size", place());
      }
      const playing = !!state.playing;
      if (playing !== wasPlaying) {
        wasPlaying = playing;
        wake();                                  // on the whole screen: the bar shows on a pause, hides while playing
        const at = Number(state.position) || 0;
        if (!playing && at > 1 && !state.ended) box.dataset.from = String(at);   // a later start goes on from here
      }
      if (state.ended) box.dataset.from = "0";
      play.setAttribute("aria-label", playing ? "Пауза" : "Пуск");   // its icon: .native-video.playing (booru.css)
      box.classList.toggle("playing", playing);
      showRate();
      const duration = Number(state.duration) || 0;
      let position = Number(state.position) || 0;
      if (aim) {                                 // a jump asked for: the program is there — or its place by now
        const expected = aimedAt();
        if (Math.abs(position - expected) <= AIM_NEAR || performance.now() - aim.when > AIM_WAIT) aim = null;
        else position = duration > 0 ? Math.min(expected, duration) : expected;
      }
      if (!seeking) {
        time.textContent = clock(position) + " / " + clock(duration);
        if (duration > 0) seek.value = String(Math.round(1000 * position / duration));
      }
      if (mute.dataset.muted !== (state.muted ? "1" : "0")) {          // its icon: data-muted (booru.css)
        mute.dataset.muted = state.muted ? "1" : "0";
        mute.setAttribute("aria-label", state.muted ? "Включить звук" : "Выключить звук");
      }
      if (document.activeElement !== volume && Date.now() - volumeSet > 1500 && state.volume !== undefined) {
        volume.value = String(state.volume);
      }
      box.classList.toggle("ended", !!state.ended);
      if (state.error) {
        // (v5.44) the program's own player cannot show this file (AV1 without the graphics card's help): the window's
        // browser plays it — once; a page opened for that player already says what went wrong
        if (box.dataset.other && switchPlayer(box.dataset.other)) return;
        showProblem("Видео не открылось: " + state.error);
      }
      renderTracks();
      renderResume(position, duration, playing);
      // the tab «Видео» keeps what was watched and goes on to the next episode (videos.js)
      box.dispatchEvent(new CustomEvent("lb-video-state", { detail: state }));
    }
    // ── «Продолжить просмотр 12:34»: back to the furthest place reached ──
    function renderResume(position, duration, playing) {
      if (!resumeButton) return;
      if (playing && !seeking) {
        if (position >= furthest - 1) resumeUsed = false;       // reached: offered again after a jump back
        furthest = Math.max(furthest, position);
      }
      const ahead = !!token && !resumeUsed && furthest - position > RESUME_GAP &&
        (!duration || furthest < duration - RESUME_END);
      if (ahead) resumeButton.querySelector(".nv-resume-at").textContent = clock(furthest);
      resumeButton.hidden = !ahead;
    }
    function resumeHere() {
      if (!token || !(furthest > 0)) return;
      resumeUsed = true;
      if (resumeButton) resumeButton.hidden = true;
      jumpTo(furthest);
    }

    // what the full-size player takes over: the moment, playing or paused, the voice-over and subtitles chosen here
    function moment() {
      const playingNow = token ? !!state.playing : true;
      const at = token ? Number(state.position) || 0 : Number(box.dataset.from) || 0;
      const tracks = {};
      const audio = Array.isArray(state.audio_tracks) ? state.audio_tracks : [];
      if (token && audio.length > 1 && audio[Number(state.audio)]) {
        const t = audio[Number(state.audio)];
        tracks.audio = { name: t.name || "", title: t.title || "", lang: t.lang || "" };
      }
      const subs = Array.isArray(state.subtitles) ? state.subtitles : [];
      if (token && state.subtitle !== undefined) {
        const t = subs.find((s) => s.id === String(state.subtitle));
        if (String(state.subtitle) === "-1") tracks.subtitle = { off: true };
        else if (t) tracks.subtitle = { name: t.name || "", title: t.title || "", lang: t.lang || "", file: !!t.file };
      }
      return { from: at, playing: playingNow, resume: Math.max(furthest, at), tracks };
    }

    // ── voice-overs and subtitles: the file's tracks (the program lists them) and subtitle files next to it ──
    let chosenAt = 0;                            // a menu just used: the state does not move it back meanwhile
    function fill(menu, items, key) {
      if (menu.dataset.key === key) return;
      menu.dataset.key = key;
      menu.textContent = "";
      items.forEach((group) => {
        let parent = menu;
        if (group.label) {
          parent = document.createElement("optgroup");
          parent.label = group.label;
          menu.append(parent);
        }
        group.options.forEach(([value, text]) => {
          const option = document.createElement("option");
          option.value = value;
          option.textContent = text;
          parent.append(option);
        });
      });
    }
    function renderTracks() {
      if (!tracksRow) return;
      const audio = Array.isArray(state.audio_tracks) ? state.audio_tracks : [];
      const subs = Array.isArray(state.subtitles) ? state.subtitles : [];
      fill(audioMenu, [{ options: audio.map((t, n) => [String(n), t.name || "Дорожка " + (n + 1)]) }],
        JSON.stringify(audio));
      const inside = subs.filter((t) => !t.file), beside = subs.filter((t) => t.file);
      const both = inside.length && beside.length;
      fill(subsMenu, [{ options: [["-1", "Без субтитров"]] },
        { label: both ? "В файле видео" : "", options: inside.map((t) => [t.id, t.name]) },
        { label: both ? "Файлы рядом с видео" : "", options: beside.map((t) => [t.id, t.name]) }], JSON.stringify(subs));
      if (Date.now() - chosenAt > 2500) {
        if (document.activeElement !== audioMenu && state.audio !== undefined) audioMenu.value = String(state.audio);
        if (document.activeElement !== subsMenu && state.subtitle !== undefined) subsMenu.value = String(state.subtitle);
      }
      // the voice-overs are chosen on the page of the series (series.js «Озвучка») — here only at full screen
      const outside = !box.classList.contains("nv-fullscreen") && !!document.querySelector(".vdubs, [data-sv-voice]");
      audioMenu.closest(".nv-track").hidden = audio.length < 2 || outside;
      subsMenu.closest(".nv-track").hidden = !subs.length;
      tracksRow.querySelector(".nv-track-note").textContent = state.subtitle_error || "";
      tracksRow.hidden = (audio.length < 2 || outside) && !subs.length && !state.subtitle_error;
      if (gear) {
        gear.hidden = tracksRow.hidden;
        if (tracksRow.hidden) setMenu(false);
        else if (state.subtitle_error && !box.classList.contains("nv-menu")) setMenu(true);   // its word is seen
      }
    }
    function choose(cmd, value, track) {
      chosenAt = Date.now();
      const t = track || {};
      command(cmd, { value: String(value), name: t.name || "", title: t.title || "", lang: t.lang || "" });
    }
    if (tracksRow) {
      audioMenu.addEventListener("change", () => choose("audio", audioMenu.value,
        (state.audio_tracks || [])[Number(audioMenu.value)]));
      subsMenu.addEventListener("change", () => choose("subtitle", subsMenu.value,
        (state.subtitles || []).find((t) => t.id === subsMenu.value)));
    }
    async function poll() {
      clearTimeout(timer);
      if (!token) return;
      const mine = token;
      try {
        const response = await fetch("/api/video/state?token=" + encodeURIComponent(mine), { credentials: "same-origin" });
        const answer = await response.json();
        if (mine !== token) return;
        if (answer.over) {
          ended();
          return;
        }
        state = answer;
        render();
      } catch (_) {
        /* asked again in a moment */
      }
      timer = setTimeout(poll, 300);
    }
    seek.addEventListener("input", () => {
      seeking = true;
      const duration = Number(state.duration) || 0;
      time.textContent = clock(duration * seek.value / 1000) + " / " + clock(duration);
    });
    seek.addEventListener("change", () => {
      const duration = Number(state.duration) || 0;
      seeking = false;
      if (duration > 0) jumpTo(duration * seek.value / 1000);
    });
    // (v5.44.214) the time under the mouse on the seek line, as Kodik's (booru.css .nv-seek-tip)
    const seekBar = box.querySelector(".nv-bar");
    const seekTip = document.createElement("span");
    seekTip.className = "nv-seek-tip";
    seekTip.hidden = true;
    seekTip.setAttribute("aria-hidden", "true");
    // (v5.44.230) over the time — the frame of that place (an episode of the folder: ``/videos/frame/<id>?peek=N``,
    // one of PEEKS places of the episode, made when first asked and kept); asked when the mouse has rested PEEK_REST
    // on a place, not for every point it passes; a frame still being made is asked again
    const PEEKS = 60, PEEK_REST = 140, PEEK_AGAIN = 1500, PEEK_TRIES = 5;
    const seekPic = document.createElement("img");
    seekPic.className = "nv-seek-pic";
    seekPic.alt = "";
    seekPic.hidden = true;
    const seekTime = document.createElement("span");
    seekTip.append(seekPic, seekTime);
    seekBar.append(seekTip);
    let peekAt = -1, peekShown = -1, peekTimer = 0, peekTries = 0;
    const peekOf = () => (box.dataset.episode && box.dataset.stream === undefined ? box.dataset.episode : "");
    function askPeek() {
      const id = peekOf();
      if (!id || peekAt < 0 || seekTip.hidden) return;
      const wanted = peekAt;
      const probe = new Image();
      probe.onload = () => {
        if (wanted !== peekAt || seekTip.hidden) return;
        seekPic.src = probe.src;
        seekPic.hidden = false;
        peekShown = wanted;
      };
      probe.onerror = () => {                     // still being made («503, ask again»), or no picture there
        if (wanted !== peekAt || seekTip.hidden || ++peekTries >= PEEK_TRIES) return;
        clearTimeout(peekTimer);
        peekTimer = setTimeout(askPeek, PEEK_AGAIN);
      };
      probe.src = "/videos/frame/" + encodeURIComponent(id) + "?peek=" + wanted + (peekTries ? "&again=" + peekTries : "");
    }
    seek.addEventListener("pointermove", (event) => {
      const duration = Number(state.duration) || Number(box.dataset.length) || 0;
      if (!(duration > 0)) { seekTip.hidden = true; return; }
      const line = seek.getBoundingClientRect();
      const bar = seekBar.getBoundingClientRect();
      const share = Math.min(1, Math.max(0, (event.clientX - line.left) / Math.max(1, line.width)));
      seekTime.textContent = clock(duration * share);
      const half = seekPic.hidden ? 28 : 124;
      seekTip.style.left = Math.min(bar.width - half, Math.max(half, event.clientX - bar.left)) + "px";
      seekTip.style.bottom = Math.round(bar.bottom - line.top + 6) + "px";
      seekTip.hidden = false;
      if (peekOf()) {
        const place = Math.min(PEEKS - 1, Math.max(0, Math.round(share * (PEEKS + 1)) - 1));
        if (place !== peekAt) {
          peekAt = place;
          peekTries = 0;
          if (place !== peekShown) seekPic.hidden = true;      // never the frame of another place under this time
          clearTimeout(peekTimer);
          peekTimer = setTimeout(askPeek, PEEK_REST);
        }
      }
    });
    seek.addEventListener("pointerleave", () => {
      seekTip.hidden = true;
      clearTimeout(peekTimer);
      peekAt = -1;
    });
    let volumeTimer = 0;
    let volumeSet = 0;                           // when the slider was moved: the state does not move it back meanwhile
    let volumeWaits = null;                      // the volume about to be sent (it also turns «без звука» off)
    volume.addEventListener("input", () => {
      const value = Number(volume.value);
      volumeSet = Date.now();
      clearTimeout(volumeTimer);
      volumeWaits = value;
      volumeTimer = setTimeout(() => { volumeWaits = null; command("volume", { value }); }, 60);
    });
    // (v5.44.214) M right after ↑ ↓: the volume goes first, then the sound off — not the other way round (the late
    // volume turned the sound back on)
    function sendVolume() {
      if (volumeWaits === null) return false;
      clearTimeout(volumeTimer);
      const value = volumeWaits;
      volumeWaits = null;
      command("volume", { value });
      return true;
    }
    let sizing = 0;
    window.addEventListener("resize", () => {
      clearTimeout(sizing);
      sizing = setTimeout(() => { if (token) command("size", place()); }, 300);
    });
    function stopHere() {
      if (token) appRequest("video", { cmd: "stop", token }).catch(() => {});
      ended();
    }
    // the moment as the program has it now: the last poll may be 0.3 s old — before a jump just made
    async function fresh() {
      if (!token) return;
      const mine = token;
      try {
        const response = await fetch("/api/video/state?token=" + encodeURIComponent(mine), { credentials: "same-origin" });
        const answer = await response.json();
        if (mine === token && !answer.over) state = answer;
      } catch (_) {
        /* the last poll's moment */
      }
    }
    // ── the whole screen: this same player over all of it — the window goes full screen (the program), the page puts
    // the player over itself (.nv-fullscreen); the bar hides while it plays and the mouse rests ──
    let fullOn = false;
    let idleTimer = 0;
    // (v5.44.224) on the whole screen the window draws the picture itself, under the page (ui/video_under.py: its
    // frames never go through the window's browser): the page is transparent over it — everything but this player
    // hidden, the player's own picture too (booru.css ``lb-video-under``); the window says when (``under``).
    // The whole screen is let go only when the window has given the picture back (``under(false)``): until then the
    // page's own picture is up to a second old — shown at once, it flashed a place already left.
    const UNDER_WAIT = 700;                       // … or by itself, if the window does not say
    const RESIZE_WAIT = 400;                      // the window going full screen: its new size comes by then …
    const RESIZE_SETTLES = 60;                    // … and is the last one when no other comes for this long
    let underOn = false;
    let fullShown = false;
    let holdTimer = 0;
    function showFull() {
      clearTimeout(holdTimer);
      if (!fullOn && underOn) {                   // left, the picture still the window's: as it is, for a moment
        holdTimer = setTimeout(() => { underOn = false; showFull(); }, UNDER_WAIT);
        return;
      }
      box.classList.toggle("nv-fullscreen", fullOn);
      document.documentElement.classList.toggle("lb-video-full", fullOn);
      box.classList.toggle("nv-under", fullOn && underOn);
      document.documentElement.classList.toggle("lb-video-under", fullOn && underOn);
      if (fullShown === fullOn) return;
      fullShown = fullOn;
      // its frames come at the size they are shown at: the new size once the page has laid it out
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (!fullShown) fitPicture();
        if (token) command("size", place());
      }));
    }
    function setFull(on, quiet) {
      on = !!on;
      if (on === fullOn) return;
      fullOn = on;
      showFull();
      try {                                      // the next episode (or the same page again) goes on full screen
        if (on) sessionStorage.setItem(FULL_KEY, "1"); else sessionStorage.removeItem(FULL_KEY);
      } catch (_) {
        /* this page only */
      }
      if (fullButton) {
        // (v5.44.116) F only where it is no key of the page (the card page keeps it for «В избранное»)
        const f = fullByF();
        fullButton.title = on ? (f ? "Выйти из полноэкранного режима (Esc, F)" : "Выйти из полноэкранного режима (Esc)")
          : (f ? "Во весь экран (F, двойной щелчок; Esc — выйти)" : "Во весь экран (двойной щелчок; Esc — выйти)");
        fullButton.setAttribute("aria-label", on ? "Выйти из полноэкранного режима" : "Во весь экран");
        fullButton.setAttribute("aria-pressed", on ? "true" : "false");
      }
      // ``own``: the player is the program's — the window may draw its picture itself
      if (inApp && !quiet) appRequest("video-screen", { on, own: true }).catch(() => {});
      if (on && !quiet) afterResize(drawn);
      wake();
    }
    // The window keeps the video over the page while they change (ui/video_under.py): the page says when it has
    // drawn itself anew — over the whole screen (once the window has its new size: ``afterResize``), or back in the
    // page with its own picture (``under(false)``)
    function drawn() {
      if (!inApp) return;
      requestAnimationFrame(() => requestAnimationFrame(() => { appRequest("video-under", {}).catch(() => {}); }));
    }
    function afterResize(then) {
      let timer = 0;
      const done = () => { clearTimeout(timer); window.removeEventListener("resize", sized); then(); };
      const sized = () => { clearTimeout(timer); timer = setTimeout(done, RESIZE_SETTLES); };
      window.addEventListener("resize", sized);
      timer = setTimeout(done, RESIZE_WAIT);      // (the window was full screen already: no new size comes)
    }
    function wake() {
      box.classList.remove("nv-idle");
      clearTimeout(idleTimer);
      if (!state.playing) return;
      idleTimer = setTimeout(function rest() {
        if (!state.playing) return;
        if (document.querySelector(".sv-sheet-wrap, .sv-pop, [data-sv-get]") || box.querySelector(".nv-bar:hover, .nv-tracks:hover, .nv-resume:hover, .nv-bar :focus-visible, .nv-tracks :focus-visible")) {
          idleTimer = setTimeout(rest, 1500);     // the mouse is on the buttons: they stay
          return;
        }
        if (box.matches(".nv-menu") && box.querySelector(".nv-tracks:focus-within")) {
          idleTimer = setTimeout(rest, 1500);     // a menu being chosen in: it stays
          return;
        }
        setMenu(false);
        box.classList.add("nv-idle");
      }, 2600);
    }
    box.tabIndex = 0;
    frame.addEventListener("pointerdown", () => box.focus({ preventScroll: true }));
    box.addEventListener("focusin", wake);
    document.addEventListener("sv-chooser-change", wake);
    box.addEventListener("keydown", wake);
    box.addEventListener("mousemove", wake);
    box.addEventListener("mousedown", wake);
    box.querySelector(".nv-screen").addEventListener("dblclick", (event) => {
      if (event.target.closest("button, a, select, input")) return;
      setFull(!fullOn);
    });

    // the window's own player (mpv where it is installed) — when this one cannot play the file; it goes on from
    // this moment (and gives the moment back: ``resume``)
    async function full() {
      if (box.dataset.stream !== undefined) return setFull(true);   // (v5.44.106) a stream: this player, whole screen
      if (fullOn) setFull(false);              // the window's player shows in the window as it was
      await fresh();
      const what = moment();
      stopHere();
      return appRequest("play-video", Object.assign(box.dataset.episode ? { episode: box.dataset.episode }
        : { id: Number(box.dataset.id) }, what));
    }
    if (frame.complete) fitPicture(); else frame.addEventListener("load", fitPicture, { once: true });
    showSaved();
    // (v5.44.227) a page the program opened again at its start («Открывать там, где закрыли» — ``still=1`` in the
    // address, core/window_place.py): its video waits for ▶, a program just started does not begin to sound
    let still = false;
    try {
      const here = new URL(location.href);
      if (here.searchParams.get("still") === "1") {
        still = true;
        here.searchParams.delete("still");                     // a reload of the page, a link kept: as any other
        history.replaceState(history.state, "", here.pathname + here.search + here.hash);
      }
    } catch (_) { /* the address stays as it is */ }
    if (still) box.dataset.autoplay = "0";
    if (inApp && carriedFull && box.dataset.full !== "1" && box.dataset.autoplay !== "0") setFull(true);
    // a card's video plays at once, as the old window's did; an episode — when asked (its button, the next one);
    // the next episode after one played full size — full size again
    if (inApp && box.dataset.full === "1") {
      try {
        const u = new URL(location.href);
        u.searchParams.delete("full");                          // a reload of the page stays in the page
        history.replaceState(history.state, "", u.pathname + u.search + u.hash);
      } catch (_) { /* the address stays as it is */ }
      full().catch((err) => showProblem(err.message));
    } else if (inApp && box.dataset.autoplay !== "0" && box.dataset.stream !== "") start();
    // (v5.44.121) an episode of a site asked to play: its stream is opened by the page (series.js), then start()
    else if (!inApp) showProblem("Это видео браузер показать не может.");
    return {
      toggle: () => command("toggle"),
      mute: () => command("mute", { value: sendVolume() ? true : !state.muted }),
      volumeBy: (amount) => {
        wake();
        volume.value = String(Math.max(0, Math.min(100, Number(volume.value) + amount)));
        volume.dispatchEvent(new Event("input"));
        if (state.muted) command("mute", { value: false });
        osd("Громкость " + volume.value + "%");
      },
      seekBy: (seconds) => {
        // presses one after another (a held key) add up — in the place and in the word over the picture
        const now = performance.now();
        osdJump = now - osdJumpAt < 900 && (osdJump < 0) === (seconds < 0) ? osdJump + seconds : seconds;
        osdJumpAt = now;
        osd((osdJump < 0 ? "− " : "+ ") + Math.abs(osdJump) + " с");
        const duration = Number(state.duration) || 0;
        let to = Math.max(0, nowAt() + seconds);
        if (duration > 1) to = Math.min(to, duration - 1);   // a held → stops a second before the end, not past it
        jumpTo(to);
      },
      menu: (open) => { setMenu(open === undefined ? !box.classList.contains("nv-menu") : open); wake(); },
      rateStep: (step, round) => { rateStep(step, round); wake(); },      // (v5.44.228) the speed of the play
      rate: () => (token ? speed() : keptRate()),
      closeMenu: () => { const was = box.classList.contains("nv-menu"); setMenu(false); return was; },
      // (v5.44.214) the keys of a player (as Kodik's) go to this one: the mouse over it, it in focus, the whole screen
      here: (target) => fullOn || box.matches(":hover") || !!(target && target.closest && target.closest(".native-video")),
      seekTo: (seconds) => jumpTo(seconds),
      audioTracks: () => (token && Array.isArray(state.audio_tracks) ? state.audio_tracks.slice() : []),
      chooseAudio: (n) => choose("audio", n, (state.audio_tracks || [])[n]),
      stop: stopHere,
      inPlayer: full,
      fullscreen: (on) => setFull(on === undefined ? !fullOn : on),
      isFull: () => fullOn,
      isPlaying: () => !!state.playing,
      // the window left full screen by itself (Esc, F11): the player is back in the page
      screen: (on) => setFull(on, true),
      // the window draws the picture of the whole screen itself (true) or gave it back to the page (false: it keeps
      // its own over the page until the page has drawn itself with the page's — ``drawn``)
      under: (on) => {
        underOn = !!on;
        showFull();
        if (!on) drawn();
      },
      isUnder: () => underOn && fullOn,
      start,
      restart,
      resumeHere,
      // the full-size player was left at ``position``: this player goes on from there (playing if it played); an
      // episode played to its end — the page goes on (videos.js hears «lb-video-full-left»)
      resume(position, length, playing, over) {
        const at = Math.max(0, Number(position) || 0);
        box.dataset.from = String(over ? 0 : at);
        furthest = Math.max(furthest, at);
        resumeUsed = false;
        box.dispatchEvent(new CustomEvent("lb-video-full-left", {
          detail: { position: at, duration: Number(length) || 0, playing: !!playing, ended: !!over } }));
        if (!over && playing) start();
      },
    };
  })();

  if (inApp && carriedFull && !(nativeVideo && nativeVideo.isFull())) {
    appRequest("video-screen", { on: false }).catch(() => {});   // no player to go on with: the usual window
  }

  // the arrows belong to what has the focus: a field, a list, a slider (not the player's), a menu
  function arrowsOwn(target) {
    if (!target || !target.closest) return false;
    if (target.closest(".native-video")) return false;
    return !!target.closest("input, select, textarea, [contenteditable], [role=listbox], [role=menu], [role=slider], [role=tablist]");
  }

  document.addEventListener("keydown", (event) => {
    if (!nativeVideo || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (typing(event.target) || document.querySelector(".sv-sheet-wrap, .sv-pop, [data-sv-get]")) return;
    if (event.code === "Space" && !(event.target.closest && event.target.closest("button, a"))) {
      event.preventDefault();
      nativeVideo.toggle();
    } else if ((event.code === "ArrowUp" || event.code === "ArrowDown") &&
               (nativeVideo.here(event.target) || (nativeVideo.isPlaying() && (event.target === document.body ||
                (event.target.closest?.(".sv") && !arrowsOwn(event.target)))))) {
      // (v5.44.214) as Kodik's: the mouse over the player — or it plays and the focus is not in a list or a field
      // of the page of a series (a tile of an episode clicked before: the arrows scrolled the page instead of the
      // volume); a post page keeps ↑ ↓ of its buttons for the page
      event.preventDefault();
      nativeVideo.volumeBy(event.code === "ArrowUp" ? 5 : -5);
    } else if ((event.code === "ArrowLeft" || event.code === "ArrowRight") && !event.shiftKey &&
               nativeVideo.here(event.target)) {
      event.preventDefault();                   // in the player ← → jump 5 s (as Kodik's); elsewhere — the episodes
      event.stopImmediatePropagation();
      nativeVideo.seekBy(event.code === "ArrowLeft" ? -5 : 5);
    } else if (event.code === "KeyM" || event.code === "KeyE") {
      event.preventDefault();
      nativeVideo.mute();
    } else if (event.shiftKey && (event.code === "Period" || event.code === "Comma")) {
      event.preventDefault();                   // (v5.44.228) > faster, < slower — the keys, whatever the layout
      nativeVideo.rateStep(event.code === "Period" ? 1 : -1);
    } else if (event.code === "KeyJ" || event.code === "KeyL") {
      event.preventDefault();
      nativeVideo.seekBy(event.code === "KeyJ" ? -5 : 5);
    } else if (event.code === "KeyF" && fullByF()) {
      event.preventDefault();                   // (a post page keeps F for «Избранное» — its ⛶ and a double click)
      nativeVideo.fullscreen();
    } else if (event.code === "Escape" && nativeVideo.closeMenu()) {
      event.preventDefault();                   // Esc closes ⚙ first
    } else if (event.code === "Escape" && nativeVideo.isFull()) {
      event.preventDefault();                   // (the window's Esc usually comes first: ui/web_gallery_page.py)
      nativeVideo.fullscreen(false);
    } else if (nativeVideo.isFull() && (event.code === "ArrowLeft" || event.code === "ArrowRight")) {
      event.preventDefault();                   // on the whole screen ← → jump as in players (J and L too)
      event.stopImmediatePropagation();
      nativeVideo.seekBy(event.code === "ArrowLeft" ? -5 : 5);
    }
  }, true);

  // ── dragging a picture out of the window (with its tags written into the copy) ──
  document.addEventListener("dragstart", (event) => {
    if (!inApp) return;                       // a browser drags its own way
    const holder = event.target.closest && event.target.closest(".thumb[data-id], .media-wrap[data-id]");
    if (!holder) return;
    event.preventDefault();
    appRequest("drag-file", { id: Number(holder.dataset.id) }).catch((err) => say(null, err.message, true));
  });

  // ── a colour of one's own for a tag: right click on its name ──
  function closeColorBox() {
    const box = document.querySelector(".color-box");
    if (box) box.remove();
  }

  function paintTag(tag, color) {
    document.querySelectorAll('.tag-name[data-tag="' + CSS.escape(tag) + '"]').forEach((a) => {
      a.style.color = color || "";
    });
  }

  async function saveTagColor(tag, color) {
    try {
      await appRequest("tag-color", { tag, color });
      paintTag(tag, color);
    } catch (err) {
      say(null, err.message, true);
    }
  }

  document.addEventListener("contextmenu", (event) => {
    const link = event.target.closest && event.target.closest(".tag-name[data-tag]");
    if (!link) return;
    event.preventDefault();
    closeColorBox();
    const tag = link.dataset.tag;
    const box = document.createElement("div");
    box.className = "color-box";
    box.innerHTML = '<p class="color-title"></p><input type="color" aria-label="Цвет тега">' +
      '<button type="button" class="link" data-reset>Обычный цвет</button>';
    box.querySelector(".color-title").textContent = "Цвет тега «" + tag.replace(/_/g, " ") + "»";
    const input = box.querySelector("input");
    const current = getComputedStyle(link).color.match(/\d+/g) || [0, 0, 0];
    input.value = "#" + current.slice(0, 3).map((n) => Number(n).toString(16).padStart(2, "0")).join("");
    input.addEventListener("change", () => saveTagColor(tag, input.value));
    box.querySelector("[data-reset]").addEventListener("click", () => { saveTagColor(tag, ""); closeColorBox(); });
    document.body.appendChild(box);
    box.style.left = Math.min(event.clientX, window.innerWidth - box.offsetWidth - 8) + "px";
    box.style.top = Math.min(event.clientY, window.innerHeight - box.offsetHeight - 8) + "px";
  });
  document.addEventListener("mousedown", (event) => {
    if (!event.target.closest(".color-box")) closeColorBox();
  });

  // ── the post page keys of the old viewer («Горячие клавиши» in the settings) ──
  const hotkeys = (() => {
    try { return JSON.parse(document.body.dataset.hotkeys || "{}"); } catch (_) { return {}; }
  })();

  function keyName(event) {
    // Letters and digits by their place on the keyboard, so the Russian layout works the same.
    const code = event.code || "";
    if (code.startsWith("Key")) return code.slice(3);
    if (code.startsWith("Digit")) return code.slice(5);
    if (code === "Equal" || code === "NumpadAdd") return "+";
    if (code === "Minus" || code === "NumpadSubtract") return "-";
    if (code === "Numpad0") return "0";
    return event.key.length === 1 ? event.key.toUpperCase() : event.key;
  }

  let zoom = 0;                      // 0 = fitted to the window
  function setZoom(next) {
    const img = postPicture();
    if (!img || !img.naturalWidth) return;
    const wrap = img.closest(".media-wrap");
    if (next <= 0) {
      zoom = 0;
      img.classList.add("fit");
      img.style.width = "";
      if (wrap) wrap.style.maxWidth = "";
      fitPicture();
      return;
    }
    zoom = Math.max(0.1, Math.min(8, next));
    img.classList.remove("fit");
    img.style.width = Math.round(img.naturalWidth * zoom) + "px";
    if (wrap) wrap.style.maxWidth = "none";     // the notes stay over their places when zoomed
    fitPicture();
  }
  function currentZoom() {
    const img = postPicture();
    if (!img || !img.naturalWidth) return 1;
    return zoom || img.clientWidth / img.naturalWidth;
  }

  // (v5.44.40) full size, then bring the clicked part of the picture to where the click was (under the cursor, or
  // the centre when there is no cursor — the button).  Depending on the layout the picture scrolls inside
  // ``.post-stage`` or the whole page scrolls (across as well as down), so both are moved: ``.post-stage`` takes what
  // it can and the page takes the rest.  A big picture then lands on the very part the person pointed at.
  function zoomToPoint(fx, fy, event) {
    const img = postPicture();
    if (!img) return;
    const stage = img.closest(".post-stage");
    setZoom(1);
    if (!img.clientWidth) return;
    const targetX = fx * img.clientWidth;             // the point on the now-full picture
    const targetY = fy * img.clientHeight;
    const anchorX = event ? event.clientX : window.innerWidth / 2;
    const anchorY = event ? event.clientY : window.innerHeight / 2;
    // where that point sits in the window right now (reading the rect flushes the full-size layout first)
    const where = () => { const r = img.getBoundingClientRect(); return [r.left + targetX, r.top + targetY]; };
    if (stage) {                                      // the stage scrolls what it can (clamped on its own)
      const [vx, vy] = where();
      stage.scrollLeft += vx - anchorX;
      stage.scrollTop += vy - anchorY;
    }
    const [vx, vy] = where();                         // whatever the stage could not scroll, the page does
    window.scrollBy(vx - anchorX, vy - anchorY);
  }

  const hotkeyActions = {
    previous: () => { const a = document.querySelector('a[data-key="ArrowLeft"]'); if (a) location.href = a.href; },
    next: () => { const a = document.querySelector('a[data-key="ArrowRight"]'); if (a) location.href = a.href; },
    favorite: () => { const b = document.querySelector('[data-action="favorite"]'); if (b) b.click(); },
    fit: () => { const img = postPicture(); if (img) { setZoom(img.classList.contains("fit") ? 1 : 0); } },
    volume: () => {
      const v = document.querySelector("video.post-media");
      if (v) v.muted = !v.muted;
      else if (nativeVideo) nativeVideo.mute();
    },
    back: () => { const a = document.querySelector(".nav-back"); if (a) location.href = a.href; },
    fullscreen: () => {
      if (inApp) appRequest("fullscreen").catch(() => {});
      else if (document.fullscreenElement) document.exitFullscreen();
      else document.documentElement.requestFullscreen();
    },
    zoom_in: () => setZoom(currentZoom() * 1.25),
    zoom_out: () => setZoom(currentZoom() / 1.25),
    zoom_reset: () => setZoom(0),
    notes: () => { const b = document.querySelector('[data-action="notes"]'); if (b) b.click(); },
    // (v5.44.227) «Случайная»: of the search the card belongs to (its nav), else of the list's (the result bar, the tabs)
    random: () => {
      const a = document.querySelector(".nav-random") || document.querySelector(".random-link")
        || document.querySelector(".sections-random");
      if (a) location.href = a.href;
    },
  };

  if (Object.keys(hotkeys).length) {
    document.addEventListener("keydown", (event) => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || typing(event.target)) return;
      const name = keyName(event);
      for (const [action, combo] of Object.entries(hotkeys)) {
        if (String(combo).toUpperCase() === name.toUpperCase() && hotkeyActions[action]) {
          if (action === "fullscreen" && !inApp && name === "F11") return;   // the browser's own F11
          event.preventDefault();
          hotkeyActions[action]();
          return;
        }
      }
    });
  }

  // A video the window cannot play: offer the usual player instead of an empty frame.  (v5.44) In the program window
  // the page first goes over to the program's own player (data-other — this page with it): the window's browser has
  // no H.264, H.265 or AAC, and a «.webm» may have them inside; a picture that never shows (H.265: the sound plays,
  // the picture stays empty) is the same failure.
  document.querySelectorAll("video.post-media, video.vvideo").forEach((video) => {
    const fallback = (video.closest(".vstage") || video.parentElement).querySelector(".video-fallback");
    const giveUp = () => {
      if (video.dataset.other && switchPlayer(video.dataset.other)) return;
      if (!fallback || !video.classList.contains("post-media")) return;   // the tab «Видео»: videos.js says it
      video.hidden = true;
      fallback.hidden = false;
    };
    video.addEventListener("error", giveUp);
    if (video.error) giveUp();             // failed before this script ran
    if (video.dataset.picture === "1") {
      const noPicture = () => { if (video.readyState >= 2 && !video.videoWidth) giveUp(); };
      video.addEventListener("loadeddata", noPicture);
      noPicture();
    }
  });

  // (v5.44.120) «Загрузки» of the header: its number (going and waiting) asked every few seconds while the page is seen
  // (the page «Загрузки» itself sets it from its own state)
  const downloadsBadge = document.querySelector(".top [data-dl-badge]");
  if (downloadsBadge && !document.getElementById("downloads")) {
    let badgeTimer = 0;
    let badgeAsking = false;             // one question at a time: the page shown again while one is on its way
    const badgeTick = () => {
      clearTimeout(badgeTimer);
      if (document.hidden || badgeAsking) return;
      badgeAsking = true;
      fetch("/api/downloads/count", { credentials: "same-origin", cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          if (!data) return;
          const n = Number(data.count) || 0;
          const pill = downloadsBadge.querySelector("[data-dl-n]");
          pill.textContent = n ? String(n) : "";
          pill.hidden = !n;
          downloadsBadge.classList.toggle("on", n > 0);
          // (v5.44.165) «Установлено обновление … — перезапустите» (html.update_notice): said on a page that was
          // open when the update came, too — above the page, where a page opened later has it
          const place = document.querySelector("body > .layout");
          if (data.notice && place && !document.querySelector(".update-notice")) {
            place.insertAdjacentHTML("beforebegin", data.notice);
            // the gallery counted its pictures without this line: counted again, as after the window changed its
            // size (the last row and the page numbers do not go under the window's edge) — not while something is
            // being chosen or typed: the count may ask the page anew
            if (document.body.dataset.fitPage === "1" && !root.classList.contains("selecting")
                && !typing(document.activeElement)) {
              window.dispatchEvent(new Event("resize"));
            }
          }
        })
        .catch(() => {})
        .finally(() => {
          badgeAsking = false;
          if (!document.hidden) badgeTimer = setTimeout(badgeTick, 5000);
        });
    };
    badgeTimer = setTimeout(badgeTick, 5000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) badgeTick(); });
  }

  // (v5.44.121) a long video of the library (longer than «Видео длиннее», data-memory): played once — at its end
  // «Видео закончилось» over it, not round and round —, its place kept for «Продолжить с 12:34» and the bar on its
  // tile (/api/videos/card-progress; the window's full-size player keeps it itself)
  (() => {
    const held = document.querySelector("video.post-media[data-memory], .native-video[data-id][data-memory]");
    if (!held) return;
    const own = held.classList.contains("native-video");
    let last = { position: 0, duration: 0 };
    let sentAt = 0, sentPosition = -1, over = false;
    const send = (ended, leaving) => {
      if (!last.duration && !ended) return;
      if (!ended && Math.abs(last.position - sentPosition) < 1) return;
      sentPosition = last.position;
      sentAt = Date.now();
      fetch("/api/videos/card-progress", {
        method: "POST", credentials: "same-origin", keepalive: !!leaving, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: Number(held.dataset.id), position: last.position, duration: last.duration,
                               ended: !!ended }),
      }).catch(() => { /* the next moment says it */ });
    };
    let card = null;
    const endCard = (on) => {
      if (card) { card.remove(); card = null; }
      if (!on) return;
      card = document.createElement("div");
      card.className = "lv-end";
      card.setAttribute("role", "status");
      const words = document.createElement("p");
      words.textContent = "Видео закончилось";
      const again = document.createElement("button");
      again.type = "button";
      again.textContent = "Смотреть снова";
      again.addEventListener("click", () => {
        endCard(false);
        if (own && nativeVideo) nativeVideo.restart();
        else { held.currentTime = 0; held.play().catch(() => {}); }
      });
      card.append(words, again);
      if (own) held.querySelector(".nv-screen").append(card);
      else held.insertAdjacentElement("afterend", card);
    };
    const seen = (position, duration, playing, ended) => {
      last = { position: Number(position) || 0, duration: Number(duration) || last.duration };
      if (playing) {
        over = false;
        endCard(false);
        if (Date.now() - sentAt > 10000) send(false);
      } else if (!ended && last.position >= 1) send(false);  // paused (a place it did not reach just now): kept at once
      if (ended && !over) {
        over = true;
        last.position = last.duration;
        send(true);
        endCard(true);
      }
    };
    if (own) {
      held.addEventListener("lb-video-state", (event) => {
        const st = event.detail || {};
        seen(st.position, st.duration, st.playing, st.ended);
      });
      held.addEventListener("lb-video-full-left", (event) => {   // the full-size player kept the place itself
        const d = event.detail || {};
        last = { position: Number(d.position) || 0, duration: Number(d.duration) || last.duration };
        sentPosition = last.position;
        if (d.ended) endCard(true);
      });
    } else {
      held.loop = false;
      const from = Number(held.dataset.from) || 0;
      if (from > 1) {
        const jump = () => { if (held.duration && from < held.duration - 1) held.currentTime = from; };
        if (held.readyState >= 1) jump(); else held.addEventListener("loadedmetadata", jump, { once: true });
      }
      held.addEventListener("timeupdate", () => seen(held.currentTime, held.duration, !held.paused, false));
      held.addEventListener("pause", () => { if (!held.ended) seen(held.currentTime, held.duration, false, false); });
      held.addEventListener("ended", () => seen(held.duration, held.duration, false, true));
    }
    window.addEventListener("pagehide", () => { if (!over) send(false, true); });
  })();

  // (v5.44.211) A frame of an episode (a poster, a tile, a cover from a frame) still being made: the program answers
  // «ask again in 2 s» (videos.py ``_frame_or_wait``) — a grey square meanwhile, the same address asked again
  // (``try``), at most six times: the sixth answer is the frame or «нет кадра».  Slides ask their own (videos.js).
  (() => {
    const WAIT = "data:image/svg+xml," + encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="9" viewBox="0 0 16 9">' +
      '<rect width="16" height="9" fill="#8884"/></svg>');
    const DELAYS = [2000, 2500, 3500, 5000, 8000, 13000];
    const tries = new WeakMap();
    const ours = (url) => (url.pathname.startsWith("/videos/frame/") && !url.searchParams.has("n")) ||
                          url.pathname.startsWith("/videos/cover/");
    document.addEventListener("error", (event) => {
      const img = event.target;
      if (!(img instanceof HTMLImageElement) || !img.src || img.src.startsWith("data:")) return;
      let url;
      try { url = new URL(img.src, location.href); } catch (err) { return; }
      if (url.origin !== location.origin || !ours(url)) return;
      const done = Number(url.searchParams.get("try")) || 0;
      if (done >= DELAYS.length) return;
      url.searchParams.set("try", String(done + 1));
      const next = url.pathname + url.search;
      tries.set(img, next);
      img.src = WAIT;
      setTimeout(() => {
        if (img.isConnected && tries.get(img) === next && img.getAttribute("src") === WAIT) img.src = next;
      }, DELAYS[done]);
    }, true);
  })();

  // tools.js (the parser page, many cards at once) adds its buttons to the same dispatcher.
  window.LocalBooru = { actions, postJson, say, appRequest, inApp, nativeVideo, copyText, programBefore };
})();
