// Local Booru — «Мой список» (v5.44.232, webui/pages/mylist.py): the box of a title's page («Не в списке», «В планах»,
// «Читаю» / «Смотрю», «Прочитано» / «Просмотрено», «Брошено») and the same choice under a tile of the page «Мой
// список».  A choice — POST /api/mylist at once; the page of a title sends what it shows with it (the name, the other
// names, whether it is hentai, a small copy of the cover — the covers of «Лента» live until the program closes).
// The page's own script says when the title has come from its site: LocalBooru.myList.ready(hentai) — the box is
// hidden until then (a title the mode hides or the site refuses is never offered); the phone's pages — the same.
(() => {
  "use strict";
  const LB = window.LocalBooru;
  if (!LB) return;
  const COVER_WIDTH = 240;

  function textOf(selector) {
    const node = selector ? document.querySelector(selector) : null;
    return node && !node.hidden ? (node.textContent || "").trim() : "";
  }

  // the picture the page shows as its cover, small: the program's own address (drawn on a canvas, read back)
  function coverOf(box) {
    const selector = box.dataset.mlCoverFrom;
    const img = selector ? document.querySelector(selector) : null;
    if (!img || !img.complete || !img.naturalWidth) return "";
    try {
      const scale = Math.min(1, COVER_WIDTH / img.naturalWidth);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL("image/jpeg", 0.85);
    } catch (_) {
      return "";                               // a picture the canvas may not read: the line without a cover
    }
  }

  function setup(box) {
    if (box.dataset.mlSet) return;
    const select = box.querySelector("[data-ml-state]");
    if (!select) return;
    box.dataset.mlSet = "1";
    const said = box.querySelector("[data-ml-said]");
    const listed = "mlListed" in box.dataset;          // a tile of the page «Мой список»: the line is there already
    let before = select.value;
    box.classList.toggle("ml-on", !!before);
    select.addEventListener("change", async () => {
      const body = { url: box.dataset.mlUrl, kind: box.dataset.mlKind, state: select.value };
      if (!listed && select.value) {
        body.name = textOf(box.dataset.mlNameFrom);
        const alt = textOf(box.dataset.mlAltFrom);
        if (alt) body.alt = alt.split(" · ").map((x) => x.trim()).filter(Boolean).slice(0, 10);
        if (box.dataset.mlHentai) body.hentai = box.dataset.mlHentai === "1";
        body.cover = coverOf(box);
      }
      select.disabled = true;
      try {
        await LB.postJson("/api/mylist", body);
        before = select.value;
        box.classList.toggle("ml-on", !!before);
        if (said) said.textContent = before ? "Записано" : "Убрано из списка";
        if (listed) box.classList.toggle("ml-gone", !before);
      } catch (error) {
        select.value = before;
        if (said) said.textContent = (error && error.message) || "Не записалось";
      } finally {
        select.disabled = false;
      }
    });
  }

  function boxes() {
    return document.querySelectorAll("[data-ml]");
  }

  boxes().forEach(setup);
  LB.myList = {
    // the title is there (its page's script): the box is shown; ``hentai`` — what the site says of it, when known
    ready(hentai) {
      boxes().forEach((box) => {
        if ("mlListed" in box.dataset) return;
        if (hentai === true || hentai === false) box.dataset.mlHentai = hentai ? "1" : "0";
        box.hidden = false;
        setup(box);
      });
    },
    // the title is not shown after all (the mode, the site's refusal)
    hide() {
      boxes().forEach((box) => { if (!("mlListed" in box.dataset)) box.hidden = true; });
    },
  };
})();
