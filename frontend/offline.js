/* Online/offline detection, snapshot cache and resynchronisation. */
(function (global) {
  "use strict";

  var state = {
    mode: "online",
    snapshot: null,
    registration: null,
  };

  function loadSnapshot() {
    if (state.snapshot) {
      return Promise.resolve(state.snapshot);
    }
    return global.KochiDB.readSnapshot().then(function (cached) {
      if (cached) {
        state.snapshot = cached;
        return cached;
      }
      return fetch("/api/v1/chart/snapshot", {
        headers: { Accept: "application/json" },
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("snapshot HTTP " + response.status);
          }
          return response.json();
        })
        .then(function (payload) {
          return global.KochiDB.storeSnapshot(payload);
        })
        .then(function (snapshot) {
          state.snapshot = snapshot;
          return snapshot;
        })
        .catch(function () {
          return null;
        });
    });
  }

  function detectMode() {
    if (global.navigator && global.navigator.onLine === false) {
      return Promise.resolve("offline");
    }
    var connection =
      (global.navigator && (global.navigator.connection || global.navigator.mozConnection)) || {};
    if (connection.saveData) {
      return Promise.resolve("squall");
    }
    var effective = String(connection.effectiveType || "");
    if (effective === "slow-2g" || effective === "2g" || effective === "3g") {
      return Promise.resolve("squall");
    }

    // Probe from the worker when it controls the page: a radio dropping mid-probe
    // must not surface as a failed resource in the page console.
    if (global.navigator.serviceWorker && global.navigator.serviceWorker.controller) {
      return postToWorker({ type: "PROBE_HEALTH" }, 4500).then(function (reply) {
        if (global.navigator && global.navigator.onLine === false) {
          return "offline";
        }
        if (!reply || !reply.ok) {
          return "squall";
        }
        return reply.ms > 2500 ? "squall" : "online";
      });
    }

    var started = (global.performance || Date).now();
    var controller =
      typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = controller
      ? setTimeout(function () {
          controller.abort();
        }, 3500)
      : null;

    return fetch("/health?probe=" + Date.now(), {
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal: controller ? controller.signal : undefined,
    })
      .then(function (response) {
        if (timer) {
          clearTimeout(timer);
        }
        var elapsed = (global.performance || Date).now() - started;
        if (!response.ok) {
          return global.navigator.onLine === false ? "offline" : "squall";
        }
        // The worker answers /health itself when the radio is down; that 200
        // must not be mistaken for a live link.
        if (global.navigator && global.navigator.onLine === false) {
          return "offline";
        }
        return elapsed > 1200 ? "squall" : "online";
      })
      .catch(function () {
        if (timer) {
          clearTimeout(timer);
        }
        return global.navigator && global.navigator.onLine === false ? "offline" : "squall";
      });
  }

  function register() {
    if (!("serviceWorker" in global.navigator)) {
      return Promise.resolve(null);
    }
    return global.navigator.serviceWorker
      .register("/sw.js", { scope: "/" })
      .then(function (registration) {
        state.registration = registration;
        return global.navigator.serviceWorker.ready;
      })
      .then(function (registration) {
        state.registration = registration;
        return registration;
      })
      .catch(function () {
        return null;
      });
  }

  function postToWorker(message, timeoutMs) {
    return new Promise(function (resolve) {
      if (!global.navigator.serviceWorker || !global.navigator.serviceWorker.controller) {
        resolve(null);
        return;
      }
      var channel = new MessageChannel();
      var settled = false;
      var timer = setTimeout(function () {
        if (!settled) {
          settled = true;
          resolve(null);
        }
      }, timeoutMs || 6000);
      channel.port1.onmessage = function (event) {
        if (settled) {
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(event.data || null);
      };
      global.navigator.serviceWorker.controller.postMessage(message, [channel.port2]);
    });
  }

  function syncNow() {
    return postToWorker({ type: "SYNC_NOW" }, 15000).then(function (reply) {
      if (reply && reply.snapshot) {
        state.snapshot = reply.snapshot;
      }
      return state.snapshot;
    });
  }

  function purgeStale() {
    return postToWorker({ type: "PURGE_STALE" }, 4000);
  }

  function cacheInfo() {
    return postToWorker({ type: "CACHE_INFO" }, 4000);
  }

  // Key by vehicle as well: the same corridor has different safe paths at
  // 150 mm and 550 mm wading limits.
  function matrixScope(origin, vehicle) {
    return origin + "|" + (vehicle || "any");
  }

  function rememberMatrix(origin, destination, matrix, vehicle) {
    var snapshotAt = matrix && matrix.properties ? matrix.properties.generated_at : null;
    if (!snapshotAt) {
      return Promise.resolve();
    }
    return global.KochiDB.putMatrix(
      matrixScope(origin, vehicle),
      destination,
      snapshotAt,
      matrix
    );
  }

  global.KochiOffline = {
    state: state,
    loadSnapshot: loadSnapshot,
    detectMode: detectMode,
    register: register,
    syncNow: syncNow,
    purgeStale: purgeStale,
    cacheInfo: cacheInfo,
    matrixScope: matrixScope,
    rememberMatrix: rememberMatrix,
  };

  if ("serviceWorker" in global.navigator) {
    global.navigator.serviceWorker.addEventListener("message", function (event) {
      var data = event.data || {};
      if (data.type === "KOCHI_SYNCED" && data.snapshot) {
        state.snapshot = data.snapshot;
        global.dispatchEvent(
          new CustomEvent("kochi:synced", { detail: data.snapshot })
        );
      }
    });
  }
})(window);
