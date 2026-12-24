"""In-page DOM-settle probe and popup-target detection for browser tools.

These are plain JavaScript source strings with no Playwright import. A tiny
tracker is installed before page scripts run (``context.add_init_script``)
and observes mutations plus in-flight fetch/XHR requests. ``SETTLE_WAIT_JS``
waits until the DOM has been quiet for a short window (or a hard deadline),
replacing fixed post-action sleeps. ``POPUP_TARGET_JS`` checks whether the
clicked element is likely to open a new tab/window.
"""

from __future__ import annotations

__all__ = [
    "POPUP_TARGET_JS",
    "SETTLE_INSTALL_JS",
    "SETTLE_MAX_MS",
    "SETTLE_QUIET_MS",
    "SETTLE_WAIT_JS",
]

# Backend defaults (milliseconds): resolve after the DOM has been quiet for
# ``SETTLE_QUIET_MS``; never wait longer than ``SETTLE_MAX_MS`` for noisy pages.
SETTLE_QUIET_MS = 60.0
SETTLE_MAX_MS = 300.0

SETTLE_INSTALL_JS = r"""(() => {
  if (window.__onhSettle) return true;
  const state = { lastMutation: performance.now(), inflight: 0 };
  try {
    const observer = new MutationObserver(() => {
      state.lastMutation = performance.now();
    });
    observer.observe(document, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: [
        "class", "hidden", "open", "disabled", "checked", "selected",
        "value", "aria-hidden", "aria-expanded", "aria-selected"
      ]
    });
    state.observer = observer;
  } catch (_) {}
  try {
    const originalFetch = window.fetch;
    if (typeof originalFetch === "function" && !originalFetch.__onhWrapped) {
      const wrapped = function (...args) {
        state.inflight += 1;
        let promise;
        try {
          promise = originalFetch.apply(this, args);
        } catch (error) {
          state.inflight = Math.max(0, state.inflight - 1);
          throw error;
        }
        const finish = () => {
          state.inflight = Math.max(0, state.inflight - 1);
          state.lastMutation = performance.now();
        };
        try {
          Promise.resolve(promise).then(finish, finish);
        } catch (_) {
          finish();
        }
        return promise;
      };
      wrapped.__onhWrapped = true;
      window.fetch = wrapped;
    }
  } catch (_) {}
  try {
    const proto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (proto && !proto.__onhSendWrapped) {
      const originalSend = proto.send;
      proto.send = function (...args) {
        state.inflight += 1;
        let finished = false;
        const finish = () => {
          if (finished) return;
          finished = true;
          state.inflight = Math.max(0, state.inflight - 1);
          state.lastMutation = performance.now();
        };
        try {
          this.addEventListener("loadend", finish, { once: true });
          this.addEventListener("error", finish, { once: true });
          this.addEventListener("abort", finish, { once: true });
        } catch (_) {}
        try {
          const result = originalSend.apply(this, args);
          if (this.readyState === 4) finish();
          return result;
        } catch (error) {
          finish();
          throw error;
        }
      };
      proto.__onhSendWrapped = true;
    }
  } catch (_) {}
  window.__onhSettle = state;
  return true;
})()"""

SETTLE_WAIT_JS = r"""async (options) => {
  const opts = options || {};
  const state = window.__onhSettle;
  if (!state) return { __onh_settle: false };
  const quietMs = Math.max(0, Number(opts.quietMs) || 0);
  const maxMs = Math.max(1, Number(opts.maxMs) || 300);
  const start = performance.now();
  const deadline = start + maxMs;
  while (true) {
    const now = performance.now();
    const ready = document.readyState !== "loading";
    const quietFor = now - Math.max(state.lastMutation, start);
    if (ready && quietFor >= quietMs && state.inflight === 0) {
      return {
        __onh_settle: true,
        settled: true,
        waitedMs: Math.round(now - start),
        mutated: state.lastMutation > start,
        loading: false
      };
    }
    if (now >= deadline) {
      return {
        __onh_settle: true,
        settled: false,
        waitedMs: Math.round(now - start),
        mutated: state.lastMutation > start,
        inflight: state.inflight,
        loading: document.readyState === "loading"
      };
    }
    await new Promise((resolve) => setTimeout(resolve, 16));
  }
}"""

POPUP_TARGET_JS = r"""(el) => {
  try {
    if (!el || !el.closest) return false;
    const check = (node) => {
      if (!node) return false;
      const target = (node.getAttribute("target") || "").trim().toLowerCase();
      return Boolean(target) && !["_self", "_top", "_parent"].includes(target);
    };
    if (check(el.closest("a[target]"))) return true;
    if (check(el.closest("form[target]"))) return true;
  } catch (_) {}
  return false;
}"""
