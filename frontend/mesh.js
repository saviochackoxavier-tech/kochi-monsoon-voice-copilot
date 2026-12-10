/* Bucket brigade: signed 60-byte flood deltas queued offline, relayed to nearby
 * tabs over BroadcastChannel (or a manually paired WebRTC data channel) and
 * flushed to /api/v1/mesh/sync on reconnection.  Browsers cannot advertise BLE,
 * so BLE is reported as unavailable rather than faked. */
(function (global) {
  "use strict";

  var QUEUE_KEY = "kochi-mesh-queue";
  var SEEN_KEY = "kochi-mesh-seen";
  var KEY_CACHE = "kochi-mesh-key";
  var DEVICE_KEY = "kochi-mesh-device";
  var CHANNEL = "kochi-mesh";

  var state = {
    device: null,
    key: null,
    channel: null,
    peer: null,
    channelOpen: false,
    lastReport: null,
    flushedAt: null,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("mesh-status");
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

  function deviceId() {
    if (state.device) {
      return state.device;
    }
    var stored = null;
    try {
      stored = global.sessionStorage.getItem(DEVICE_KEY);
    } catch (err) {
      stored = null;
    }
    if (!stored) {
      stored = Math.random().toString(16).slice(2, 10) + Date.now().toString(16).slice(-4);
      try {
        global.sessionStorage.setItem(DEVICE_KEY, stored);
      } catch (err) {
        /* storage blocked: this tab is its own device for the session */
      }
    }
    state.device = stored;
    return stored;
  }

  // Each handset keeps its own queue; two tabs in an audit stand in for two
  // devices that relay to each other over BroadcastChannel or WebRTC.
  function scoped(key) {
    return key + ":" + deviceId();
  }

  function readJSON(key, fallback) {
    try {
      var raw = global.localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (err) {
      return fallback;
    }
  }

  function writeJSON(key, value) {
    try {
      global.localStorage.setItem(key, JSON.stringify(value));
    } catch (err) {
      /* private mode: the in-memory queue below still works for this tab */
    }
  }

  function loadQueue() {
    return readJSON(scoped(QUEUE_KEY), []);
  }

  function saveQueue(queue) {
    writeJSON(scoped(QUEUE_KEY), queue);
    var count = el("mesh-count");
    if (count) {
      count.textContent = String(queue.length);
    }
  }

  function markSeen(id) {
    var seen = readJSON(scoped(SEEN_KEY), []);
    if (seen.indexOf(id) === -1) {
      seen.push(id);
      writeJSON(scoped(SEEN_KEY), seen.slice(-200));
    }
  }

  function hasSeen(id) {
    return readJSON(scoped(SEEN_KEY), []).indexOf(id) !== -1;
  }

  function b64(bytes) {
    var binary = "";
    for (var i = 0; i < bytes.length; i += 1) {
      binary += String.fromCharCode(bytes[i]);
    }
    return global.btoa(binary);
  }

  function unb64(text) {
    var binary = global.atob(text);
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  }

  function hex(bytes) {
    return Array.prototype.map
      .call(bytes, function (value) {
        return value.toString(16).padStart(2, "0");
      })
      .join("");
  }

  function header(node, depth, issuedAt, ttl, nonce) {
    var body = new Uint8Array(44);
    body[0] = 0x4b;
    body[1] = 0x4d;
    body[2] = 0x42;
    body[3] = 0x31;
    body[4] = 1;
    body[5] = 1;
    var view = new DataView(body.buffer);
    view.setUint32(6, issuedAt, false);
    view.setUint32(10, ttl, false);
    view.setUint16(14, depth, false);
    var name = new global.TextEncoder().encode(node);
    body.set(name.subarray(0, 24), 16);
    view.setUint32(40, nonce, false);
    return body;
  }

  function fetchKey() {
    if (state.key) {
      return Promise.resolve(state.key);
    }
    var cached = null;
    try {
      cached = global.localStorage.getItem(KEY_CACHE);
    } catch (err) {
      cached = null;
    }
    if (cached) {
      state.key = cached;
      return Promise.resolve(cached);
    }
    return global
      .fetch("/api/v1/mesh/key", { headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.json();
      })
      .then(function (body) {
        state.key = body.key;
        try {
          global.localStorage.setItem(KEY_CACHE, body.key);
        } catch (err) {
          /* key stays in memory */
        }
        return state.key;
      });
  }

  function sign(body, keyHex) {
    var subtle = global.crypto && global.crypto.subtle;
    if (!subtle) {
      return Promise.reject(new Error("mesh signing unavailable"));
    }
    return subtle
      .importKey("raw", new global.TextEncoder().encode(keyHex), { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
      .then(function (key) {
        return subtle.sign("HMAC", key, body);
      })
      .then(function (signature) {
        return new Uint8Array(signature).subarray(0, 16);
      });
  }

  function digest(body) {
    return global.crypto.subtle.digest("SHA-256", body).then(function (value) {
      return hex(new Uint8Array(value)).slice(0, 16);
    });
  }

  function encodeDelta(delta) {
    var issuedAt = Math.floor(Date.now() / 1000);
    var ttl = Math.max(60, Math.min(86400, Number(delta.ttl_s) || 1800));
    var depth = Math.max(0, Math.min(900, Number(delta.depth_mm) || 0));
    var nonce = Math.floor(Math.random() * 4294967295);
    var body = header(delta.node, depth, issuedAt, ttl, nonce);
    return Promise.all([fetchKey(), digest(body)]).then(function (values) {
      return sign(body, values[0]).then(function (signature) {
        var packet = new Uint8Array(body.length + signature.length);
        packet.set(body, 0);
        packet.set(signature, body.length);
        return {
          id: values[1],
          packet: b64(packet),
          node: delta.node,
          depth_mm: depth,
          issued_at: issuedAt,
          ttl_s: ttl,
        };
      });
    });
  }

  function enqueue(record, relay) {
    var queue = loadQueue();
    if (queue.some(function (item) { return item.id === record.id; }) || hasSeen(record.id)) {
      return;
    }
    queue.push(record);
    saveQueue(queue);
    markSeen(record.id);
    if (relay && state.channel) {
      state.channel.postMessage({ type: "delta", packet: record.packet, id: record.id });
    }
    if (relay && state.channelOpen && state.peer) {
      try {
        state.peer.send(JSON.stringify({ type: "delta", packet: record.packet, id: record.id }));
      } catch (err) {
        /* peer channel closed; the tab relay still carries it */
      }
    }
    updateReadout(queue.length);
  }

  function updateReadout(count) {
    var node = el("mesh-state");
    if (!node) {
      return;
    }
    node.textContent =
      count > 0
        ? "QUEUE HELD OFFLINE · " + count + " SIGNED DELTAS"
        : "RELAY QUEUE EMPTY";
  }

  function queueDelta(delta) {
    if (!delta || !delta.node) {
      return Promise.reject(new Error("node is required"));
    }
    return encodeDelta(delta).then(function (record) {
      enqueue(record, true);
      setStatus(
        "DELTA QUEUED · " + record.node.toUpperCase() + " · " + record.depth_mm + " MM",
        null
      );
      if (global.navigator.onLine !== false) {
        flush();
      }
      return record;
    });
  }

  function flush() {
    var queue = loadQueue();
    if (!queue.length) {
      setStatus("QUEUE EMPTY · NOTHING TO RELAY");
      updateReadout(0);
      return Promise.resolve(null);
    }
    if (global.navigator.onLine === false) {
      setStatus("OFFLINE · " + queue.length + " DELTAS HELD FOR RECONNECTION", "hazard");
      return Promise.resolve(null);
    }
    return global
      .fetch("/api/v1/mesh/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ packets: queue.map(function (item) { return item.packet; }) }),
      })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("mesh HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (body) {
        var report = body.report || {};
        state.lastReport = report;
        state.flushedAt = Date.now();
        saveQueue([]);
        setStatus(
          "SYNCED · ACCEPTED " +
            report.accepted +
            " · DUPLICATE " +
            report.duplicates +
            " · CONFLICTS " +
            report.conflicts,
          null
        );
        renderState(body.state || {});
        updateReadout(0);
        global.dispatchEvent(new CustomEvent("kochi:mesh-synced", { detail: body }));
        return body;
      })
      .catch(function () {
        setStatus("SYNC FAILED · " + queue.length + " DELTAS STILL QUEUED", "hazard");
        return null;
      });
  }

  function renderState(payload) {
    var node = el("mesh-state");
    if (!node) {
      return;
    }
    var nodes = payload.nodes || {};
    var names = Object.keys(nodes);
    node.textContent = names.length
      ? "RELAYED FLOOD STATE · " +
        names
          .map(function (name) {
            return name.toUpperCase() + " " + nodes[name] + " MM";
          })
          .join(" · ")
      : "RELAYED FLOOD STATE · NONE";
  }

  function openChannel() {
    if (state.channel || !("BroadcastChannel" in global)) {
      return;
    }
    state.channel = new global.BroadcastChannel(CHANNEL);
    state.channel.onmessage = function (event) {
      var data = event.data || {};
      if (data.type !== "delta" || !data.packet) {
        return;
      }
      if (hasSeen(data.id)) {
        return;
      }
      enqueue({ id: data.id, packet: data.packet, node: "peer", depth_mm: 0 }, false);
      setStatus("PEER DELTA RECEIVED · QUEUED FOR SYNC");
    };
  }

  function waitForIce(pc) {
    return new Promise(function (resolve) {
      if (pc.iceGatheringState === "complete") {
        resolve();
        return;
      }
      var timer = global.setTimeout(resolve, 2000);
      pc.onicegatheringstatechange = function () {
        if (pc.iceGatheringState === "complete") {
          global.clearTimeout(timer);
          resolve();
        }
      };
    });
  }

  function createOffer() {
    if (!("RTCPeerConnection" in global)) {
      setStatus("WEBRTC UNAVAILABLE IN THIS BROWSER", "hazard");
      return Promise.resolve(null);
    }
    var pc = new global.RTCPeerConnection();
    var channel = pc.createDataChannel("kochi-mesh");
    channel.onmessage = function (event) {
      var data = {};
      try {
        data = JSON.parse(event.data);
      } catch (err) {
        return;
      }
      if (data.type === "delta" && data.packet && !hasSeen(data.id)) {
        enqueue({ id: data.id, packet: data.packet, node: "peer", depth_mm: 0 }, false);
        setStatus("WEBRTC PEER DELTA RECEIVED");
      }
    };
    channel.onopen = function () {
      state.peer = channel;
      state.channelOpen = true;
      setStatus("WEBRTC PEER LINKED");
      loadQueue().forEach(function (item) {
        channel.send(JSON.stringify({ type: "delta", packet: item.packet, id: item.id }));
      });
    };
    channel.onclose = function () {
      state.channelOpen = false;
      state.peer = null;
    };
    pc.ondatachannel = function (event) {
      state.peer = event.channel;
      state.channelOpen = true;
    };
    state.pc = pc;
    return pc
      .createOffer()
      .then(function (offer) {
        return pc.setLocalDescription(offer);
      })
      .then(function () {
        return waitForIce(pc);
      })
      .then(function () {
        return JSON.stringify(pc.localDescription);
      });
  }

  function acceptAnswer(text) {
    if (!state.pc) {
      return Promise.resolve(false);
    }
    return state.pc
      .setRemoteDescription(JSON.parse(text))
      .then(function () {
        setStatus("WEBRTC ANSWER ACCEPTED");
        return true;
      })
      .catch(function () {
        setStatus("WEBRTC ANSWER REJECTED", "hazard");
        return false;
      });
  }

  function bind() {
    openChannel();
    var flushButton = el("mesh-flush");
    if (flushButton) {
      flushButton.addEventListener("click", function () {
        flush();
      });
    }
    var offerButton = el("mesh-create-offer");
    if (offerButton) {
      offerButton.addEventListener("click", function () {
        createOffer().then(function (offer) {
          var box = el("mesh-offer");
          if (box) {
            box.value = offer || "";
          }
        });
      });
    }
    var answerButton = el("mesh-accept-answer");
    if (answerButton) {
      answerButton.addEventListener("click", function () {
        var box = el("mesh-answer");
        if (box && box.value.trim()) {
          acceptAnswer(box.value.trim());
        }
      });
    }
    global.addEventListener("online", function () {
      flush();
    });
    // Cache the peer key while a link exists; offline signing depends on it.
    if (global.navigator.onLine !== false) {
      fetchKey().catch(function () {});
    }
    saveQueue(loadQueue());
  }

  global.__kochiMesh = {
    state: state,
    deviceId: deviceId,
    queueDelta: queueDelta,
    flush: flush,
    loadQueue: loadQueue,
    renderState: renderState,
    createOffer: createOffer,
    acceptAnswer: acceptAnswer,
    openChannel: openChannel,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
