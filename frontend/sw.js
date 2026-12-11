/* Kochi Maritime Commute Forecaster - offline shell + snapshot cache. */
importScripts("/offline-db.js");

var VERSION = "kochi-v1.7.0";
var SHELL = "kochi-shell-" + VERSION;
var DATA = "kochi-data-" + VERSION;
var SNAPSHOT_URL = "/api/v1/chart/snapshot";
// Optional telemetry the shell can run without; an offline reload must not log
// a failed resource for these panels.
var OFFLINE_TELEMETRY = {
  "/api/v1/cameras/status": { offline: true, feeds: [], vision_configured: false, overlay_mm: {} },
  "/api/v1/cameras/readings": { offline: true, readings: [], overlay_mm: {} },
  "/api/v1/twin/forecast": { offline: true, frames: [], vectors_total: 0 },
  "/api/v1/diagnostics": { offline: true, gemini: null, vision: null, voice: null, sonar: null, demo: null },
  "/api/v1/demo/script": { offline: true, steps: [], duration_ms: 90000 },
  "/api/v1/hazards/clusters": { offline: true, confirmed: 0, clusters: [] },
};
// Readout panels the shell paints from the cached snapshot when a radio drop
// races an in-flight refresh; a 4xx/5xx here would log a console error.
var OFFLINE_READING_SECTIONS = {
  "/api/v1/tide/live": "tide",
  "/api/v1/rainfall/now": "rainfall",
};
var PRECACHE = [
  "/",
  "/index.html",
  "/styles.css",
  "/engine.js",
  "/offline-db.js",
  "/offline.js",
  "/voice.js",
  "/acoustic.js",
  "/mesh.js",
  "/gauges.js",
  "/sonar.js",
  "/components/DigitalTwinTimeline.js",
  "/app.js",
  "/diagnostics.js",
  "/demo.js",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/vendor/leaflet.css",
];

function jsonResponse(payload, status) {
  return new Response(JSON.stringify(payload), {
    status: status || 200,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

function timeoutFetch(request, ms) {
  var controller = new AbortController();
  var timer = setTimeout(function () {
    controller.abort();
  }, ms);
  return fetch(request, { signal: controller.signal }).finally(function () {
    clearTimeout(timer);
  });
}

function broadcast(message) {
  return self.clients
    .matchAll({ includeUncontrolled: true, type: "window" })
    .then(function (clients) {
      clients.forEach(function (client) {
        client.postMessage(message);
      });
    });
}

async function fetchAndStoreSnapshot() {
  var response = await timeoutFetch(
    new Request(SNAPSHOT_URL + "?sync=" + Date.now(), {
      cache: "no-store",
      headers: { Accept: "application/json" },
    }),
    8000
  );
  if (!response.ok) {
    throw new Error("snapshot HTTP " + response.status);
  }
  var payload = await response.clone().json();
  var cache = await caches.open(DATA);
  await cache.put(SNAPSHOT_URL, new Response(JSON.stringify(payload), {
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Kochi-Cached-At": new Date().toISOString(),
    },
  }));
  return KochiDB.storeSnapshot(payload);
}

async function cachedSnapshotPayload() {
  var cached = await caches.match(SNAPSHOT_URL);
  if (cached) {
    try {
      return await cached.json();
    } catch (error) {
      /* fall through to the IndexedDB copy */
    }
  }
  return KochiDB.readSnapshot();
}

async function cachedSnapshotResponse() {
  var cached = await caches.match(SNAPSHOT_URL);
  if (cached) {
    return cached;
  }
  var stored = await KochiDB.readSnapshot();
  if (stored) {
    return jsonResponse(stored);
  }
  return jsonResponse({ detail: "offline snapshot unavailable" }, 503);
}

async function snapshotStrategy(request, event) {
  try {
    var response = await timeoutFetch(request, 4000);
    if (!response.ok) {
      throw new Error("snapshot HTTP " + response.status);
    }
    var payload = await response.json();
    var cache = await caches.open(DATA);
    var persist = cache
      .put(
        SNAPSHOT_URL,
        new Response(JSON.stringify(payload), {
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "X-Kochi-Cached-At": new Date().toISOString(),
          },
        })
      )
      .then(function () {
        return KochiDB.storeSnapshot(payload);
      })
      .then(function (snapshot) {
        broadcast({ type: "KOCHI_SYNCED", snapshot: snapshot });
      })
      .catch(function () {});
    if (event) {
      event.waitUntil(persist);
    } else {
      await persist;
    }
    return jsonResponse(payload);
  } catch (error) {
    return cachedSnapshotResponse();
  }
}

async function networkFirst(request, timeoutMs) {
  var cache = await caches.open(DATA);
  var path = new URL(request.url).pathname;
  // Matrices and schedules are scenario-specific; never serve a stale API
  // response. The snapshot has its own versioned cache strategy above.
  var cacheable = path !== "/health" && path.indexOf("/api/") !== 0;
  try {
    var response = await timeoutFetch(request, timeoutMs || 3000);
    if (response && response.ok && cacheable) {
      cache.put(request, response.clone());
    }
    return response;
  } catch (error) {
    var hit = await cache.match(request);
    if (hit) {
      return hit;
    }
    hit = await caches.match(request);
    if (hit) {
      return hit;
    }
    if (request.mode === "navigate") {
      hit = await caches.match("/index.html");
      if (hit) {
        return hit;
      }
    }
    if (path === "/health") {
      return jsonResponse({ status: "offline", mode: "squall" });
    }
    if (OFFLINE_TELEMETRY[path]) {
      return jsonResponse(OFFLINE_TELEMETRY[path]);
    }
    var section = OFFLINE_READING_SECTIONS[path];
    if (section) {
      var snapshot = await cachedSnapshotPayload();
      var reading = snapshot && snapshot[section] ? snapshot[section] : {};
      return jsonResponse(
        Object.assign({}, reading, { offline: true, degraded: true })
      );
    }
    return jsonResponse({ detail: "offline and not cached" }, 503);
  }
}

async function staleWhileRevalidate(request) {
  var cache = await caches.open(SHELL);
  var cached = await cache.match(request);
  var network = fetch(request)
    .then(function (response) {
      if (response && response.ok) {
        cache.put(request, response.clone());
      }
      return response;
    })
    .catch(function () {
      return cached;
    });
  return cached || network;
}

async function probeHealth() {
  var started = Date.now();
  try {
    var response = await timeoutFetch(
      new Request("/health?probe=" + Date.now(), {
        cache: "no-store",
        headers: { Accept: "application/json" },
      }),
      3000
    );
    return { type: "PROBE", ok: response.ok, ms: Date.now() - started };
  } catch (error) {
    return { type: "PROBE", ok: false, ms: Date.now() - started };
  }
}

async function deleteStale() {
  var keys = await caches.keys();
  var keep = [SHELL, DATA];
  await Promise.all(
    keys.map(function (name) {
      return keep.indexOf(name) === -1 ? caches.delete(name) : Promise.resolve(false);
    })
  );
  return caches.keys();
}

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches
      .open(SHELL)
      .then(function (cache) {
        return cache.addAll(PRECACHE);
      })
      .then(function () {
        // Seed the tide/graph snapshot during install so the very first
        // offline reload never depends on a page-triggered fetch.
        return fetchAndStoreSnapshot().catch(function () {});
      })
      .then(function () {
        return self.skipWaiting();
      })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    deleteStale()
      .then(function () {
        return self.clients.claim();
      })
  );
});

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") {
    return;
  }
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(networkFirst(request, 2500));
    return;
  }
  if (url.pathname === SNAPSHOT_URL) {
    event.respondWith(snapshotStrategy(request, event));
    return;
  }
  if (url.pathname.indexOf("/api/") === 0) {
    event.respondWith(networkFirst(request, 8000));
    return;
  }
  event.respondWith(staleWhileRevalidate(request));
});

self.addEventListener("message", function (event) {
  var data = event.data || {};
  var port = event.ports && event.ports[0];
  if (data.type === "SYNC_NOW") {
    event.waitUntil(
      fetchAndStoreSnapshot()
        .then(function (snapshot) {
          broadcast({ type: "KOCHI_SYNCED", snapshot: snapshot });
          if (port) {
            port.postMessage({ type: "SYNCED", version: VERSION, snapshot: snapshot });
          }
        })
        .catch(function () {
          if (port) {
            port.postMessage({ type: "OFFLINE", version: VERSION });
          }
        })
    );
  } else if (data.type === "PROBE_HEALTH") {
    event.waitUntil(
      probeHealth().then(function (reply) {
        if (port) {
          port.postMessage(reply);
        }
      })
    );
  } else if (data.type === "PURGE_STALE") {
    event.waitUntil(
      deleteStale().then(function (keys) {
        if (port) {
          port.postMessage({ type: "PURGED", version: VERSION, caches: keys });
        }
      })
    );
  } else if (data.type === "CACHE_INFO") {
    event.waitUntil(
      caches.keys().then(function (keys) {
        if (port) {
          port.postMessage({
            type: "CACHE_INFO",
            version: VERSION,
            shell: SHELL,
            data: DATA,
            caches: keys,
          });
        }
      })
    );
  }
});
