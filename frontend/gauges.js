/* CCTV gauge panel: feed registry, vision status, latest staff-gauge readings.
 * Readings arrive from the camera worker (Gemini Vision) in production; the QA
 * hook below posts synthetic ground truth only when simulation is enabled. */
(function (global) {
  "use strict";

  var state = { feeds: [], readings: [], overlay: {}, status: null, busy: false };

  function el(id) {
    return document.getElementById(id);
  }

  function online() {
    var kochi = global.__kochi || {};
    return (
      global.navigator.onLine !== false && kochi.mode !== "offline" && kochi.mode !== "squall"
    );
  }

  function setStatus(text, tone) {
    var node = el("camera-status");
    if (!node) {
      return;
    }
    node.textContent = text;
    if (tone) {
      node.setAttribute("data-tone", tone);
    } else {
      node.removeAttribute("data-tone");
    }
  }

  function render() {
    var list = el("camera-feeds");
    if (!list) {
      return;
    }
    list.textContent = "";
    var latest = {};
    state.readings.forEach(function (reading) {
      if (!latest[reading.node]) {
        latest[reading.node] = reading;
      }
    });
    state.feeds.forEach(function (feed) {
      var item = document.createElement("li");
      item.className = "camera-feed";
      var name = document.createElement("span");
      name.className = "camera-feed-name";
      name.textContent = feed.label;
      var value = document.createElement("span");
      value.className = "camera-feed-value";
      var reading = latest[feed.node];
      if (reading) {
        value.textContent =
          Number(reading.depth_cm).toFixed(0) + " CM · CONF " + Number(reading.confidence).toFixed(2);
        value.setAttribute("data-state", reading.depth_cm * 10 > 150 ? "hazard" : "read");
      } else {
        value.textContent = feed.stream_configured ? "AWAITING FRAME" : "NO STREAM URL";
        value.setAttribute("data-state", "empty");
      }
      item.appendChild(name);
      item.appendChild(value);
      list.appendChild(item);
    });
    var count = el("camera-count");
    if (count) {
      count.textContent = String(Object.keys(state.overlay || {}).length);
    }
  }

  function refresh() {
    if (!online()) {
      setStatus("CAMERA FEED OFFLINE · LAST GAUGE DEPTHS STILL ROUTE");
      return Promise.resolve(null);
    }
    return Promise.all([
      global.fetch("/api/v1/cameras/status", { headers: { Accept: "application/json" } }).then(function (r) {
        return r.json();
      }),
      global.fetch("/api/v1/cameras/readings", { headers: { Accept: "application/json" } }).then(function (r) {
        return r.json();
      }),
    ])
      .then(function (payloads) {
        if (payloads[0].offline) {
          setStatus("CAMERA FEED OFFLINE · LAST GAUGE DEPTHS STILL ROUTE");
          return null;
        }
        state.status = payloads[0];
        state.feeds = payloads[0].feeds || [];
        state.readings = payloads[1].readings || [];
        state.overlay = payloads[1].overlay_mm || {};
        render();
        if (!state.status.vision_configured) {
          setStatus("VISION KEY MISSING · QA GAUGE INGEST ONLY");
        } else if (!state.feeds.some(function (feed) { return feed.stream_configured; })) {
          setStatus("NO CAMERA STREAMS CONFIGURED · SET KOCHI_CAMERA_FEEDS");
        } else {
          setStatus("VISION READY · " + state.feeds.length + " FEEDS");
        }
        return payloads;
      })
      .catch(function () {
        setStatus("CAMERA FEED OFFLINE · LAST GAUGE DEPTHS STILL ROUTE", "hazard");
        return null;
      });
  }

  function ingest(payload) {
    if (!online()) {
      setStatus("GAUGE INGEST OFFLINE · QUEUED FOR THE NEXT SYNC", "hazard");
      return Promise.resolve(null);
    }
    return global
      .fetch("/api/v1/cameras/ingest", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(payload),
      })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, body: body };
        });
      })
      .then(function (result) {
        if (!result.ok || !result.body.accepted) {
          setStatus(
            "GAUGE REJECTED · " + String(result.body.detail || result.body.reason || "UNKNOWN").toUpperCase(),
            "hazard"
          );
          return result.body;
        }
        setStatus(
          "GAUGE READ · " + String(result.body.node).toUpperCase() + " " + result.body.depth_cm + " CM",
          result.body.depth_mm > 150 ? "hazard" : null
        );
        return refresh().then(function () {
          global.dispatchEvent(new CustomEvent("kochi:gauge-update", { detail: result.body }));
          return result.body;
        });
      })
      .catch(function () {
        setStatus("GAUGE INGEST FAILED · QUEUED BY VISION WORKER LATER", "hazard");
        return null;
      });
  }

  function scan() {
    if (state.busy) {
      return Promise.resolve(null);
    }
    if (!online()) {
      setStatus("SCAN OFFLINE · CAMERA WORKER RESUMES ON RECONNECT", "hazard");
      return Promise.resolve(null);
    }
    state.busy = true;
    setStatus("SCANNING CAMERA SNAPSHOTS…");
    return global
      .fetch("/api/v1/cameras/scan", { method: "POST", headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.json();
      })
      .then(function (report) {
        setStatus(
          "SCAN · " + report.accepted + " ACCEPTED / " + (report.feeds || 0) + " FEEDS",
          report.accepted ? "hazard" : null
        );
        return refresh().then(function () {
          return report;
        });
      })
      .catch(function () {
        setStatus("SCAN FAILED · VISION KEY OR FEED URLS MISSING", "hazard");
        return null;
      })
      .finally(function () {
        state.busy = false;
      });
  }

  function bind() {
    var scanButton = el("camera-scan");
    if (scanButton) {
      scanButton.addEventListener("click", function () {
        scan();
      });
    }
    var refreshButton = el("camera-refresh");
    if (refreshButton) {
      refreshButton.addEventListener("click", function () {
        refresh();
      });
    }
    refresh();
  }

  global.__kochiGauges = {
    state: state,
    refresh: refresh,
    ingest: ingest,
    scan: scan,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
