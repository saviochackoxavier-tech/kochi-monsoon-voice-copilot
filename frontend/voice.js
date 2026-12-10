/* Hands-free voice co-pilot: microphone PCM + transcriptions over one socket.
 * Raw audio is streamed to the bridge as it is captured and never recorded or
 * stored; the waveform is drawn from the analyser and discarded each frame. */
(function (global) {
  "use strict";

  var state = {
    ws: null,
    ready: false,
    opening: null,
    mode: null,
    language: "auto",
    stream: null,
    ctx: null,
    analyser: null,
    source: null,
    processor: null,
    drawing: false,
    speaking: false,
    muted: false,
    level: 0,
    turns: 0,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("voice-status");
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

  function setMode(text) {
    var node = el("voice-mode");
    if (node) {
      node.textContent = text;
    }
  }

  function vehicle() {
    var node = el("vehicle");
    return node ? node.value : "suv";
  }

  function appendLine(role, text) {
    var list = el("voice-transcript");
    if (!list || !text) {
      return;
    }
    var item = document.createElement("li");
    item.className = "voice-line";
    var tag = document.createElement("span");
    tag.className = "voice-tag";
    tag.textContent = role === "user" ? "YOU" : "CO-PILOT";
    var body = document.createElement("span");
    body.textContent = text;
    item.appendChild(tag);
    item.appendChild(body);
    list.appendChild(item);
    while (list.children.length > 6) {
      list.removeChild(list.firstChild);
    }
  }

  function speak(text, language) {
    if (!text || !global.speechSynthesis) {
      return;
    }
    try {
      global.speechSynthesis.cancel();
      var utterance = new global.SpeechSynthesisUtterance(text);
      utterance.lang = language === "ml" ? "ml-IN" : "en-IN";
      global.speechSynthesis.speak(utterance);
    } catch (err) {
      /* speech output is optional; the transcript is authoritative */
    }
  }

  function send(payload) {
    if (!state.ws || state.ws.readyState !== 1) {
      return false;
    }
    state.ws.send(JSON.stringify(payload));
    return true;
  }

  function handle(payload) {
    if (!payload || !payload.type) {
      return;
    }
    if (payload.type === "ready") {
      state.ready = true;
      state.mode = payload.mode;
      setMode(String(payload.mode || "local").toUpperCase());
      setStatus(
        payload.mode === "gemini"
          ? "GEMINI LIVE · SPEAK IN EN / മലയാളം / MANGLISH"
          : "LOCAL TOOL MODE · TYPE A COMMAND · " + String(payload.reason || "").toUpperCase()
      );
      return;
    }
    if (payload.type === "transcript") {
      appendLine(payload.role, payload.text);
      return;
    }
    if (payload.type === "co-pilot") {
      state.speaking = true;
      appendLine("co-pilot", payload.text);
      speak(payload.text, payload.language);
      return;
    }
    if (payload.type === "route") {
      state.turns += 1;
      appendLine(
        "co-pilot",
        "ROUTE · " +
          payload.origin +
          " → " +
          payload.destination +
          " · " +
          payload.minutes +
          " MIN"
      );
      setStatus(
        "VOICE ROUTE · " + payload.origin + " → " + payload.destination,
        "hazard"
      );
      global.dispatchEvent(new CustomEvent("kochi:voice-route", { detail: payload }));
      return;
    }
    if (payload.type === "tool") {
      appendLine("co-pilot", JSON.stringify(payload.result && payload.result.blocked || []));
      return;
    }
    if (payload.type === "interrupted") {
      state.muted = true;
      state.speaking = false;
      if (global.speechSynthesis) {
        global.speechSynthesis.cancel();
      }
      setStatus("BARGE-IN · LISTENING", "hazard");
      return;
    }
    if (payload.type === "notice" || payload.type === "error") {
      setStatus(String(payload.message || "VOICE LINK ERROR").toUpperCase(), "hazard");
    }
  }

  function connect() {
    if (state.ready) {
      return Promise.resolve();
    }
    if (state.opening) {
      return state.opening;
    }
    var scheme = global.location.protocol === "https:" ? "wss://" : "ws://";
    var ws = new WebSocket(scheme + global.location.host + "/api/v1/voice/bridge");
    state.ws = ws;
    state.opening = new Promise(function (resolve, reject) {
      ws.onopen = function () {
        send({ type: "start", language: state.language, vehicle: vehicle() });
      };
      ws.onmessage = function (event) {
        var payload = null;
        try {
          payload = JSON.parse(event.data);
        } catch (err) {
          return;
        }
        handle(payload);
        if (payload.type === "ready") {
          resolve();
        }
      };
      ws.onerror = function () {
        state.opening = null;
        setStatus("VOICE LINK FAILED · TYPED COMMANDS STILL WORK", "hazard");
        reject(new Error("voice link failed"));
      };
      ws.onclose = function () {
        state.ready = false;
        state.opening = null;
      };
    });
    return state.opening;
  }

  function sendText(text) {
    var value = String(text || "").trim();
    if (!value) {
      return Promise.resolve();
    }
    state.muted = false;
    return connect()
      .then(function () {
        send({ type: "text", text: value });
      })
      .catch(function () {
        setStatus("VOICE LINK UNAVAILABLE · CHECK CONNECTION", "hazard");
      });
  }

  function downsample(input, ratio) {
    var length = Math.floor(input.length / ratio);
    var output = new Int16Array(length);
    for (var i = 0; i < length; i += 1) {
      var start = Math.floor(i * ratio);
      var end = Math.min(input.length, Math.floor((i + 1) * ratio));
      var sum = 0;
      for (var j = start; j < end; j += 1) {
        sum += input[j];
      }
      var sample = end > start ? sum / (end - start) : 0;
      output[i] = Math.max(-1, Math.min(1, sample)) * 0x7fff;
    }
    return output;
  }

  function draw() {
    var canvas = el("voice-wave");
    if (!canvas) {
      return;
    }
    var ratio = global.devicePixelRatio || 1;
    var width = canvas.clientWidth || 480;
    var height = canvas.clientHeight || 56;
    if (canvas.width !== Math.round(width * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    var ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#F4F1EA";
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = "#B4AC9D";
    ctx.beginPath();
    ctx.moveTo(0, height / 2);
    ctx.lineTo(width, height / 2);
    ctx.stroke();

    ctx.strokeStyle = state.muted ? "#B4AC9D" : "#FF4500";
    ctx.lineWidth = 2;
    ctx.beginPath();
    if (state.analyser && state.drawing) {
      var data = new Uint8Array(state.analyser.fftSize);
      state.analyser.getByteTimeDomainData(data);
      for (var i = 0; i < data.length; i += 1) {
        var x = (i / (data.length - 1)) * width;
        var y = (data[i] / 255) * height;
        if (i === 0) {
          ctx.moveTo(x, y);
        } else {
          ctx.lineTo(x, y);
        }
      }
    } else {
      ctx.moveTo(0, height / 2);
      ctx.lineTo(width, height / 2);
    }
    ctx.stroke();
    if (state.drawing) {
      global.requestAnimationFrame(draw);
    }
  }

  function startMic() {
    setStatus("REQUESTING MICROPHONE…");
    if (!global.navigator.mediaDevices || !global.navigator.mediaDevices.getUserMedia) {
      setStatus("MIC UNAVAILABLE · TYPE A COMMAND", "hazard");
      return Promise.resolve(false);
    }
    return connect()
      .then(function () {
        return global.navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
        });
      })
      .then(function (stream) {
        state.stream = stream;
        var AudioCtx = global.AudioContext || global.webkitAudioContext;
        var ctx = new AudioCtx();
        state.ctx = ctx;
        state.source = ctx.createMediaStreamSource(stream);
        state.analyser = ctx.createAnalyser();
        state.analyser.fftSize = 1024;
        state.source.connect(state.analyser);
        state.processor = ctx.createScriptProcessor(2048, 1, 1);
        var ratio = ctx.sampleRate / 16000;
        state.processor.onaudioprocess = function (event) {
          if (!state.ready || state.muted || !state.ws || state.ws.readyState !== 1) {
            return;
          }
          var pcm = downsample(event.inputBuffer.getChannelData(0), ratio);
          state.ws.send(pcm.buffer);
        };
        state.source.connect(state.processor);
        state.processor.connect(ctx.destination);
        state.drawing = true;
        state.muted = false;
        setStatus("LISTENING · PCM 16 KHZ · NOT RECORDED");
        draw();
        return true;
      })
      .catch(function () {
        setStatus("MIC UNAVAILABLE · TYPE A COMMAND", "hazard");
        return false;
      });
  }

  function stopMic() {
    state.drawing = false;
    if (state.processor) {
      try {
        state.processor.disconnect();
      } catch (err) {
        /* already detached */
      }
      state.processor = null;
    }
    if (state.source) {
      try {
        state.source.disconnect();
      } catch (err) {
        /* already detached */
      }
      state.source = null;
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
    state.analyser = null;
    state.muted = false;
    setStatus("MIC OFF · TYPE A COMMAND", null);
    draw();
  }

  function interrupt() {
    state.muted = true;
    state.speaking = false;
    if (global.speechSynthesis) {
      global.speechSynthesis.cancel();
    }
    if (!send({ type: "interrupt" })) {
      setStatus("BARGE-IN · LINK IDLE", "hazard");
    }
  }

  function bind() {
    var form = el("voice-form");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var input = el("voice-text");
        var text = input ? input.value : "";
        if (input) {
          input.value = "";
        }
        sendText(text);
      });
    }
    var start = el("voice-start");
    if (start) {
      start.addEventListener("click", function () {
        if (state.stream) {
          stopMic();
          start.textContent = "START MIC";
        } else {
          startMic().then(function (ok) {
            start.textContent = ok ? "STOP MIC" : "START MIC";
          });
        }
      });
    }
    var barge = el("voice-interrupt");
    if (barge) {
      barge.addEventListener("click", interrupt);
    }
    draw();
  }

  global.KochiVoice = {
    state: state,
    connect: connect,
    sendText: sendText,
    interrupt: interrupt,
    startMic: startMic,
    stopMic: stopMic,
    handle: handle,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
