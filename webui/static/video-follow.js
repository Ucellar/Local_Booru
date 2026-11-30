(function () {
  "use strict";

  function videoFollow(found, find, quality, merge) {
    const box = document.createElement("details");
    box.className = "video-follow";
    let state = found.follow || {};
    box.hidden = !(state.active || state.complete || (state.groups && state.groups.length));
    if (box.hidden) return box;
    const heading = document.createElement("summary");
    const choices = document.createElement("div");
    choices.className = "video-follow-voices";
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Сохранить выбор";
    const stop = document.createElement("button");
    stop.type = "button";
    stop.textContent = "Перестать следить";
    const status = document.createElement("span");
    status.setAttribute("role", "status");
    const voices = [...new Set([...state.groups, ...(state.selected || [])])];
    const picks = voices.map((voice) => {
      const label = document.createElement("label");
      const tick = document.createElement("input");
      tick.type = "checkbox";
      tick.value = voice;
      label.append(tick, " " + voice + (state.groups.includes(voice) ? "" : " (временно недоступна)"));
      choices.append(label);
      return tick;
    });
    const paint = () => {
      heading.textContent = state.complete ? "Все серии выбранных озвучек скачаны"
        : state.active ? "Слежение за новыми сериями включено" : "Следить за новыми сериями";
      picks.forEach((tick) => { tick.checked = (state.selected || []).includes(tick.value); });
      stop.hidden = !(state.active || state.complete);
      save.disabled = !picks.some((tick) => tick.checked);
    };
    const info = document.createElement("p");
    info.textContent = "Программа проверяет этот релиз раз в сутки, когда компьютер свободен, и докачивает недостающие серии выбранных озвучек. Качество и сборку озвучек берёт из текущих настроек скачивания.";
    const change = async (voices) => {
      save.disabled = true;
      stop.disabled = true;
      try {
        const reply = await window.LocalBooru.postJson("/api/videos/follow", { find, voices, quality: quality(), merge: merge() });
        state = found.follow = reply.follow;
        paint();
        status.textContent = voices.length ? "Выбор сохранён" : "Слежение выключено";
      } catch (err) {
        status.textContent = err.message;
        save.disabled = !picks.some((tick) => tick.checked);
      } finally {
        stop.disabled = false;
      }
    };
    choices.addEventListener("change", () => { save.disabled = !picks.some((tick) => tick.checked); });
    save.addEventListener("click", () => change(picks.filter((tick) => tick.checked).map((tick) => tick.value)));
    stop.addEventListener("click", () => change([]));
    box.append(heading, info, choices, save, stop, status);
    paint();
    return box;
  }

  window.LocalBooru.videoFollow = videoFollow;
})();
