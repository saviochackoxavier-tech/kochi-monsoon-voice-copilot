/* Kochi Maritime Commute Forecaster - chart controller. */
(function () {
  "use strict";

  var state = {
    queryAt: new Date().toISOString(),
    map: null,
    layers: null,
    matrix: null,
    schedules: null,
    readings: null,
    mode: "online",
    snapshot: null,
    leafletPromise: null,
    lastComputeMs: null,
    lastComputeMode: null,
    computeToken: 0,
    settledComputeToken: 0,
  };
  window.__kochi = state;

  var HAZARD = "#FF4500";
  var INK = "#101010";
  var PAPER_FILL = "#F4F1EA";

  function el(id) {
    return document.getElementById(id);
  }

  function setStatus(text, tone) {
    var node = el("route-status");
    node.textContent = text;
    if (tone) {
      node.setAttribute("data-tone", tone);
    } else {
      node.removeAttribute("data-tone");
    }
  }

  async function getJSON(url) {
    var response = await fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) {
      throw new Error("HTTP " + response.status + " for " + url.split("?")[0]);
    }
    return response.json();
  }

  function fmt(value, digits) {
    var number = Number(value);
    if (!isFinite(number)) {
      return "--";
    }
    return number.toFixed(digits);
  }

  /* --------------------------------------------------------- connectivity */

  function ensureLeaflet() {
    if (typeof L !== "undefined") {
      return Promise.resolve();
    }
    if (state.leafletPromise) {
      return state.leafletPromise;
    }
    state.leafletPromise = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = "/vendor/leaflet.js";
      script.async = true;
      script.onload = function () {
        resolve();
      };
      script.onerror = function () {
        state.leafletPromise = null;
        reject(new Error("LEAFLET LOAD FAILED"));
      };
      document.head.appendChild(script);
    });
    return state.leafletPromise;
  }

  function selectedVehicle() {
    var node = el("vehicle");
    return node ? node.value : "suv";
  }

  function setModeUi(mode) {
    state.mode = mode;
    document.body.setAttribute("data-mode", mode === "online" ? "chart" : "squall");
    var link = el("network-mode");
    if (link) {
      link.textContent =
        mode === "online" ? "ONLINE" : mode === "squall" ? "SQUALL · SVG" : "OFFLINE";
      link.setAttribute("data-mode", mode);
    }
    var sync = el("sync-status");
    if (!sync) {
      return;
    }
    if (mode === "online") {
      sync.hidden = true;
      sync.textContent = "";
      // Drop any marks the SVG fallback drew during a squall: the live map
      // draws the same lines, and two copies would double every count.
      var squall = el("squall-map");
      if (squall) {
        squall.textContent = "";
      }
      return;
    }
    sync.hidden = false;
    sync.textContent =
      mode === "offline"
        ? "OFFLINE · CACHED TIDE/RAINFALL SNAPSHOT · ROUTES COMPUTE ON DEVICE"
        : "MONSOON SQUALL MODE · VECTOR ONLY · HEAVY MAP TILES STRIPPED";
  }

  function paintReadings(tide, rain) {
    el("tide-value").textContent = Number(tide.water_level_m).toFixed(2) + " m";
    el("rain-value").textContent = fmt(rain.rainfall_24h_mm, 1) + " mm";
    el("intensity-value").textContent = fmt(rain.intensity_mm_per_hr, 1) + " mm/h";
  }

  function renderSnapshotReadings(snapshot) {
    paintReadings(snapshot.tide || {}, snapshot.rainfall || {});
    var banner = el("degraded-banner");
    banner.hidden = false;
    banner.textContent =
      "OFFLINE SNAPSHOT · LAST SYNCED TIDE / RAINFALL · " + String(snapshot.generated_at || "");
  }

  async function offlineMatrix(origin, destination) {
    var snapshot = state.snapshot || (await KochiOffline.loadSnapshot());
    if (!snapshot) {
      throw new Error("NO CACHED SNAPSHOT · CONNECT ONCE TO SEED OFFLINE MODE");
    }
    state.snapshot = snapshot;
    var vehicle = selectedVehicle();
    var scope = KochiOffline.matrixScope(origin, vehicle);
    var cached = await KochiDB.getMatrix(scope, destination, snapshot.generated_at);
    if (cached) {
      return cached;
    }
    var matrix = KochiEngine.buildMatrix(snapshot, origin, destination, {
      vehicle: vehicle,
      amphibious: true,
    });
    KochiDB.putMatrix(scope, destination, snapshot.generated_at, matrix);
    return matrix;
  }

  function renderSluice(canal) {
    var bar = el("sluice-bar");
    if (!bar) {
      return;
    }
    var sluice = canal && canal.sluice ? canal.sluice : null;
    if (!sluice) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    var label = sluice.canal + " · " + sluice.gate;
    var lock = sluice.lock_in_min;
    var countdown;
    if (sluice.locked) {
      countdown = "LOCKED";
    } else if (lock === null || lock === undefined) {
      countdown = ">" + (sluice.horizon_min || 45) + " MIN";
    } else {
      countdown = lock + " MIN";
    }
    if (sluice.overflow && sluice.overflow_in_min !== null && sluice.overflow_in_min !== undefined) {
      label += " · OVERFLOW IN " + sluice.overflow_in_min + " MIN";
    }
    el("sluice-label").textContent = label;
    el("sluice-time").textContent = "GATE LOCKS " + countdown;
    var hazard = Boolean(
      sluice.overflow || sluice.locked || (lock !== null && lock !== undefined && lock <= 15)
    );
    bar.setAttribute("data-state", hazard ? "hazard" : "open");
  }

  function renderMultimodal(properties) {
    var summary = properties.summary || {};
    var line = el("multimodal-line");
    if (!line) {
      return;
    }
    if (summary.mode !== "amphibious") {
      line.hidden = true;
      line.textContent = "";
      return;
    }
    var transfers = (properties.amphibious || {}).transfers || [];
    var names = transfers.map(function (item) {
      return String(item.terminal).toUpperCase();
    });
    line.hidden = false;
    line.textContent =
      "WATER METRO · " +
      names.join(" → ") +
      " · CROSSING " +
      fmt(summary.water_minutes, 0) +
      " MIN · WAIT " +
      fmt(summary.wait_minutes, 0) +
      " MIN";
  }

  /* ------------------------------------------------------------- chart */

  function ellipse(cLat, cLon, rLat, rLon, steps) {
    var points = [];
    for (var i = 0; i <= steps; i += 1) {
      var angle = (i / steps) * Math.PI * 2;
      points.push([cLat + Math.sin(angle) * rLat, cLon + Math.cos(angle) * rLon]);
    }
    return points;
  }

  function drawChartFurniture(map) {
    var water = ellipse(9.995, 76.272, 0.016, 0.034, 48);
    L.polygon(water, {
      color: "#7E8C88",
      weight: 1,
      fillColor: "#DCE4E0",
      fillOpacity: 1,
      interactive: false,
      className: "chart-water",
    }).addTo(map);

    [1.45, 2.05].forEach(function (scale) {
      L.polyline(ellipse(9.995, 76.272, 0.016 * scale, 0.034 * scale, 44), {
        color: "#C4BCAE",
        weight: 0.7,
        dashArray: "3 5",
        interactive: false,
        className: "contour-line",
      }).addTo(map);
    });

    var lat;
    for (lat = 9.9; lat <= 10.06; lat += 0.04) {
      L.polyline([[lat, 76.22], [lat, 76.36]], {
        color: "#DCD5C7",
        weight: 0.6,
        dashArray: "1 5",
        interactive: false,
        className: "graticule",
      }).addTo(map);
    }
    var lon;
    for (lon = 76.22; lon <= 76.36; lon += 0.04) {
      L.polyline([[9.9, lon], [10.06, lon]], {
        color: "#DCD5C7",
        weight: 0.6,
        dashArray: "1 5",
        interactive: false,
        className: "graticule",
      }).addTo(map);
    }

    L.polyline([[9.942, 76.289], [9.9658, 76.2424]], {
      color: "#5A554D",
      weight: 1.1,
      dashArray: "8 4",
      interactive: false,
      className: "ferry-channel",
    }).addTo(map);
  }

  function initMap() {
    if (typeof L === "undefined") {
      return;
    }
    state.map = L.map("map", {
      zoomControl: false,
      attributionControl: false,
      minZoom: 11,
      maxZoom: 16,
      zoomAnimation: false,
      fadeAnimation: false,
      markerZoomAnimation: false,
    }).setView([9.985, 76.29], 13);
    L.control.zoom({ position: "bottomright" }).addTo(state.map);
    drawChartFurniture(state.map);
    state.layers = L.layerGroup().addTo(state.map);
    watchMapSize();
  }

  function watchMapSize() {
    // Leaflet caches the container size at init. The chart row can grow a few
    // pixels after that (readouts settle), and the map then projects on a size
    // the reader never sees; a later resize event would shift the whole chart.
    // Re-measure as soon as the container really changes.
    if (!state.map || typeof ResizeObserver === "undefined") {
      return;
    }
    if (state.mapResizeObserver) {
      state.mapResizeObserver.disconnect();
    }
    var pending = null;
    var settle = function () {
      pending = null;
      if (!state.map) {
        return;
      }
      state.map.invalidateSize({ animate: false, pan: false });
      if (window.KochiTwin) {
        // The twin canvas draws in container pixels: re-project it too.
        window.KochiTwin.state.drawKey = null;
        window.KochiTwin.draw();
      }
    };
    var schedule = function () {
      if (pending) {
        return;
      }
      pending = window.setTimeout(settle, 120);
    };
    state.mapResizeObserver = new ResizeObserver(schedule);
    state.mapResizeObserver.observe(state.map.getContainer());
    // The first measure can land before the chart row reaches its final
    // height; re-measure once the frame and the fonts have settled.
    window.requestAnimationFrame(settle);
    if (window.document.fonts && window.document.fonts.ready) {
      window.document.fonts.ready.then(settle).catch(function () {});
    }
    window.addEventListener("load", settle);
  }

  function renderMatrix(matrix) {
    if (!state.map || !state.layers) {
      return;
    }
    var features = matrix.features || [];
    // A poll that returns the same marks must not rebuild the SVG layer: a
    // redraw re-antialiases every stroke, and the chart must hold still.
    var signature = JSON.stringify(features);
    if (signature === state.matrixSignature) {
      return;
    }
    state.matrixSignature = signature;
    state.layers.clearLayers();
    var hazardCount = 0;
    var bounds = [];

    // Paint route first and hazard vectors last, so #FF4500 stays legible
    // wherever a corridor and a hazard bearing cross.
    var drawOrder = {
      route: 0,
      "water-leg": 1,
      direct: 2,
      "transfer-node": 3,
      node: 4,
      "hazard-vector": 5,
    };
    var ordered = features.slice().sort(function (first, second) {
      var a = drawOrder[first.properties && first.properties.kind];
      var b = drawOrder[second.properties && second.properties.kind];
      return (a === undefined ? 9 : a) - (b === undefined ? 9 : b);
    });

    ordered.forEach(function (feature) {
      var props = feature.properties || {};
      var geometry = feature.geometry || {};

      if (props.kind === "node") {
        var point = geometry.coordinates;
        var latlng = [point[1], point[0]];
        bounds.push(latlng);
        var marker = L.circleMarker(latlng, {
          radius: props.hazard ? 8 : 5,
          color: props.hazard ? HAZARD : INK,
          weight: props.hazard ? 2.5 : 1.5,
          fillColor: props.impassable ? HAZARD : "#F4F1EA",
          fillOpacity: props.impassable ? 0.95 : 1,
          className: "node-marker" + (props.hazard ? " node-hazard" : ""),
        }).addTo(state.layers);
        marker.bindTooltip(
          props.node + " · RISK " + fmt(props.risk_index, 2) + " · " + String(props.risk_level).toUpperCase(),
          { direction: "top", className: "chart-tooltip" }
        );
        // Names are drawn on the twin canvas; a second set here would double
        // them once a route is plotted.
      } else if (props.kind === "hazard-vector") {
        hazardCount += 1;
        var coords = geometry.coordinates.map(function (c) {
          return [c[1], c[0]];
        });
        L.polyline(coords, {
          color: HAZARD,
          weight: 3,
          opacity: 0.95,
          lineCap: "round",
          interactive: false,
          className: "hazard-vector",
        }).addTo(state.layers);
        L.circleMarker(coords[coords.length - 1], {
          radius: 2.6,
          color: HAZARD,
          fillColor: HAZARD,
          fillOpacity: 1,
          interactive: false,
          className: "hazard-tip",
        }).addTo(state.layers);
      } else if (props.kind === "route") {
        var routeCoords = geometry.coordinates.map(function (c) {
          return [c[1], c[0]];
        });
        routeCoords.forEach(function (latlng) {
          bounds.push(latlng);
        });
        L.polyline(routeCoords, {
          color: INK,
          weight: 3.5,
          opacity: 1,
          lineCap: "round",
          className: "route-line",
        }).addTo(state.layers);
      } else if (props.kind === "direct") {
        L.polyline(
          geometry.coordinates.map(function (c) {
            return [c[1], c[0]];
          }),
          {
            color: HAZARD,
            weight: 2,
            dashArray: "4 6",
            opacity: 0.9,
            interactive: false,
            className: "direct-line",
          }
        ).addTo(state.layers);
      } else if (props.kind === "water-leg") {
        var waterCoords = geometry.coordinates.map(function (c) {
          return [c[1], c[0]];
        });
        waterCoords.forEach(function (latlng) {
          bounds.push(latlng);
        });
        L.polyline(waterCoords, {
          color: INK,
          weight: 2.5,
          dashArray: "10 6",
          opacity: 0.95,
          lineCap: "butt",
          interactive: false,
          className: "water-line",
        }).addTo(state.layers);
      } else if (props.kind === "transfer-node") {
        var transferPoint = geometry.coordinates;
        var transferLatLng = [transferPoint[1], transferPoint[0]];
        bounds.push(transferLatLng);
        L.circleMarker(transferLatLng, {
          radius: 4,
          color: INK,
          weight: 2,
          fillColor: PAPER_FILL,
          fillOpacity: 1,
          interactive: false,
          className: "transfer-node",
        }).addTo(state.layers);
      }
    });

    el("hazard-count").textContent = String(hazardCount);
    if (bounds.length > 1) {
      // Fit once per set of marks: a repeating refresh must not nudge the
      // chart under the reader's eye.
      var key = bounds
        .map(function (b) { return b[0].toFixed(5) + "," + b[1].toFixed(5); })
        .join(";");
      if (key !== state.boundsKey) {
        state.boundsKey = key;
        state.map.fitBounds(bounds, { padding: [28, 28], animate: false });
      }
    }
  }

  function renderAdvisory(matrix) {
    var properties = matrix.properties || {};
    var summary = properties.summary || {};
    var tide = properties.tide || {};
    var rainfall = properties.rainfall || {};
    var vehicle = properties.vehicle || {};
    var hydro = properties.hydro || {};

    el("tide-value").textContent = Number(tide.water_level_m).toFixed(2) + " m";
    el("rain-value").textContent = fmt(rainfall.rainfall_24h_mm, 1) + " mm";
    el("intensity-value").textContent = fmt(rainfall.intensity_mm_per_hr, 1) + " mm/h";
    el("level-value").textContent = String(summary.level || "--").toUpperCase();

    if (!summary.reachable || summary.route_minutes === null || summary.route_minutes === undefined) {
      el("advisory-line").textContent =
        "NO WADING-SAFE CORRIDOR · " + String(vehicle.label || "VEHICLE").toUpperCase() +
        " LIMIT " + Number(vehicle.wading_mm || 0) + " MM";
    } else {
      el("advisory-line").textContent =
        String(summary.advisory || "") +
        " · " + summary.route_minutes + " MIN ADVISED" +
        (summary.detour_active ? " (DIRECT " + summary.direct_minutes + " MIN)" : "");
    }

    var list = el("avoided-list");
    list.textContent = "";
    var risks = {};
    (matrix.features || []).forEach(function (feature) {
      if (feature.properties && feature.properties.kind === "node") {
        risks[feature.properties.node] = feature.properties;
      }
    });
    (summary.avoided || []).forEach(function (name) {
      var item = document.createElement("li");
      var label = document.createElement("span");
      label.textContent = name.toUpperCase() + " · FLOODED";
      var value = document.createElement("span");
      value.textContent = fmt(risks[name] ? risks[name].risk_index : 0, 2);
      item.appendChild(label);
      item.appendChild(value);
      list.appendChild(item);
    });

    var clearance = el("clearance-note");
    if (clearance && vehicle.wading_mm) {
      clearance.textContent = hydro.reachable && hydro.safe
        ? "WADING LIMIT " +
          vehicle.wading_mm +
          " MM · PATH DRY · MARGIN " +
          Number(hydro.clearance_margin_mm || 0) +
          " MM"
        : "WADING LIMIT " +
          vehicle.wading_mm +
          " MM · NO SAFE CORRIDOR AT THIS LIMIT";
    }
    renderMultimodal(properties);
    renderSluice(properties.canal);

    var degraded = Boolean(tide.degraded || rainfall.degraded);
    var banner = el("degraded-banner");
    if (properties.offline) {
      banner.hidden = false;
      banner.textContent =
        "OFFLINE SNAPSHOT · CACHED TIDE / RAINFALL · " + String(properties.snapshot_at || "");
    } else {
      banner.hidden = !degraded;
    }
    el("timing-source").textContent =
      (summary.detour_active ? "DETOUR ACTIVE · " : "") + "STATIC FALLBACK TIMETABLE · VERIFY BEFORE DEPARTURE";
  }

  /* ---------------------------------------------------------- schedules */

  function renderSchedule(bodyId, payload) {
    var body = el(bodyId);
    body.textContent = "";
    (payload.departures || []).forEach(function (row) {
      var tr = document.createElement("tr");
      tr.dataset.departure = row.departure;
      tr.dataset.arrival = row.arrival;
      tr.dataset.service = payload.service;
      [
        row.departure,
        row.arrival,
        row.wait_min + " min",
        row.status,
      ].forEach(function (value) {
        var td = document.createElement("td");
        td.textContent = String(value);
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
  }

  async function loadSchedules(origin, destination) {
    var query = new URLSearchParams({ origin: origin, destination: destination, at: state.queryAt });
    var payloads = await Promise.all([
      getJSON("/api/v1/schedules/ksrtc?" + query.toString()),
      getJSON("/api/v1/schedules/watermetro?" + query.toString()),
    ]);
    state.schedules = { ksrtc: payloads[0], watermetro: payloads[1] };
    renderSchedule("ksrtc-body", payloads[0]);
    renderSchedule("metro-body", payloads[1]);
  }

  /* -------------------------------------------------------------- brief */

  function briefQuery(origin, destination) {
    // Same inputs as routeQuery: a brief must describe the route on screen.
    return new URLSearchParams({
      origin: origin,
      destination: destination,
      at: state.queryAt,
      vehicle: selectedVehicle(),
      amphibious: "1",
    }).toString();
  }

  async function prepareWhatsApp(origin, destination) {
    var response = await fetch("/api/v1/brief/whatsapp?" + briefQuery(origin, destination), {
      cache: "no-store",
    });
    if (!response.ok) {
      throw new Error("brief HTTP " + response.status);
    }
    var text = await response.text();
    var preview = el("whatsapp-preview");
    preview.textContent = text;
    preview.hidden = false;
    return text;
  }

  /* ---------------------------------------------------------- reporting */

  var reportPhoto = null;

  function setReportStatus(text, hazard) {
    var node = el("report-status");
    node.textContent = text;
    if (hazard) {
      node.setAttribute("data-tone", "hazard");
    } else {
      node.removeAttribute("data-tone");
    }
  }

  function openReport() {
    el("report-modal").hidden = false;
    setReportStatus("AWAITING REPORT");
    var card = el("report-modal").querySelector(".modal-card");
    if (card && card.focus) {
      card.focus();
    }
  }

  function closeReport() {
    el("report-modal").hidden = true;
    if (window.KochiTwin) {
      window.KochiTwin.draw();
    }
  }

  function setCoords(lat, lon) {
    el("report-lat").value = Number(lat).toFixed(6);
    el("report-lon").value = Number(lon).toFixed(6);
  }

  function locateMe() {
    if (!navigator.geolocation) {
      setReportStatus("GPS UNAVAILABLE · DEVICE HAS NO LOCATION SERVICE", true);
      return;
    }
    setReportStatus("ACQUIRING GPS FIX…");
    navigator.geolocation.getCurrentPosition(
      function (position) {
        setCoords(position.coords.latitude, position.coords.longitude);
        setReportStatus("GPS FIX LOCKED · ±" + Math.round(position.coords.accuracy || 0) + " M");
      },
      function (error) {
        var reason = error && error.code === 1 ? "DENIED" : "TIMEOUT";
        setReportStatus("GPS " + reason + " · ENABLE LOCATION TO PIN THE FLOOD", true);
      },
      { enableHighAccuracy: true, timeout: 8000, maximumAge: 0 }
    );
  }

  function fileToPhoto(file) {
    return new Promise(function (resolve, reject) {
      if (!file || !/^image\/(png|jpeg|webp)$/.test(file.type)) {
        reject(new Error("EVIDENCE MUST BE A PNG, JPEG OR WEBP PHOTO"));
        return;
      }
      var reader = new FileReader();
      reader.onerror = function () {
        reject(new Error("EVIDENCE PHOTO COULD NOT BE READ"));
      };
      reader.onload = function () {
        var image = new Image();
        image.onerror = function () {
          reject(new Error("EVIDENCE PHOTO COULD NOT BE DECODED"));
        };
        image.onload = function () {
          // A throw here would leave the promise pending and the form silent,
          // so every canvas step has to settle the photo or reject it.
          try {
            var max = 720;
            var scale = Math.min(1, max / Math.max(image.width || 1, image.height || 1));
            var canvas = document.createElement("canvas");
            canvas.width = Math.max(1, Math.round((image.width || 1) * scale));
            canvas.height = Math.max(1, Math.round((image.height || 1) * scale));
            canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
            resolve(canvas.toDataURL("image/jpeg", 0.72));
          } catch (error) {
            reject(new Error("EVIDENCE PHOTO COULD NOT BE COMPRESSED"));
          }
        };
        image.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  async function refreshClusterCount() {
    var payload = await getJSON("/api/v1/hazards/clusters");
    el("pin-count").textContent = String(payload.confirmed || 0);
  }

  async function submitReport() {
    var reporter = el("report-reporter").value.trim();
    var depthNode = document.querySelector('input[name="depth"]:checked');
    var lat = parseFloat(el("report-lat").value);
    var lon = parseFloat(el("report-lon").value);

    if (!/^[A-Za-z0-9_.-]{3,40}$/.test(reporter)) {
      setReportStatus("CALLSIGN MUST BE 3-40 LETTERS, DIGITS, DOT, DASH OR UNDERSCORE", true);
      return;
    }
    if (!isFinite(lat) || !isFinite(lon)) {
      setReportStatus("GPS FIX REQUIRED · LOCK YOUR LOCATION FIRST", true);
      return;
    }
    if (!reportPhoto) {
      setReportStatus("EVIDENCE PHOTO REQUIRED", true);
      return;
    }

    setReportStatus("TRANSMITTING REPORT…");
    try {
      var response = await fetch("/api/v1/hazards/reports", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          lat: lat,
          lon: lon,
          depth_class: depthNode ? depthNode.value : "knee",
          reporter: reporter,
          photo: reportPhoto,
        }),
      });
      var body = await response.json().catch(function () {
        return {};
      });
      if (!response.ok) {
        var detail = body && body.detail ? String(body.detail) : "HTTP " + response.status;
        setReportStatus("REPORT REJECTED · " + detail.toUpperCase(), true);
        return;
      }

      var corroborations = Number(body.corroborations || 1);
      setReportStatus(
        "REPORT LOGGED · " +
          corroborations +
          " CORROBORATION" +
          (corroborations === 1 ? "" : "S") +
          (body.confirmed ? " · CORRIDOR RE-WEIGHTED" : " · 1 MORE PIN TO RE-WEIGHT")
      );
      reportPhoto = null;
      el("report-photo").value = "";
      el("photo-name").textContent = "NO FILE SELECTED";
      refreshClusterCount().catch(function () {});
      computeRoute();
    } catch (error) {
      setReportStatus("REPORT FAILED · " + String(error.message).toUpperCase(), true);
    }
  }

  /* --------------------------------------------------------------- boot */

  async function refreshReadings() {
    var payloads = await Promise.all([getJSON("/api/v1/tide/live"), getJSON("/api/v1/rainfall/now")]);
    state.readings = { tide: payloads[0], rainfall: payloads[1] };
    paintReadings(payloads[0], payloads[1]);
    el("degraded-banner").hidden = !(payloads[0].degraded || payloads[1].degraded);
  }

  function routeQuery(origin, destination) {
    return new URLSearchParams({
      origin: origin,
      destination: destination,
      vehicle: selectedVehicle(),
      amphibious: "1",
    }).toString();
  }

  async function computeRoute(event) {
    if (event) {
      event.preventDefault();
    }
    var origin = el("origin").value.trim();
    var destination = el("destination").value.trim();
    if (!origin || !destination) {
      setStatus("QUERY FAILED · ORIGIN AND DESTINATION REQUIRED", "hazard");
      return;
    }

    setStatus("PLOTTING FLOOD-SAFE ROUTE…");
    var token = ++state.computeToken;
    var started = (window.performance || Date).now();
    try {
      var matrix;
      if (state.mode !== "online") {
        matrix = await offlineMatrix(origin, destination);
      } else {
        try {
          matrix = await getJSON("/api/v1/risk/matrix?" + routeQuery(origin, destination));
          KochiOffline.rememberMatrix(origin, destination, matrix, selectedVehicle());
        } catch (networkError) {
          setModeUi(navigator.onLine === false ? "offline" : "squall");
          matrix = await offlineMatrix(origin, destination);
        }
      }

      if (token !== state.computeToken) {
        return;
      }
      state.matrix = matrix;
      if (state.mode === "online" && state.map) {
        renderMatrix(matrix);
      } else if (window.KochiEngine) {
        KochiEngine.renderSvg(el("squall-map"), matrix);
      }
      renderAdvisory(matrix);

      el("download-pdf").href = "/api/v1/brief/pdf?" + briefQuery(origin, destination);
      el("download-pdf").setAttribute(
        "download",
        "kochi_hazard_brief_" + origin.toLowerCase().replace(/\s+/g, "_") + ".pdf"
      );

      if (state.mode === "online") {
        await loadSchedules(origin, destination);
        if (token !== state.computeToken) {
          return;
        }
      } else if (window.KochiEngine) {
        var offlineSchedules = KochiEngine.schedules(state.queryAt, origin, destination);
        state.schedules = offlineSchedules;
        renderSchedule("ksrtc-body", offlineSchedules.ksrtc);
        renderSchedule("metro-body", offlineSchedules.watermetro);
      }

      var summary = matrix.properties.summary;
      var degraded = Boolean(matrix.properties.tide.degraded || matrix.properties.rainfall.degraded);
      state.lastComputeMs = Math.round((window.performance || Date).now() - started);
      state.lastComputeMode = state.mode;
      setStatus(
        "ROUTE COMPUTED · " +
          summary.advisory +
          (state.mode !== "online" ? " · OFFLINE SNAPSHOT" : degraded ? " · CACHED READINGS" : ""),
        summary.detour_active ? "hazard" : null
      );
    } catch (error) {
      if (token === state.computeToken) {
        state.lastComputeMs = null;
        setStatus("QUERY FAILED · " + error.message, "hazard");
      }
    } finally {
      if (token === state.computeToken) {
        state.settledComputeToken = token;
      }
    }
  }

  async function handleOnline() {
    var snapshot = await KochiOffline.syncNow();
    if (snapshot) {
      state.snapshot = snapshot;
    }
    setModeUi("online");
    try {
      await ensureLeaflet();
    } catch (error) {
      setModeUi("squall");
    }
    if (window.L && !state.map) {
      initMap();
    }
    refreshReadings().catch(function () {});
    refreshClusterCount().catch(function () {});
    if (state.matrix) {
      await computeRoute();
      setStatus("CACHE RESYNCED · FRESH TIDE SNAPSHOT");
    } else {
      setStatus("CACHE RESYNCED · FRESH TIDE SNAPSHOT");
    }
  }

  async function boot() {
    bindEvents();

    KochiOffline.register()
      .then(function () {
        return KochiOffline.loadSnapshot();
      })
      .then(function (snapshot) {
        if (snapshot && !state.snapshot) {
          state.snapshot = snapshot;
          // A live matrix computed while the cached snapshot was loading is fresher.
          if (!state.matrix) {
            renderSluice(snapshot.canal);
          }
        }
      })
      .catch(function () {});

    var mode = await KochiOffline.detectMode();
    // A probe can resolve from the worker cache while the radio is gone.
    if (navigator.onLine === false) {
      mode = "offline";
    }
    setModeUi(mode);

    if (mode === "online") {
      // Map work is deferred past the first paint: the chart text is the LCP,
      // and Leaflet is 150 KB of main-thread work a phone should not pay first.
      refreshReadings().catch(function () {
        el("degraded-banner").hidden = false;
      });
      refreshClusterCount().catch(function () {});
      var startMap = function () {
        ensureLeaflet()
          .then(function () {
            if (window.L && !state.map) {
              initMap();
              if (state.matrix) {
                renderMatrix(state.matrix);
              }
            }
          })
          .catch(function () {
            setModeUi("squall");
          });
      };
      if (window.requestIdleCallback) {
        window.requestIdleCallback(startMap, { timeout: 1200 });
      } else {
        window.setTimeout(startMap, 300);
      }
      return;
    }

    var snapshot = await KochiOffline.loadSnapshot();
    state.snapshot = snapshot;
    if (!snapshot) {
      setStatus("OFFLINE · NO CACHED SNAPSHOT · CONNECT ONCE TO SEED", "hazard");
      return;
    }
    renderSnapshotReadings(snapshot);
    renderSluice(snapshot.canal);
    await computeRoute();
  }

  function bindEvents() {
    el("query-form").addEventListener("submit", computeRoute);
    el("prep-whatsapp").addEventListener("click", function () {
      prepareWhatsApp(el("origin").value.trim(), el("destination").value.trim()).catch(function (error) {
        setStatus("BRIEF FAILED · " + error.message, "hazard");
      });
    });
    el("vehicle").addEventListener("change", function () {
      if (state.matrix) {
        computeRoute();
      }
    });
    window.addEventListener("offline", function () {
      setModeUi("offline");
    });
    window.addEventListener("online", function () {
      handleOnline().catch(function () {});
    });
    window.addEventListener("kochi:synced", function (event) {
      if (event.detail) {
        state.snapshot = event.detail;
      }
    });

    // A voice tool call drives the chart, never the other way around.
    window.addEventListener("kochi:voice-route", function (event) {
      var detail = event.detail || {};
      if (detail.origin) {
        el("origin").value = detail.origin;
      }
      if (detail.destination) {
        el("destination").value = detail.destination;
      }
      if (detail.vehicle) {
        el("vehicle").value = detail.vehicle;
      }
      computeRoute();
    });

    // A confirmed microburst is relayed as a mesh delta; repaint the reroute.
    window.addEventListener("kochi:acoustic-microburst", function () {
      if (state.matrix) {
        computeRoute();
      }
    });

    // A gauge stem change or a submerged echo re-weights the same edges.
    window.addEventListener("kochi:gauge-update", function () {
      if (state.matrix) {
        computeRoute();
      }
    });
    window.addEventListener("kochi:sonar-hazard", function () {
      if (state.matrix) {
        computeRoute();
      }
    });

    el("open-report").addEventListener("click", openReport);
    el("close-report").addEventListener("click", closeReport);
    el("cancel-report").addEventListener("click", closeReport);
    el("report-modal").addEventListener("click", function (event) {
      if (event.target.getAttribute("data-close") === "1") {
        closeReport();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !el("report-modal").hidden) {
        closeReport();
      }
    });
    el("locate-me").addEventListener("click", locateMe);
    el("report-photo").addEventListener("change", function () {
      var files = el("report-photo").files;
      var file = files && files[0];
      reportPhoto = null;
      if (!file) {
        return;
      }
      setReportStatus("COMPRESSING EVIDENCE…");
      fileToPhoto(file)
        .then(function (dataUrl) {
          reportPhoto = dataUrl;
          el("photo-name").textContent = String(file.name || "PHOTO").toUpperCase();
          setReportStatus("EVIDENCE ATTACHED · " + Math.round(dataUrl.length / 1024) + " KB");
        })
        .catch(function (error) {
          setReportStatus(String(error.message).toUpperCase(), true);
        });
    });
    el("submit-report").addEventListener("click", submitReport);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
