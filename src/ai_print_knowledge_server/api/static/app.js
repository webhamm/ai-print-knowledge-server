// AI Print Knowledge Server portal script. No third-party code.
//
// 1. Polling: an element with hx-get="/url" and hx-trigger="every Ns" is refreshed
//    from that URL every N seconds. hx-swap="outerHTML" (the default) replaces the
//    element, "innerHTML" replaces its contents. With hx-select="css", that element
//    is taken out of the fetched page and replaces the same element on this page.
//    Polling stops when the replacement no longer carries hx-get.
// 2. Times: <time datetime="..."> is shown in the reader's own time zone.
// 3. Forms with data-confirm ask before they are sent.
(function () {
  "use strict";

  var timers = new WeakMap();

  function seconds(trigger) {
    var m = /every\s+(\d+(?:\.\d+)?)\s*(ms|s|m)?/.exec(trigger || "");
    if (!m) return 0;
    var n = parseFloat(m[1]);
    if (m[2] === "ms") return n / 1000;
    if (m[2] === "m") return n * 60;
    return n;
  }

  function localTimes(root) {
    root.querySelectorAll("time[datetime]").forEach(function (el) {
      var d = new Date(el.getAttribute("datetime"));
      if (isNaN(d.getTime())) return;
      el.textContent = d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
      el.title = el.getAttribute("datetime");
    });
  }

  function refresh(el) {
    if (!el.isConnected) return;
    if (document.hidden) { schedule(el); return; }
    fetch(el.getAttribute("hx-get"), { headers: { "HX-Request": "true" }, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.text(); })
      .then(function (html) {
        if (!el.isConnected) return;
        var select = el.getAttribute("hx-select");
        if (select) {
          var fetched = new DOMParser().parseFromString(html, "text/html").querySelector(select);
          var current = document.querySelector(select);
          if (fetched && current) { current.replaceWith(fetched); start(fetched); }
          return;
        }
        if ((el.getAttribute("hx-swap") || "outerHTML") === "innerHTML") {
          el.innerHTML = html;
          start(el);
          schedule(el);
          return;
        }
        var box = document.createElement("template");
        box.innerHTML = html.trim();
        var fresh = Array.prototype.slice.call(box.content.children);
        el.replaceWith(box.content);
        fresh.forEach(start);
      })
      .catch(function () { schedule(el); });
  }

  function schedule(el) {
    var wait = seconds(el.getAttribute("hx-trigger"));
    if (!wait || !el.getAttribute("hx-get")) return;
    clearTimeout(timers.get(el));
    timers.set(el, setTimeout(function () { refresh(el); }, wait * 1000));
  }

  function start(root) {
    if (root.nodeType !== 1 && root.nodeType !== 9) return;
    localTimes(root);
    if (root.nodeType === 1 && root.hasAttribute("hx-get")) schedule(root);
    root.querySelectorAll("[hx-get][hx-trigger]").forEach(schedule);
  }

  document.addEventListener("submit", function (event) {
    var message = event.target.getAttribute && event.target.getAttribute("data-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { start(document); });
  } else {
    start(document);
  }
})();
