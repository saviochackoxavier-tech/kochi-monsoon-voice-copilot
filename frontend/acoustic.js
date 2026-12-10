/* Passive cloudburst sensing.  Everything is computed on the device: five band
 * energies from the FFT, a spectral flatness ratio and the barometric delta.
 * Only those floats are POSTed.  No recorder exists in this file. */
(function (global) {
  "use strict";

  var BANDS = [
    [600, 1200],
    [1200, 2400],
    [2400, 4000],
    [4000, 6000],
    [6000, 9000],
  ];
  var SAMPLE_MS = 750;
  var state = {
    enabled: false,
    stream: null,
    ctx: null,
    analyser: null,
    source: null,
    timer: null,
    sensor: null,
    pressure: null,
    previousPressure: null,
    pressureDelta: 0,
    lastEmit: 0,
    rainIndex: 0,
    confirmed: 0,
    last: null,
    deviceToken: null,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("acoustic-status");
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

  function renderReadout(text) {
    var node = el("acoustic-readout");
    if (node) {
      node.textContent = text;
    }
  }

  function setBar(index) {
    var bar = el("acoustic-bar");
    if (bar) {
      bar.style.width = Math.round(Math.max(0, Math.min(1, index)) * 100) + "%";
      bar.setAttribute("data-state", index >= 0.72 ? "hazard" : "quiet");
    }
  }

  function token() {
    if (state.deviceToken) {
      return state.deviceToken;
    }
    var key = "kochi-sense-token";
    var stored = null;
    try {
      stored = global.localStorage.getItem(key);
    } catch (err) {
      stored = null;
    }
    if (!stored) {
      var bytes = new Uint8Array(8);
      if (global.crypto && global.crypto.getRandomValues) {
        global.crypto.getRandomValues(bytes);
      } else {
        for (var i = 0; i < bytes.length; i += 1) {
          bytes[i] = Math.floor(Math.random() * 256);
        }
      }
      stored = Array.prototype.map
        .call(bytes, function (value) {
          return value.toString(16).padStart(2, "0");
        })
        .join("");
      try {
        global.localStorage.setItem(key, stored);
      } catch (err) {
        /* private mode: keep the rotating in-memory token */
      }
    }
    state.deviceToken = "sense-" + stored.slice(0, 12);
    return state.deviceToken;
  }

  function corridorNode() {
    var matrix = global.__kochi && global.__kochi.matrix;
    var path =
      matrix && matrix.properties && matrix.properties.summary
        ? matrix.properties.summary.path || []
        : [];
    return path.length ? path[0] : null;
  }

  function bandEnergies() {
    var analyser = state.analyser;
    if (!analyser || !state.ctx) {
      return null;
    }
    var bins = new Float32Array(analyser.frequencyBinCount);
    analyser.getFloatFrequencyData(bins);
    var nyquist = state.ctx.sampleRate / 2;
    var binHz = nyquist / bins.length;
    return BANDS.map(function (band) {
      var start = Math.max(0, Math.floor(band[0] / binHz));
      var end = Math.min(bins.length, Math.ceil(band[1] / binHz));
      var total = 0;
      var count = 0;
      for (var i = start; i < end; i += 1) {
        total += bins[i];
        count += 1;
      }
      return count ? Math.round((total / count) * 10) / 10 : -120;
    });
  }

  function flatness(energies) {
    if (!energies) {
      return 0;
    }
    var amplitudes = energies.map(function (db) {
      return Math.pow(10, db / 20);
    });
    var arithmetic = amplitudes.reduce(function (a, b) {
      return a + b;
    }, 0) / amplitudes.length;
    if (arithmetic <= 0) {
      return 0;
    }
    var logSum = amplitudes.reduce(function (a, b) {
      return a + Math.log(Math.max(b, 1e-12));
    }, 0) / amplitudes.length;
    return Math.max(0, Math.min(1, Math.exp(logSum) / arithmetic));
  }

  function sample() {
    var energies = bandEnergies();
    if (!energies) {
      return;
    }
    var mean = energies.reduce(function (a, b) {
      return a + b;
    }, 0) / energies.length;
    state.rainIndex = Math.max(0, Math.min(1, (mean + 65) / 45));
    setBar(state.rainIndex);

    if (state.pressure !== null && state.previousPressure !== null) {
      state.pressureDelta = Math.round((state.pressure - state.previousPressure) * 100) / 100;
    }
    state.previousPressure = state.pressure;
    renderReadout(
      "RAIN INDEX " +
        state.rainIndex.toFixed(2) +
        " · PRESSURE Δ " +
        state.pressureDelta.toFixed(2) +
        " HPA"
    );

    var now = Date.now();
    if (state.rainIndex < 0.55 || now - state.lastEmit < 6000) {
      return;
    }
    state.lastEmit = now;
    var node = corridorNode();
    if (!node) {
      return;
    }
    inject({
      band_energy_dbfs: energies,
      spectral_flatness: Math.round(flatness(energies) * 1000) / 1000,
      pressure_delta_hpa: state.pressureDelta,
      pressure_slope_hpa_s: state.pressureDelta / (SAMPLE_MS / 1000),
      window_ms: SAMPLE_MS,
      device_token: token(),
      node: node,
    });
  }

  function inject(features) {
    var payload = Object.assign({ device_token: token(), window_ms: SAMPLE_MS }, features);
    if (!payload.node) {
      payload.node = corridorNode();
    }
    if (!payload.node) {
      setStatus("PLOT A ROUTE TO ARM MICROBURST WATCH", "hazard");
      return Promise.resolve(null);
    }
    return global
      .fetch("/api/v1/acoustic/microburst", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(payload),
      })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, status: response.status, body: body };
        });
      })
      .then(function (result) {
        var body = result.body || {};
        state.last = body;
        state.rainIndex = Number(body.rain_index || state.rainIndex);
        setBar(state.rainIndex);
        if (body.confirmed) {
          state.confirmed += 1;
          setStatus(
            "MICROBURST CONFIRMED · " + String(body.node).toUpperCase() + " · " + body.intensity_mm_per_h + " MM/H",
            "hazard"
          );
          renderReadout(
            "RELAY DELTA · " + body.depth_mm + " MM AT " + String(body.node).toUpperCase()
          );
          var bar = el("acoustic-bar");
          if (bar) {
            bar.setAttribute("data-state", "hazard");
          }
          global.dispatchEvent(
            new CustomEvent("kochi:acoustic-microburst", { detail: body })
          );
        } else if (!result.ok) {
          setStatus(
            "ACOUSTIC TELEMETRY REJECTED · " + String(body.detail || result.status),
            "hazard"
          );
        } else {
          setStatus("WATCHING · BELOW MICROBURST THRESHOLD");
        }
        return body;
      })
      .catch(function () {
        setStatus("ACOUSTIC TELEMETRY OFFLINE · QUEUED BY MESH", "hazard");
        return null;
      });
  }

  function startBarometer() {
    if (!("PressureSensor" in global)) {
      setStatus("BAROMETER UNAVAILABLE · ACOUSTIC ONLY");
      return;
    }
    try {
      state.sensor = new global.PressureSensor({ frequency: 1 });
      state.sensor.onreading = function () {
        state.pressure = state.sensor.pressure;
      };
      state.sensor.start();
    } catch (err) {
      setStatus("BAROMETER BLOCKED · ACOUSTIC ONLY");
    }
  }

  function start() {
    if (state.enabled) {
      return Promise.resolve(true);
    }
    state.enabled = true;
    setStatus("REQUESTING MICROPHONE…");
    startBarometer();
    if (!global.navigator.mediaDevices || !global.navigator.mediaDevices.getUserMedia) {
      setStatus("ACOUSTIC WATCH UNAVAILABLE · NO MICROPHONE", "hazard");
      state.enabled = false;
      return Promise.resolve(false);
    }
    return global.navigator.mediaDevices
      .getUserMedia({ audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false } })
      .then(function (stream) {
        state.stream = stream;
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        state.ctx = new AudioCtx();
        state.source = state.ctx.createMediaStreamSource(stream);
        state.analyser = state.ctx.createAnalyser();
        state.analyser.fftSize = 1024;
        state.analyser.smoothingTimeConstant = 0.4;
        state.source.connect(state.analyser);
        state.timer = global.setInterval(sample, SAMPLE_MS);
        setStatus("ON-DEVICE FFT RUNNING · FEATURES ONLY", null);
        return true;
      })
      .catch(function () {
        state.enabled = false;
        setStatus("MICROPHONE BLOCKED · ACOUSTIC WATCH OFF", "hazard");
        return false;
      });
  }

  function stop() {
    state.enabled = false;
    if (state.timer) {
      global.clearInterval(state.timer);
      state.timer = null;
    }
    if (state.stream) {
      state.stream.getTracks().forEach(function (track) {
        track.stop();
      });
      state.stream = null;
    }
    if (state.ctx) {
      try {
        state.ctx.close();
      } catch (err) {
        /* already closed */
      }
      state.ctx = null;
    }
    if (state.sensor) {
      try {
        state.sensor.stop();
      } catch (err) {
        /* already stopped */
      }
      state.sensor = null;
    }
    state.analyser = null;
    setStatus("OFF · OPT IN TO DETECT CLOUDBURSTS");
    setBar(0);
    renderReadout("RAIN INDEX -- · PRESSURE Δ --");
  }

  function bind() {
    var toggle = el("acoustic-toggle");
    if (toggle) {
      toggle.addEventListener("change", function () {
        if (toggle.checked) {
          start();
        } else {
          stop();
        }
      });
    }
    setBar(0);
  }

  global.__kochiSense = {
    state: state,
    inject: inject,
    start: start,
    stop: stop,
    sample: sample,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
