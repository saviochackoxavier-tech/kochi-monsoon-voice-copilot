/* Hydro-sonar: an 18 kHz chirp, a phase-shift echo read, and a hazard summary.
 *
 * Nothing here records audio. The chirp is generated on demand, the captured
 * buffer lives only long enough to correlate it, and only distance/SNR/phase
 * summary leaves the page. Use with the speaker facing the water and a phone
 * whose mic still responds at 18 kHz (many roll off above 16 kHz).
 */
(function (global) {
  "use strict";

  var SPEED_OF_SOUND = 343.0;
  var CHIRP_MS = 8;
  var RECORD_MS = 70;
  var MIN_DISTANCE_M = 0.15;
  var MAX_DISTANCE_M = 3.0;
  var MAX_PINGS_PER_MIN = 3;

  var state = {
    ctx: null,
    pings: 0,
    windowStarted: 0,
    last: null,
    lastResult: null,
    posting: false,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("sonar-status");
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

  function readout(text) {
    var node = el("sonar-readout");
    if (node) {
      node.textContent = text;
    }
  }

  function clamp(value, low, high) {
    return Math.max(low, Math.min(high, value));
  }

  function token() {
    var key = "kochi-sonar-token";
    var stored = null;
    try {
      stored = global.localStorage.getItem(key);
    } catch (err) {
      stored = null;
    }
    if (!stored) {
      stored = "sonar-" + Math.random().toString(16).slice(2, 12);
      try {
        global.localStorage.setItem(key, stored);
      } catch (err) {
        /* in-memory only */
      }
    }
    return stored;
  }

  function chirp(sampleRate, startHz, endHz, durationMs) {
    var count = Math.max(1, Math.round((sampleRate * durationMs) / 1000));
    var samples = new Float32Array(count);
    var phase = 0;
    for (var i = 0; i < count; i += 1) {
      var hz = startHz + (endHz - startHz) * (i / count);
      phase += (2 * Math.PI * hz) / sampleRate;
      samples[i] = Math.sin(phase);
    }
    return samples;
  }

  /* Phase-shift echo read: cross-correlate the chirp, then resolve the carrier
   * phase in quadrature. Noise index is the broadband level against the echo. */
  function analyse(reference, recording, sampleRate, options) {
    options = options || {};
    var minDistance = options.minDistanceM || MIN_DISTANCE_M;
    var maxDistance = options.maxDistanceM || MAX_DISTANCE_M;
    var minLag = Math.floor(((2 * minDistance) / SPEED_OF_SOUND) * sampleRate);
    var maxLag = Math.min(
      recording.length - reference.length,
      Math.ceil(((2 * maxDistance) / SPEED_OF_SOUND) * sampleRate)
    );
    if (maxLag <= minLag || reference.length === 0) {
      return {
        distance_m: null,
        snr_db: -40,
        phase_rad: 0,
        confidence: 0,
        noise_index: 1,
      };
    }

    var bestLag = minLag;
    var bestCorrelation = -Infinity;
    var totalEnergy = 0;
    var i;
    for (i = 0; i < recording.length; i += 1) {
      totalEnergy += recording[i] * recording[i];
    }
    var rms = Math.sqrt(totalEnergy / recording.length);

    for (var lag = minLag; lag <= maxLag; lag += 1) {
      var sum = 0;
      for (i = 0; i < reference.length; i += 1) {
        sum += recording[lag + i] * reference[i];
      }
      if (sum > bestCorrelation) {
        bestCorrelation = sum;
        bestLag = lag;
      }
    }

    var referenceEnergy = 0;
    for (i = 0; i < reference.length; i += 1) {
      referenceEnergy += reference[i] * reference[i];
    }
    var echoEnergy = 0;
    for (i = 0; i < reference.length; i += 1) {
      var echoSample = recording[bestLag + i];
      echoEnergy += echoSample * echoSample;
    }
    var peak = Math.abs(bestCorrelation / Math.sqrt(referenceEnergy * echoEnergy + 1e-9));
    var snr = 20 * Math.log10(Math.max(peak, 1e-6) / Math.max(rms, 1e-6) + 1e-9);

    var carrier = options.carrierHz || 18000;
    var inPhase = 0;
    var quadrature = 0;
    for (i = 0; i < reference.length; i += 1) {
      var sample = recording[bestLag + i];
      var angle = (2 * Math.PI * carrier * i) / sampleRate;
      inPhase += sample * Math.cos(angle);
      quadrature += sample * Math.sin(angle);
    }
    var phase = Math.atan2(quadrature, inPhase);
    var distance = (bestLag / sampleRate) * (SPEED_OF_SOUND / 2);
    var noiseIndex = clamp(rms / 0.18, 0, 1);
    var confidence = clamp((peak - 0.15) / 0.65, 0, 1) * (1 - 0.5 * noiseIndex);

    return {
      distance_m: Math.round(distance * 1000) / 1000,
      snr_db: Math.round(snr * 100) / 100,
      phase_rad: Math.round(phase * 1000) / 1000,
      confidence: Math.round(confidence * 1000) / 1000,
      noise_index: Math.round(noiseIndex * 1000) / 1000,
      carrier_hz: carrier,
      sample_rate: sampleRate,
    };
  }

  function post(observation) {
    if (state.posting) {
      return Promise.resolve(null);
    }
    state.posting = true;
    return global
      .fetch("/api/v1/sonar/observations", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(observation),
      })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, body: body };
        });
      })
      .then(function (result) {
        var body = result.body || {};
        state.last = body;
        if (body.flagged) {
          setStatus(
            "SUBMERGED " + String(body.obstacle_type).toUpperCase() + " · " + String(body.node).toUpperCase(),
            "hazard"
          );
          readout(
            "ECHO " +
              Number(body.distance_m).toFixed(2) +
              " M · CONF " +
              Number(body.confidence).toFixed(2) +
              " · RELAYED " +
              Number(body.depth_mm || 0) +
              " MM"
          );
          global.dispatchEvent(new CustomEvent("kochi:sonar-hazard", { detail: body }));
        } else {
          setStatus("ECHO FILTERED · " + String(body.reason || "BELOW GATE").toUpperCase());
          readout("NO HAZARD RELAYED · NOISE / WEAK RETURN");
        }
        return body;
      })
      .catch(function () {
        setStatus("SONAR TELEMETRY OFFLINE · MESH WILL CARRY THE NEXT FLUSH", "hazard");
        return null;
      })
      .finally(function () {
        state.posting = false;
      });
  }

  function inject(observation) {
    var payload = Object.assign(
      {
        node: "MG Road",
        distance_m: 0.8,
        confidence: 0.8,
        noise_index: 0.2,
        snr_db: 20,
        obstacle_type: "manhole",
        chirp_hz: 18000,
        device_token: token(),
      },
      observation || {}
    );
    if (!payload.node) {
      var matrix = global.__kochi && global.__kochi.matrix;
      var path = matrix && matrix.properties ? matrix.properties.summary.path || [] : [];
      payload.node = path.length ? path[0] : null;
    }
    return post(payload);
  }

  function withinRate() {
    var now = Date.now();
    if (!state.windowStarted || now - state.windowStarted > 60000) {
      state.windowStarted = now;
      state.pings = 0;
    }
    if (state.pings >= MAX_PINGS_PER_MIN) {
      setStatus("PING LIMIT · 3 PER MINUTE", "hazard");
      return false;
    }
    state.pings += 1;
    return true;
  }

  function ping() {
    if (!withinRate()) {
      return Promise.resolve(null);
    }
    var AudioCtx = global.AudioContext || global.webkitAudioContext;
    if (!AudioCtx || !global.navigator.mediaDevices) {
      setStatus("SONAR UNAVAILABLE · NO AUDIO HARDWARE", "hazard");
      return Promise.resolve(null);
    }
    setStatus("PINGING 18 KHZ · HOLD STILL");
    var ctx = new AudioCtx();
    state.ctx = ctx;
    var sampleRate = ctx.sampleRate;
    var reference = chirp(sampleRate, 17000, 19000, CHIRP_MS);
    return global.navigator.mediaDevices
      .getUserMedia({ audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false } })
      .then(function (stream) {
        var source = ctx.createMediaStreamSource(stream);
        var analyser = ctx.createAnalyser();
        analyser.fftSize = 2048;
        source.connect(analyser);
        var oscillator = ctx.createOscillator();
        var gain = ctx.createGain();
        gain.gain.value = 0.05;
        oscillator.frequency.setValueAtTime(17000, ctx.currentTime);
        oscillator.frequency.linearRampToValueAtTime(19000, ctx.currentTime + CHIRP_MS / 1000);
        oscillator.connect(gain);
        gain.connect(ctx.destination);
        oscillator.start();
        oscillator.stop(ctx.currentTime + CHIRP_MS / 1000);

        return new Promise(function (resolve) {
          var recorded = new Float32Array(Math.round((sampleRate * RECORD_MS) / 1000));
          var offset = 0;
          var processor = ctx.createScriptProcessor(1024, 1, 1);
          processor.onaudioprocess = function (event) {
            var chunk = event.inputBuffer.getChannelData(0);
            for (var i = 0; i < chunk.length && offset < recorded.length; i += 1, offset += 1) {
              recorded[offset] = chunk[i];
            }
            if (offset >= recorded.length) {
              processor.disconnect();
              source.disconnect();
              stream.getTracks().forEach(function (track) {
                track.stop();
              });
              resolve(recorded);
            }
          };
          source.connect(processor);
          processor.connect(ctx.destination);
        });
      })
      .then(function (recorded) {
        var result = analyse(reference, recorded, sampleRate);
        state.lastResult = result;
        if (result.distance_m === null) {
          setStatus("NO ECHO WINDOW", "hazard");
          return null;
        }
        readout(
          "ECHO " +
            result.distance_m.toFixed(2) +
            " M · PHASE " +
            result.phase_rad.toFixed(2) +
            " RAD · SNR " +
            result.snr_db.toFixed(1) +
            " DB"
        );
        var typeNode = el("sonar-type");
        return inject({
          node: null,
          distance_m: Math.max(MIN_DISTANCE_M, Math.min(MAX_DISTANCE_M, result.distance_m)),
          confidence: result.confidence,
          noise_index: result.noise_index,
          snr_db: Math.max(0, result.snr_db),
          obstacle_type: typeNode ? typeNode.value : "pothole",
          chirp_hz: 18000,
        });
      })
      .catch(function () {
        setStatus("MICROPHONE BLOCKED · SONAR OFF", "hazard");
        return null;
      })
      .finally(function () {
        try {
          ctx.close();
        } catch (err) {
          /* already closed */
        }
      });
  }

  function bind() {
    var button = el("sonar-ping");
    if (button) {
      button.addEventListener("click", function () {
        ping();
      });
    }
  }

  global.__kochiSonar = {
    state: state,
    analyse: analyse,
    chirp: chirp,
    ping: ping,
    inject: inject,
  };
  global.KochiSonar = global.__kochiSonar;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
