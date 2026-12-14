/* Digital twin timeline: scrub the next 45 minutes of flood propagation.
 *
 * Frames come from /api/v1/twin/forecast (server physics); offline the component
 * projects locally from the cached snapshot and says so. Vectors are drawn on a
 * transparent canvas over the chart for both the Leaflet map and the squall SVG.
 */
(function (global) {
  "use strict";

  var HAZARD = "#FF4500";
  var INK = "#101010";
  var INK_SOFT = "#4B4740";
  var PAPER = "#F4F1EA";

  var state = {
    forecast: null,
    minute: 0,
    playing: false,
    source: null,
    framesDrawn: 0,
    raf: null,
    last: 0,
    speed: 9, // minutes per second of playback
    canvas: null,
    retry: 0,
    retryTimer: null,
  };

  function scheduleDraw() {
    if (state.retryTimer || state.retry >= 60) {
      return;
    }
    state.retryTimer = global.setTimeout(function () {
      state.retryTimer = null;
      state.retry += 1;
      draw();
    }, 300);
  }

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("twin-status");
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

  function graphNodes() {
    var snapshot = global.__kochi && global.__kochi.snapshot;
    if (!snapshot || !snapshot.graph) {
      return null;
    }
    var nodes = {};
    snapshot.graph.nodes.forEach(function (node) {
      nodes[node.name] = node;
    });
    return nodes;
  }

  function leafletProjector(nodes) {
    var kochi = global.__kochi || {};
    var map = kochi.map;
    if (!map || kochi.mode !== "online") {
      return null;
    }
    var canvas = state.canvas;
    var rect = canvas.getBoundingClientRect();
    var mapRect = map.getContainer().getBoundingClientRect();
    return function (lon, lat) {
      var point = map.latLngToContainerPoint([lat, lon]);
      return { x: point.x + mapRect.left - rect.left, y: point.y + mapRect.top - rect.top };
    };
  }

  function svgProjector(nodes) {
    var svg = document.getElementById("squall-map");
    var canvas = state.canvas;
    if (!svg || !canvas) {
      return null;
    }
    var names = Object.keys(nodes);
    if (!names.length) {
      return null;
    }
    var lons = names.map(function (name) {
      return nodes[name].lon;
    });
    var lats = names.map(function (name) {
      return nodes[name].lat;
    });
    var padLon = 0.02;
    var padLat = 0.012;
    var x0 = Math.min.apply(null, lons) - padLon;
    var x1 = Math.max.apply(null, lons) + padLon;
    var y0 = Math.min.apply(null, lats) - padLat;
    var y1 = Math.max.apply(null, lats) + padLat;
    var viewW = 800;
    var viewH = 600;
    var scale = Math.min(viewW / (x1 - x0), viewH / (y1 - y0));
    var offsetX = (viewW - (x1 - x0) * scale) / 2;
    var offsetY = (viewH - (y1 - y0) * scale) / 2;
    var svgRect = svg.getBoundingClientRect();
    var canvasRect = canvas.getBoundingClientRect();
    var fit = Math.min(svgRect.width / viewW, svgRect.height / viewH);
    var left = svgRect.left + (svgRect.width - viewW * fit) / 2;
    var top = svgRect.top + (svgRect.height - viewH * fit) / 2;
    return function (lon, lat) {
      var sx = offsetX + (lon - x0) * scale;
      var sy = offsetY + (y1 - lat) * scale;
      return { x: left + sx * fit - canvasRect.left, y: top + sy * fit - canvasRect.top };
    };
  }

  function projector(nodes) {
    return leafletProjector(nodes) || svgProjector(nodes);
  }

  function interpolate() {
    var frames = state.forecast && state.forecast.frames;
    if (!frames || !frames.length) {
      return null;
    }
    var minute = state.minute;
    var lower = frames[0];
    var upper = frames[frames.length - 1];
    for (var i = 0; i < frames.length; i += 1) {
      if (frames[i].minute <= minute) {
        lower = frames[i];
      }
      if (frames[i].minute >= minute) {
        upper = frames[i];
        break;
      }
    }
    var span = upper.minute - lower.minute;
    var t = span === 0 ? 0 : Math.max(0, Math.min(1, (minute - lower.minute) / span));
    var depths = {};
    Object.keys(lower.nodes).forEach(function (name) {
      var a = Number(lower.nodes[name] || 0);
      var b = Number(upper.nodes[name] || a);
      depths[name] = Math.round(a + (b - a) * t);
    });
    return { lower: lower, upper: upper, t: t, depths: depths };
  }

  function draw() {
    var canvas = state.canvas;
    if (!canvas) {
      return;
    }
    // The report form covers the chart; hold the last frame while it is open
    // so the marks under the reader do not move mid-form.
    var modal = document.getElementById("report-modal");
    if (modal && !modal.hidden) {
      return;
    }
    var nodes = graphNodes();
    if (!nodes) {
      scheduleDraw();
      return;
    }
    var projection = projector(nodes);
    if (!projection) {
      scheduleDraw();
      return;
    }
    state.retry = 0;
    var ratio = global.devicePixelRatio || 1;
    var width = canvas.clientWidth || 640;
    var height = canvas.clientHeight || 360;
    if (canvas.width !== Math.round(width * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    var frame = interpolate();
    if (!frame) {
      // No frame yet: keep the last drawing instead of flashing the map.
      return;
    }
    // Repaint only when the picture really changes. A quiet refresh that moves
    // a crest by a fraction of a millimetre must not redraw the chart.
    var key = [
      Math.round(state.minute * 10),
      Math.round(width),
      Math.round(height),
      frame.lower.crest.node,
      Math.round(frame.lower.crest.depth_mm * 2),
      Object.keys(frame.depths).sort().map(function (name) {
        return name + ":" + Math.round(frame.depths[name] * 2);
      }).join(","),
      (frame.lower.vectors || []).map(function (vector) {
        return vector.node + ">" + vector.to_node + ":" + Math.round(vector.delta_mm * 2);
      }).sort().join(","),
    ].join("|");
    if (key === state.drawKey) {
      return;
    }
    state.drawKey = key;

    var ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    state.framesDrawn += 1;

    Object.keys(nodes).forEach(function (name) {
      var point = projection(nodes[name].lon, nodes[name].lat);
      var depth = Number(frame.depths[name] || 0);
      ctx.beginPath();
      ctx.arc(point.x, point.y, depth >= 220 ? 5 : 3.5, 0, Math.PI * 2);
      ctx.fillStyle = depth >= 220 ? HAZARD : PAPER;
      ctx.strokeStyle = depth >= 220 ? HAZARD : INK;
      ctx.lineWidth = 1.5;
      ctx.fill();
      ctx.stroke();
      // A chart names its soundings; the label is part of the mark. A name
      // near the right edge is drawn to the left of its mark, so a narrow
      // phone frame never cuts the last letters off.
      var label = String(name).toUpperCase();
      ctx.font = "9px ui-monospace, Consolas, monospace";
      var labelWidth = ctx.measureText(label).width;
      var labelX = point.x + 7;
      if (labelX + labelWidth > width - 6) {
        labelX = Math.max(6, point.x - 7 - labelWidth);
      }
      ctx.textAlign = "left";
      ctx.lineWidth = 3;
      ctx.strokeStyle = PAPER;
      ctx.strokeText(label, labelX, point.y + 3);
      ctx.fillStyle = INK;
      ctx.fillText(label, labelX, point.y + 3);
    });

    var vectors = frame.lower.vectors || [];
    vectors.forEach(function (vector) {
      var from = projection(vector.from[0], vector.from[1]);
      var to = projection(vector.to[0], vector.to[1]);
      var growth = Math.max(0.35, Math.min(1, vector.delta_mm / 40));
      var dx = to.x - from.x;
      var dy = to.y - from.y;
      var length = Math.hypot(dx, dy) || 1;
      var reach = 0.55 + 0.4 * growth + 0.05 * frame.t;
      var tipX = from.x + dx * reach;
      var tipY = from.y + dy * reach;
      ctx.beginPath();
      ctx.moveTo(from.x, from.y);
      ctx.lineTo(tipX, tipY);
      ctx.strokeStyle = HAZARD;
      ctx.lineWidth = 2;
      ctx.lineCap = "round";
      ctx.stroke();
      var angle = Math.atan2(dy, dx);
      ctx.beginPath();
      ctx.moveTo(tipX, tipY);
      ctx.lineTo(tipX - 7 * Math.cos(angle - 0.5), tipY - 7 * Math.sin(angle - 0.5));
      ctx.lineTo(tipX - 7 * Math.cos(angle + 0.5), tipY - 7 * Math.sin(angle + 0.5));
      ctx.closePath();
      ctx.fillStyle = HAZARD;
      ctx.fill();
    });

    var crest = frame.lower.crest || { node: "--", depth_mm: 0 };
    var crestNode = nodes[crest.node];
    if (crestNode) {
      var ring = projection(crestNode.lon, crestNode.lat);
      ctx.beginPath();
      ctx.arc(ring.x, ring.y, 10, 0, Math.PI * 2);
      ctx.strokeStyle = HAZARD;
      ctx.lineWidth = 2;
      ctx.setLineDash([3, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    ctx.fillStyle = INK;
    ctx.font = "10px ui-monospace, Consolas, monospace";
    ctx.fillText(
      "T+" + String(Math.round(state.minute)).padStart(2, "0") + " MIN",
      10,
      16
    );
    ctx.fillStyle = HAZARD;
    ctx.fillText(
      "CREST " + String(crest.node).toUpperCase() + " " + crest.depth_mm + " MM",
      10,
      30
    );
    // Source line sits under the crest readout, not on the map footer where
    // the chart stamp and the bottom labels share the same strip.
    ctx.fillStyle = INK_SOFT;
    ctx.fillText(
      (state.source === "local" ? "LOCAL PROJECTION" : "SERVER TWIN") +
        " · " +
        vectors.length +
        " VECTORS",
      10,
      44
    );
  }

  function readout(frame) {
    var node = el("twin-readout");
    if (!node || !frame) {
      return;
    }
    var crest = frame.lower.crest || { node: "--", depth_mm: 0 };
    node.textContent =
      "T+" +
      String(Math.round(state.minute)).padStart(2, "0") +
      " MIN · CREST " +
      String(crest.node).toUpperCase() +
      " " +
      crest.depth_mm +
      " MM · CANAL HEAD " +
      Number(frame.lower.canal_head_mm || 0).toFixed(0) +
      " MM · " +
      (frame.lower.locked ? "GATES LOCKED" : "GATES OPEN");
  }

  function setMinute(minute, options) {
    var horizon = state.forecast ? state.forecast.horizon_min : 45;
    var value = Math.max(0, Math.min(horizon, Number(minute) || 0));
    state.minute = value;
    var range = el("twin-minute");
    if (range && !(options && options.fromRange)) {
      range.value = String(Math.round(value));
    }
    var frame = interpolate();
    if (frame) {
      readout(frame);
    }
    draw();
  }

  function stop() {
    state.playing = false;
    var button = el("twin-play");
    if (button) {
      button.textContent = "PLAY 45 MIN";
    }
    if (state.raf) {
      global.cancelAnimationFrame(state.raf);
      state.raf = null;
    }
  }

  function tick(now) {
    if (!state.playing) {
      return;
    }
    var delta = state.last ? (now - state.last) / 1000 : 0;
    state.last = now;
    var horizon = state.forecast ? state.forecast.horizon_min : 45;
    var next = state.minute + delta * state.speed;
    if (next > horizon) {
      next = 0;
    }
    setMinute(next);
    state.raf = global.requestAnimationFrame(tick);
  }

  function play() {
    if (!state.forecast) {
      return;
    }
    if (state.playing) {
      stop();
      return;
    }
    state.playing = true;
    state.last = 0;
    var button = el("twin-play");
    if (button) {
      button.textContent = "PAUSE TWIN";
    }
    state.raf = global.requestAnimationFrame(tick);
  }

  function localForecast() {
    var snapshot = global.__kochi && global.__kochi.snapshot;
    if (!snapshot || !snapshot.graph || !snapshot.hydro) {
      return null;
    }
    var nodes = snapshot.graph.nodes;
    var base = snapshot.hydro.depths_mm || {};
    var rain = Number((snapshot.rainfall || {}).rainfall_24h_mm || 0);
    var growth = Math.max(0.5, rain / 40);
    var frames = [];
    for (var minute = 0; minute <= 45; minute += 5) {
      var depths = {};
      nodes.forEach(function (node) {
        var rise = Math.round(Math.min(400, minute * growth * 0.8 * Number(node.susceptibility || 0.4)));
        depths[node.name] = Math.min(900, Number(base[node.name] || 0) + rise);
      });
      frames.push({ minute: minute, nodes: depths, vectors: [], crest: null, canal_head_mm: 0, locked: false });
    }
    for (var i = 0; i < frames.length; i += 1) {
      var following = frames[Math.min(i + 1, frames.length - 1)].nodes;
      var vectors = [];
      Object.keys(frames[i].nodes).forEach(function (name) {
        var best = null;
        Object.keys(following).forEach(function (other) {
          if (other === name) {
            return;
          }
          var rise = following[other] - frames[i].nodes[other];
          if (!best || rise > best.rise) {
            best = { name: other, rise: rise };
          }
        });
        if (best && best.rise > 0) {
          var edge = (snapshot.graph.edges || []).some(function (pair) {
            return (pair[0] === name && pair[1] === best.name) || (pair[1] === name && pair[0] === best.name);
          });
          if (edge) {
            vectors.push({
              node: name,
              to_node: best.name,
              from: [snapshot.graph.nodes.filter(function (n) { return n.name === name; })[0].lon, snapshot.graph.nodes.filter(function (n) { return n.name === name; })[0].lat],
              to: [snapshot.graph.nodes.filter(function (n) { return n.name === best.name; })[0].lon, snapshot.graph.nodes.filter(function (n) { return n.name === best.name; })[0].lat],
              delta_mm: best.rise,
              depth_mm: frames[i].nodes[name],
            });
          }
        }
      });
      frames[i].vectors = vectors;
      var crestName = Object.keys(frames[i].nodes).reduce(function (a, b) {
        return frames[i].nodes[a] >= frames[i].nodes[b] ? a : b;
      });
      frames[i].crest = { node: crestName, depth_mm: frames[i].nodes[crestName] };
    }
    return {
      horizon_min: 45,
      step_min: 5,
      frames: frames,
      crest: { node: frames[frames.length - 1].crest.node, depth_mm: frames[frames.length - 1].crest.depth_mm, minute: 45 },
      vectors_total: frames.reduce(function (total, frame) { return total + frame.vectors.length; }, 0),
    };
  }

  function online() {
    var kochi = global.__kochi || {};
    return (
      global.navigator.onLine !== false && kochi.mode !== "offline" && kochi.mode !== "squall"
    );
  }

  function useLocal() {
    var local = localForecast();
    if (!local) {
      setStatus("TWIN UNAVAILABLE · PLOT A ROUTE FIRST", "hazard");
      return null;
    }
    state.forecast = local;
    state.source = "local";
    setStatus("TWIN · LOCAL PROJECTION · OFFLINE", null);
    setMinute(state.minute);
    return local;
  }

  function load() {
    if (!online()) {
      return Promise.resolve(useLocal());
    }
    return global
      .fetch("/api/v1/twin/forecast?minutes=45", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("twin HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (payload) {
        if (payload.offline || !payload.frames || !payload.frames.length) {
          return useLocal();
        }
        state.forecast = payload;
        state.source = "server";
        setStatus("TWIN · SERVER FORECAST · " + payload.vectors_total + " VECTORS");
        setMinute(state.minute);
        return payload;
      })
      .catch(function () {
        return useLocal();
      });
  }

  function bind() {
    state.canvas = el("twin-canvas");
    var range = el("twin-minute");
    if (range) {
      range.addEventListener("input", function () {
        setMinute(Number(range.value), { fromRange: true });
      });
    }
    var button = el("twin-play");
    if (button) {
      button.addEventListener("click", play);
    }
    global.addEventListener("kochi:synced", function () {
      load();
    });
    global.addEventListener("resize", function () {
      draw();
    });
    draw();
    load();
  }

  global.KochiTwin = {
    state: state,
    load: load,
    setMinute: setMinute,
    play: play,
    stop: stop,
    draw: draw,
    mount: bind,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})(window);
