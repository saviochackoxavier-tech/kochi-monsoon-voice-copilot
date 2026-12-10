/* Judge demo: one click runs the 90-second monsoon walkthrough with subtitles.
 *
 * The browser owns the clock; each step that changes the chart asks the server
 * to apply exactly that step, so the run is deterministic and reproducible for
 * a screen recording.  Subtitle text carries the story, so no voice is needed.
 */
(function (global) {
  "use strict";

  var state = {
    running: false,
    finished: false,
    script: null,
    timers: [],
    ticker: null,
    startedAt: 0,
    stepIndex: -1,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function setText(id, text) {
    var node = el(id);
    if (node) {
      node.textContent = text;
    }
  }

  function clock(ms) {
    var total = Math.max(0, Math.round(ms / 1000));
    var minutes = Math.floor(total / 60);
    var seconds = total % 60;
    return (minutes < 10 ? "0" : "") + minutes + ":" + (seconds < 10 ? "0" : "") + seconds;
  }

  function postJSON(url) {
    return global
      .fetch(url, {
        method: "POST",
        headers: { Accept: "application/json" },
        cache: "no-store",
      })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, body: body };
        });
      });
  }

  /* ------------------------------------------------------------- render */

  function renderSteps(steps) {
    var list = el("demo-steps");
    if (!list) {
      return;
    }
    list.textContent = "";
    steps.forEach(function (step) {
      var item = document.createElement("li");
      item.className = "demo-step";
      item.dataset.step = step.id;
      var time = document.createElement("span");
      time.className = "demo-step-time";
      time.textContent = clock(step.at_ms);
      var label = document.createElement("span");
      label.textContent = step.title;
      item.appendChild(time);
      item.appendChild(label);
      list.appendChild(item);
    });
  }

  function markStep(index) {
    var list = el("demo-steps");
    if (!list) {
      return;
    }
    Array.prototype.forEach.call(list.children, function (item, itemIndex) {
      if (itemIndex === index) {
        item.setAttribute("data-active", "1");
      } else {
        item.removeAttribute("data-active");
      }
    });
  }

  function setProgress(ratio) {
    var bar = el("demo-progress");
    if (bar) {
      bar.style.width = Math.max(0, Math.min(1, ratio)) * 100 + "%";
    }
  }

  function showLayer(visible) {
    var layer = el("demo-layer");
    if (layer) {
      layer.hidden = !visible;
    }
  }

  /* ------------------------------------------------------------- actions */

  function scrollIntoView(node) {
    if (!node) {
      return;
    }
    var box = node.getBoundingClientRect();
    if (box.top > global.innerHeight || box.bottom < 0) {
      node.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function act(step, applied) {
    if (step.action === "vehicle") {
      var vehicle = el("vehicle");
      if (vehicle) {
        vehicle.value = (step.payload && step.payload.vehicle) || "scooter";
        vehicle.dispatchEvent(new Event("change", { bubbles: true }));
      }
      return;
    }
    if (step.action === "gauge") {
      var gauges = global.__kochiGauges;
      if (gauges) {
        gauges.refresh();
      }
      // The chart already listens for this event: one reroute path only.
      global.dispatchEvent(
        new CustomEvent("kochi:gauge-update", {
          detail: (applied && applied.applied) || {},
        })
      );
      return;
    }
    if (step.action === "route") {
      el("origin").value = (step.payload && step.payload.origin) || "Edappally";
      el("destination").value = (step.payload && step.payload.destination) || "Thevara";
      el("calc-route").click();
      return;
    }
    if (step.action === "metro") {
      scrollIntoView(el("drawer"));
      return;
    }
    if (step.action === "twin") {
      var twinPanel = el("twin-title");
      if (twinPanel) {
        var board = twinPanel.closest(".panel");
        if (board && board.getBoundingClientRect().top > global.innerHeight * 0.35) {
          board.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      }
      var play = el("twin-play");
      if (play) {
        play.click();
      }
      return;
    }
    if (step.action === "brief") {
      var prep = el("prep-whatsapp");
      if (prep) {
        prep.click();
      }
      scrollIntoView(el("whatsapp-preview"));
      return;
    }
    if (step.action === "end") {
      // Leave the final frame at the top of the chart, not on the drawer.
      try {
        global.scrollTo({ top: 0, behavior: "smooth" });
      } catch (err) {
        global.scrollTo(0, 0);
      }
      finish();
    }
  }

  function clearTimers() {
    state.timers.forEach(function (timer) {
      global.clearTimeout(timer);
    });
    state.timers = [];
    if (state.ticker) {
      global.clearInterval(state.ticker);
      state.ticker = null;
    }
  }

  function finish() {
    state.running = false;
    state.finished = true;
    clearTimers();
    if (state.script) {
      setProgress(1);
      setText("demo-clock", clock(state.script.duration_ms));
    }
    setText("demo-title", "WALKTHROUGH COMPLETE");
    setText(
      "demo-subtitle",
      "Detour, twin crest and civic brief all left from one deterministic chart state."
    );
    var stop = el("demo-stop");
    if (stop) {
      stop.textContent = "CLOSE";
    }
    var tag = el("demo-tag");
    if (tag) {
      tag.textContent = "JUDGE DEMO · END";
    }
  }

  function enter(step, index) {
    if (!state.running) {
      return;
    }
    state.stepIndex = index;
    markStep(index);
    setText("demo-title", step.title);
    setText("demo-subtitle", step.subtitle);
    if (!step.server) {
      act(step, null);
      return;
    }
    postJSON("/api/v1/demo/step/" + encodeURIComponent(step.id))
      .then(function (result) {
        if (!result.ok) {
          setText("demo-subtitle", "STEP FAILED · " + String(result.body.detail || "SERVICE ERROR"));
          return;
        }
        act(step, result.body);
      })
      .catch(function () {
        setText("demo-subtitle", "STEP OFFLINE · THE CHART KEEPS ITS LAST STATE");
      });
  }

  function tick() {
    if (!state.running || !state.script) {
      return;
    }
    var elapsed = (global.performance || Date).now() - state.startedAt;
    setText("demo-clock", clock(elapsed));
    setProgress(elapsed / Math.max(1, state.script.duration_ms));
    if (elapsed > state.script.duration_ms + 2000 && state.running) {
      finish();
    }
  }

  /* --------------------------------------------------------- start / stop */

  function stop() {
    state.running = false;
    state.finished = false;
    state.stepIndex = -1;
    clearTimers();
    showLayer(false);
    var stopButton = el("demo-stop");
    if (stopButton) {
      stopButton.textContent = "STOP";
    }
    var tag = el("demo-tag");
    if (tag) {
      tag.textContent = "JUDGE DEMO · READY";
    }
  }

  function fail(reason) {
    state.running = false;
    showLayer(true);
    setText("demo-title", "JUDGE DEMO NOT ARMED");
    setText("demo-subtitle", String(reason || "SERVICE UNAVAILABLE").toUpperCase());
    var stopButton = el("demo-stop");
    if (stopButton) {
      stopButton.textContent = "CLOSE";
    }
  }

  function run(script) {
    state.running = true;
    state.finished = false;
    state.script = script;
    state.startedAt = (global.performance || Date).now();
    state.stepIndex = -1;
    showLayer(true);
    renderSteps(script.steps);
    setProgress(0);
    setText("demo-clock", "00:00");
    var tag = el("demo-tag");
    if (tag) {
      tag.textContent = "JUDGE DEMO · REC";
    }
    var stopButton = el("demo-stop");
    if (stopButton) {
      stopButton.textContent = "STOP";
    }
    script.steps.forEach(function (step, index) {
      state.timers.push(
        global.setTimeout(function () {
          enter(step, index);
        }, step.at_ms)
      );
    });
    state.ticker = global.setInterval(tick, 100);
  }

  function start() {
    if (state.running) {
      stop();
      return;
    }
    showLayer(true);
    setText("demo-title", "ARMING JUDGE DEMO");
    setText("demo-subtitle", "RESETTING THE CANAL BASELINE…");
    setProgress(0);
    var stopButton = el("demo-stop");
    if (stopButton) {
      stopButton.textContent = "STOP";
    }
    postJSON("/api/v1/demo/start")
      .then(function (result) {
        if (!result.ok || !result.body.armed) {
          fail(result.body && result.body.detail ? result.body.detail : "DEMO DISABLED");
          return;
        }
        run(result.body);
      })
      .catch(function () {
        fail("DEMO SERVICE UNREACHABLE");
      });
  }

  function bind() {
    var toggleButton = el("demo-toggle");
    if (toggleButton) {
      toggleButton.addEventListener("click", start);
    }
    var stopButton = el("demo-stop");
    if (stopButton) {
      stopButton.addEventListener("click", stop);
    }
  }

  global.KochiDemo = {
    state: state,
    start: start,
    stop: stop,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
