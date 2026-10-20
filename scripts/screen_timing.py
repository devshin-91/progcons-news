"""Browser diagnostics for a fresh server completion marker, without recording payloads."""
from __future__ import annotations

import json
import time

OBSERVER = r"""(() => {
  const seen = new Set();
  window.__progconsScreen = {latest: null};
  const observe = () => {
    for (const node of document.querySelectorAll('[data-progcons-render]')) {
      const id = node.getAttribute('data-progcons-render');
      if (!/^[a-f0-9]{32}$/.test(id || '') || seen.has(id)) continue;
      seen.add(id);
      window.__progconsScreen.latest = {
        render_id: id, run_id: node.getAttribute('data-progcons-run'),
        outcome: node.getAttribute('data-progcons-outcome'),
        navigation_mode: node.getAttribute('data-progcons-navigation'),
        menu: node.getAttribute('data-progcons-menu'),
        topic: node.getAttribute('data-progcons-topic'),
        date: node.getAttribute('data-progcons-date'),
        slot: node.getAttribute('data-progcons-slot'), theme: node.getAttribute('data-progcons-theme'),
        observed_ms: performance.now(), time_origin_ms: performance.timeOrigin
      };
    }
  };
  new MutationObserver(observe).observe(document, {subtree:true, childList:true, attributes:true});
  observe();
})();"""

FRESH = r"""arg => {
  const s = window.__progconsScreen && window.__progconsScreen.latest;
  const q = new URL(location.href).searchParams;
  return s && s.render_id !== arg.previous && s.run_id === arg.run &&
    s.menu === (q.get('menu') || 'top') && s.topic === (q.get('topic') || '') &&
    (!q.get('date') || s.date === q.get('date'));
}"""

SNAPSHOT = r"""() => {
  const n = performance.getEntriesByType('navigation').at(-1);
  return {marker: window.__progconsScreen ? window.__progconsScreen.latest : null,
    time_origin_ms: performance.timeOrigin,
    navigation: n ? {dns_ms:n.domainLookupEnd-n.domainLookupStart,
      connect_ms:n.connectEnd-n.connectStart,
      ttfb_ms:n.responseStart-n.requestStart,
      response_ms:n.responseEnd-n.responseStart,
      dom_content_loaded_ms:n.domContentLoadedEventEnd,
      load_event_ms:n.loadEventEnd, type:n.type} : null};
}"""


class BrowserTiming:
    def __init__(self, path, run_label, expected_navigation=None):
        self.handle = path.open("x", encoding="utf-8")
        self.run_label = run_label
        self.expected_navigation = expected_navigation
        self.metrics = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    async def install(self, context, page):
        await context.add_init_script(OBSERVER)
        counts = self.metrics[page] = [0, 0, 0]

        def frame(payload):
            counts[1] += 1
            counts[2] += len(payload if isinstance(payload, bytes) else payload.encode("utf-8"))

        def socket_opened(socket):
            counts[0] += 1
            socket.on("framereceived", frame)

        page.on("websocket", socket_opened)

    async def begin(self, page):
        snapshot = await page.evaluate(SNAPSHOT)
        return snapshot, tuple(self.metrics[page])

    def failure(self, *, stamp, visit, action, began, status, url):
        row = {"timestamp_utc": stamp, "visit": visit, "action": action,
               "run_id": self.run_label, "url": url, "status": status,
               "render_id": None, "diagnostic_action_ms": round((time.perf_counter() - began) * 1000, 4)}
        self.handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.handle.flush()

    async def finish(self, page, before, *, stamp, visit, action, began, operation_end, status):
        previous, counters = before
        error = None
        snapshot = {}
        marker_wait_start = time.perf_counter()
        try:
            if status == "ok":
                await page.wait_for_function(FRESH, arg={
                    "previous": (previous.get("marker") or {}).get("render_id"),
                    "run": self.run_label}, polling="raf")
            snapshot = await page.evaluate(SNAPSHOT)
            marker = snapshot.get("marker")
            if status == "ok" and (not marker or marker.get("outcome") != "ok"):
                raise RuntimeError("screen-render-not-successful")
            if status == "ok" and self.expected_navigation:
                if marker.get("navigation_mode") != self.expected_navigation:
                    raise RuntimeError("wrong-server-navigation-mode")
                if action in {"menu", "detail"}:
                    new_document = snapshot.get("time_origin_ms") != previous.get("time_origin_ms")
                    new_socket = self.metrics[page][0] - counters[0]
                    if self.expected_navigation == "session" and (new_document or new_socket):
                        raise RuntimeError("navigation-did-not-reuse-session")
                    if self.expected_navigation == "links" and (not new_document or new_socket < 1):
                        raise RuntimeError("link-control-did-not-reconnect")
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            now = time.perf_counter()
            current = self.metrics[page]
            marker = snapshot.get("marker") or {}
            navigation = snapshot.get("navigation") if (
                snapshot.get("time_origin_ms") != previous.get("time_origin_ms")) else None
            row = {"timestamp_utc": stamp, "visit": visit, "action": action,
                   "run_id": self.run_label, "url": page.url,
                   "status": error or status, "render_id": marker.get("render_id"),
                   "server_outcome": marker.get("outcome"),
                   "navigation_mode": marker.get("navigation_mode"),
                   "document_changed": snapshot.get("time_origin_ms") != previous.get("time_origin_ms")
                                       if snapshot else None,
                   "operation_ms": round((operation_end - began) * 1000, 4),
                   "completion_check_ms": round((now - marker_wait_start) * 1000, 4),
                   "diagnostic_action_ms": round((now - began) * 1000, 4),
                   "marker_observed_since_navigation_ms": marker.get("observed_ms"),
                   "navigation": navigation,
                   # Per-page payload counts include all frames inside this action window.
                   "page_ws_window": dict(zip(("opened", "frames_received", "payload_bytes"),
                                                    (a - b for a, b in zip(current, counters))))}
            self.handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.handle.flush()

    def close(self):
        self.handle.close()
