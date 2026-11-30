/* (v5.44.69) The phone's service worker (served as /m/sw.js: its scope is the phone's pages, webui/pages/phone.py).
   A page of the phone that cannot be had — the computer is off or asleep, the program is not running, Tailscale
   cannot reach it (its 502 / 504), (v5.44.71) the owner's server cannot (its 502 / 503 / 504) — is answered with the
   page «Компьютер не отвечает» kept here.
   (v5.44.234) «Взять с собой» (static/phone-take.js): the chapters the person took are in the box TAKE — their
   reader's pages, pictures, styles and scripts.  A reader's page that cannot be had is answered from it (whatever
   place its address names); a chapter's picture kept there is given without asking the computer; a style or a
   script — the computer's, the kept one when it does not answer.  «С собой» (/m/taken) is kept here like the
   page «Компьютер не отвечает»: it is how the taken chapters are found without the computer.
   Videos and the program's other answers are never touched: they go to the computer as they are. */
"use strict";

const KEEP = "lb-phone-v3";
const TAKE = "lb-phone-take-v1";                 // never dropped by a new version of this file: the person's chapters
const DOWN = [502, 503, 504];
const OFFLINE = "/m/offline";
const TAKEN = "/m/taken";
const ASSETS = ["/static/phone.css", "/static/phone.js", "/static/phone-take.js"];   // those two pages' look and words
const READER = /^\/m\/(?:manhwa|manga)\/r\/[0-9a-f]{12}$/;
const PICTURE = /^\/(?:manhwa|manga)\/(?:page|thumb)\//;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(KEEP)
    .then((box) => box.addAll([OFFLINE, TAKEN, ...ASSETS]))
    .then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys()
    .then((names) => Promise.all(names.filter((name) => name !== KEEP && name !== TAKE)
      .map((name) => caches.delete(name))))
    .then(() => self.clients.claim()));
});

// what is kept for a page that cannot be had: a taken chapter's reader, «С собой», else «Компьютер не отвечает»
function kept(address) {
  if (READER.test(address.pathname)) {
    return caches.open(TAKE).then((box) => box.match(address.pathname))
      .then((page) => page || caches.match(OFFLINE));
  }
  return caches.match(address.pathname === TAKEN ? TAKEN : OFFLINE);
}

self.addEventListener("fetch", (event) => {
  const address = new URL(event.request.url);
  if (address.origin !== self.location.origin || event.request.method !== "GET") return;
  if (event.request.mode !== "navigate") {
    if (PICTURE.test(address.pathname)) {            // a taken chapter's picture: from the phone
      event.respondWith(caches.open(TAKE).then((box) => box.match(address.pathname + address.search))
        .then((picture) => picture || fetch(event.request)));
    } else if (address.pathname.startsWith("/static/")) {
      event.respondWith(fetch(event.request).catch(() => caches.match(address.pathname + address.search)
        .then((file) => file || caches.match(address.pathname)).then((file) => file || Response.error())));
    }
    return;
  }
  event.respondWith(fetch(event.request)
    .then((answer) => (DOWN.includes(answer.status) ? kept(address).then((page) => page || answer) : answer))
    .catch(() => kept(address).then((page) => page || Response.error())));
});
