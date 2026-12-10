/* [DIAGNOSTICS] HUD: real rAF frame rate, Web Audio echo SNR, live voice RTT.
 *
 * The HUD is a measurement tool, not a decoration.  It reads the numbers the
 * other instruments already produce (sonar summary, voice status, Vision
 * benchmark) and measures the frame rate of the running chart.  Microphone
 * calibration is opt-in and prints the high-band loss of this exact device,
 * because most phone mics roll off long before 18 kHz.
 */
(function (global) {
  "use strict";

  var state = {
    open: false,
    frames: 0,
    fps: 0,
    worstFrameMs: 0,
    voiceRttMs: null,
    voiceSentAt: 0,
    micDropDb: null,
    micNote: "",
    server: null,
    benchmark: null,
    lastFrame: 0,
    windowStart: 0,
    looping: false,
    frameHandle: null,
    calibrating: false,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function online() {
    var kochi = global.__kochi || {};
    return global.navigator.onLine !== false && kochi.mode === "online";
  }

  function setText(id, value) {
    var node = el(id);
    if (node && node.textContent !== value) {
      node.textContent = value;
    }
  }

  function setNote(text) {
    var node = el("diag-note");
    if (node) {
      node.textContent = text;
    }
  }

  /* --------------------------------------------------------------- fps */

  function frameLoop(timestamp) {
    if (!state.windowStart) {
      state.windowStart = timestamp;
      state.lastFrame = timestamp;
    }
    var delta = timestamp - state.lastFrame;
    state.lastFrame = timestamp;
    // A tab-resume gap is not a rendered frame: only count real frames.
    if (delta > 0 && delta <= 250) {
      state.frames += 1;
      if (delta > state.worstFrameMs) {
        state.worstFrameMs = delta;
      }
    }
    var windowMs = timestamp - state.windowStart;
    if (windowMs >= 1000) {
      state.fps = Math.round((state.frames * 1000) / windowMs);
      state.frames = 0;
      state.windowStart = timestamp;
      if (state.open) {
        paint();
      }
      state.worstFrameMs = 0;
    }
    if (state.open) {
      state.frameHandle = global.requestAnimationFrame(frameLoop);
    } else {
      state.looping = false;
      state.frameHandle = null;
    }
  }

  /* ------------------------------------------------------------- voice */

  function instrumentVoice() {
    var voice = global.KochiVoice;
    if (!voice || voice.__diagWrapped) {
      return Boolean(voice);
    }
    voice.__diagWrapped = true;
    var sendText = voice.sendText;
    voice.sendText = function () {
      state.voiceSentAt = (global.performance || Date).now();
      return sendText.apply(voice, arguments);
    };
    var handle = voice.handle;
    voice.handle = function (payload) {
      if (
        state.voiceSentAt &&
        payload &&
        (payload.type === "co-pilot" || payload.type === "route" || payload.type === "tool")
      ) {
        state.voiceRttMs = Math.round((global.performance || Date).now() - state.voiceSentAt);
        state.voiceSentAt = 0;
        if (state.open) {
          paint();
        }
      }
      return handle.apply(voice, arguments);
    };
    return true;
  }

  /* ------------------------------------------------------------ server */

  function loadServer() {
    if (!online()) {
      return Promise.resolve(null);
    }
    return global
      .fetch("/api/v1/diagnostics", { headers: { Accept: "application/json" }, cache: "no-store" })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (payload) {
        state.server = payload;
        if (state.open) {
          paint();
        }
        return payload;
      })
      .catch(function () {
        return null;
      });
  }

  /* -------------------------------------------------------------- paint */

  function paint() {
    setText("diag-fps", state.fps ? String(state.fps) : "--");
    setText("diag-frame", state.worstFrameMs ? Math.round(state.worstFrameMs) + " MS" : "--");
    var fpsNode = el("diag-fps");
    if (fpsNode) {
      fpsNode.setAttribute("data-tone", state.fps >= 55 ? "ok" : state.fps >= 40 ? "warn" : "hazard");
    }

    var sonar = state.server ? state.server.sonar : null;
    var echo = sonar && sonar.last && sonar.last.flagged ? sonar.last : null;
    setText("diag-snr", echo ? Number(echo.snr_db).toFixed(1) + " DB" : "--");

    var voiceNode = el("diag-voice");
    if (state.voiceRttMs !== null) {
      setText("diag-voice", state.voiceRttMs + " MS");
      if (voiceNode) {
        voiceNode.setAttribute("data-tone", state.voiceRttMs <= 1500 ? "ok" : "hazard");
      }
    } else {
      var latency = state.server && state.server.voice ? state.server.voice.latency : null;
      if (latency && latency.p50_ms !== null && latency.p50_ms !== undefined) {
        setText("diag-voice", "P50 " + Math.round(latency.p50_ms) + " MS");
        if (voiceNode) {
          voiceNode.setAttribute("data-tone", latency.within_budget ? "ok" : "warn");
        }
      } else {
        setText("diag-voice", "--");
        if (voiceNode) {
          voiceNode.removeAttribute("data-tone");
        }
      }
    }

    setText("diag-mic", state.micDropDb === null ? "--" : state.micDropDb.toFixed(1) + " DB");

    var visionNode = el("diag-vision");
    if (state.benchmark) {
      var report = state.benchmark;
      if (report.graded) {
        setText(
          "diag-vision",
          "MAE " + report.mean_abs_error_cm + " CM · " + report.accuracy_score + "/10"
        );
      } else {
        setText("diag-vision", report.vision_configured ? "RUN PENDING" : "NO KEY");
      }
    } else {
      var vision = state.server ? state.server.vision : null;
      if (!vision) {
        setText("diag-vision", "--");
      } else if (!vision.vision_configured) {
        setText("diag-vision", "NO KEY");
      } else {
        setText("diag-vision", vision.benchmark.frames + " FRAMES READY");
      }
    }
    if (visionNode) {
      visionNode.setAttribute(
        "data-tone",
        state.benchmark && state.benchmark.verified ? "ok" : "warn"
      );
    }

    var gemini = state.server ? state.server.gemini : null;
    setNote(
      gemini
        ? "LIVE " +
            String(gemini.live_model).toUpperCase() +
            " · VISION " +
            String(gemini.vision_model).toUpperCase() +
            (gemini.api_key_configured ? " · KEY SET" : " · NO KEY")
        : "RAF FPS · WEB AUDIO SNR · VOICE RTT"
    );
  }

  /* ------------------------------------------------------- calibration */

  function sleep(ms) {
    return new Promise(function (resolve) {
      global.setTimeout(resolve, ms);
    });
  }

  function rmsOf(analyser, buffer) {
    analyser.getFloatTimeDomainData(buffer);
    var sum = 0;
    for (var i = 0; i < buffer.length; i += 1) {
      sum += buffer[i] * buffer[i];
    }
    return Math.sqrt(sum / buffer.length);
  }

  function toneLevel(ctx, analyser, buffer, hz, ms) {
    var oscillator = ctx.createOscillator();
    var gain = ctx.createGain();
    oscillator.type = "sine";
    oscillator.frequency.value = hz;
    gain.gain.value = 0.4;
    oscillator.connect(gain);
    gain.connect(ctx.destination);
    var peak = 0;
    var until = (global.performance || Date).now() + ms;
    oscillator.start();
    return new Promise(function (resolve) {
      function tick() {
        peak = Math.max(peak, rmsOf(analyser, buffer));
        if ((global.performance || Date).now() < until) {
          global.requestAnimationFrame(tick);
        } else {
          resolve(peak);
        }
      }
      global.requestAnimationFrame(tick);
    }).then(function (value) {
      try {
        oscillator.stop();
      } catch (err) {
        /* already stopped */
      }
      gain.disconnect();
      oscillator.disconnect();
      return value;
    });
  }

  function calibrate() {
    if (state.calibrating) {
      return Promise.resolve(null);
    }
    var AudioCtx = global.AudioContext || global.webkitAudioContext;
    if (!AudioCtx || !global.navigator.mediaDevices) {
      setNote("NO AUDIO HARDWARE · CALIBRATION SKIPPED");
      return Promise.resolve(null);
    }
    state.calibrating = true;
    setNote("CALIBRATING · 1 KHZ REFERENCE THEN 18 KHZ…");
    return global.navigator.mediaDevices
      .getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      })
      .then(function (stream) {
        var ctx = new AudioCtx();
        var source = ctx.createMediaStreamSource(stream);
        var analyser = ctx.createAnalyser();
        analyser.fftSize = 2048;
        source.connect(analyser);
        var buffer = new Float32Array(analyser.fftSize);
        return toneLevel(ctx, analyser, buffer, 1000, 500)
          .then(function (low) {
            return sleep(160).then(function () {
              return toneLevel(ctx, analyser, buffer, 18000, 500).then(function (high) {
                return { low: low, high: high, rate: ctx.sampleRate };
              });
            });
          })
          .then(function (result) {
            ctx.close();
            stream.getTracks().forEach(function (track) {
              track.stop();
            });
            return result;
          });
      })
      .then(function (result) {
        if (!result || !result.low) {
          setNote("CALIBRATION FAILED · NO INPUT LEVEL");
          return null;
        }
        var drop = 20 * Math.log10(Math.max(result.high, 1e-9) / Math.max(result.low, 1e-9));
        state.micDropDb = drop;
        state.micNote =
          drop >= -18
            ? "MIC HEARS 18 KHZ · SONAR READY"
            : drop >= -40
            ? "MIC HEARS 18 KHZ WEAKLY · USE A LAPTOP OR EXTERNAL MIC"
            : "MIC ROLLS OFF BELOW 18 KHZ · ECHO WILL NOT RETURN";
        setNote(state.micNote + " · " + result.rate + " HZ");
        paint();
        return result;
      })
      .catch(function () {
        setNote("MIC BLOCKED · CALIBRATION CANCELLED");
        return null;
      })
      .finally(function () {
        state.calibrating = false;
      });
  }

  /* ---------------------------------------------------------- benchmark */

  function runBenchmark() {
    if (!online()) {
      setNote("OFFLINE · BENCHMARK NEEDS THE SERVICE");
      return Promise.resolve(null);
    }
    setNote("GRADING VISION OCR AGAINST LABELS…");
    return global
      .fetch("/api/v1/cameras/benchmark", {
        method: "POST",
        headers: { Accept: "application/json" },
      })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, body: body };
        });
      })
      .then(function (result) {
        if (!result.ok) {
          setNote("BENCHMARK LOCKED · " + String(result.body.detail || "ADMIN REQUIRED").toUpperCase());
          return null;
        }
        state.benchmark = result.body;
        paint();
        setNote(
          state.benchmark.graded
            ? "BENCHMARK · " +
                state.benchmark.graded +
                "/" +
                state.benchmark.frames +
                " GRADED · MAE " +
                state.benchmark.mean_abs_error_cm +
                " CM"
            : "BENCHMARK · UNVERIFIED · " +
                String(state.benchmark.vision_configured ? "NO GRADED FRAME" : "NO GEMINI KEY")
        );
        return state.benchmark;
      })
      .catch(function () {
        setNote("BENCHMARK UNAVAILABLE");
        return null;
      });
  }

  /* ------------------------------------------------------------- toggle */

  /* The frame counter is a measurement tool: it only runs while the HUD is
     open, so a closed chart pays nothing for it. */
  function startFrameLoop() {
    if (state.looping) {
      return;
    }
    state.looping = true;
    state.frames = 0;
    state.worstFrameMs = 0;
    state.lastFrame = 0;
    state.windowStart = 0;
    state.frameHandle = global.requestAnimationFrame(frameLoop);
  }

  function stopFrameLoop() {
    state.looping = false;
    if (state.frameHandle) {
      global.cancelAnimationFrame(state.frameHandle);
      state.frameHandle = null;
    }
  }

  function open() {
    state.open = true;
    var panel = el("diagnostics");
    if (panel) {
      panel.hidden = false;
    }
    startFrameLoop();
    paint();
    loadServer();
  }

  function close() {
    state.open = false;
    stopFrameLoop();
    var panel = el("diagnostics");
    if (panel) {
      panel.hidden = true;
    }
  }

  function toggle() {
    if (state.open) {
      close();
    } else {
      open();
    }
  }

  function bind() {
    var toggleButton = el("diagnostics-toggle");
    if (toggleButton) {
      toggleButton.addEventListener("click", toggle);
    }
    var closeButton = el("diag-close");
    if (closeButton) {
      closeButton.addEventListener("click", close);
    }
    var calibrateButton = el("diag-calibrate");
    if (calibrateButton) {
      calibrateButton.addEventListener("click", calibrate);
    }
    var benchmarkButton = el("diag-benchmark");
    if (benchmarkButton) {
      benchmarkButton.addEventListener("click", runBenchmark);
    }
    // voice.js loads after the chart; keep trying briefly so its turns are timed.
    (function retryVoice(attempt) {
      if (instrumentVoice() || attempt >= 6) {
        return;
      }
      global.setTimeout(function () {
        retryVoice(attempt + 1);
      }, 500);
    })(0);
    global.addEventListener("kochi:sonar-hazard", function () {
      if (state.open) {
        loadServer();
      }
    });
    global.addEventListener("kochi:gauge-update", function () {
      if (state.open) {
        loadServer();
      }
    });
    global.setInterval(function () {
      if (state.open) {
        loadServer();
      }
    }, 15000);
  }

  global.KochiDiagnostics = {
    state: state,
    toggle: toggle,
    open: open,
    close: close,
    calibrate: calibrate,
    benchmark: runBenchmark,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
