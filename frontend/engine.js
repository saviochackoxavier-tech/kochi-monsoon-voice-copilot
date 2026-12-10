/* Kochi Maritime Commute Forecaster - offline routing engine + SVG chart.
 *
 * This mirrors app/core/graph.py and app/services/risk_service.py so a cached
 * snapshot produces the same advised corridor, timings and hazard vectors
 * without a network round trip.
 */
(function (global) {
  "use strict";

  var HAZARD = "#FF4500";
  var INK = "#101010";
  var INK_SOFT = "#4B4740";
  var RULE = "#B4AC9D";
  var PAPER = "#F4F1EA";
  var WATER = "#E3E7E2";
  var EARTH_RADIUS_M = 6371008.8;
  var SVG_NS = "http://www.w3.org/2000/svg";

  var KSRTC = {
    service: "KSRTC LOW FLOOR",
    operator: "Kerala State Road Transport Corporation",
    corridor: "Edappally Depot - Thevara",
    first: "05:40",
    interval_min: 20,
    travel_min: 45,
    departures_shown: 3,
  };

  var WATER_METRO = {
    service: "WATER METRO",
    operator: "Kochi Water Metro Ltd",
    corridor: "Thevara Terminal - Ernakulam Jetty",
    first: "06:00",
    interval_min: 30,
    travel_min: 18,
    departures_shown: 3,
  };

  function clamp(value, low, high) {
    return Math.max(low, Math.min(high, value));
  }

  /* Python's round() is banker's rounding; match it so timings are identical. */
  function pyRound(value, digits) {
    var factor = Math.pow(10, digits);
    var scaled = value * factor;
    var floor = Math.floor(scaled);
    var diff = scaled - floor;
    var rounded;
    if (diff > 0.5) {
      rounded = floor + 1;
    } else if (diff < 0.5) {
      rounded = floor;
    } else {
      rounded = floor % 2 === 0 ? floor : floor + 1;
    }
    return rounded / factor;
  }

  function key(value) {
    return String(value == null ? "" : value)
      .trim()
      .toLowerCase()
      .replace(/\s+/g, " ");
  }

  function indexGraph(graph) {
    var nodes = {};
    (graph.nodes || []).forEach(function (node) {
      nodes[node.name] = node;
    });
    var adjacency = {};
    Object.keys(nodes).forEach(function (name) {
      adjacency[name] = [];
    });
    (graph.edges || []).forEach(function (edge) {
      var a = edge[0];
      var b = edge[1];
      var minutes = Number(edge[2]);
      if (!adjacency[a] || !adjacency[b]) {
        return;
      }
      adjacency[a].push([b, minutes]);
      adjacency[b].push([a, minutes]);
    });
    return { nodes: nodes, adjacency: adjacency };
  }

  function resolveNode(index, name) {
    var wanted = key(name);
    var aliases = index.aliases || {};
    var canonical = aliases[wanted];
    if (!canonical) {
      Object.keys(index.nodes).some(function (candidate) {
        if (candidate.toLowerCase() === wanted) {
          canonical = candidate;
          return true;
        }
        return false;
      });
    }
    if (!canonical || !index.nodes[canonical]) {
      throw new Error("'" + name + "' IS NOT A CHARTED NODE");
    }
    return index.nodes[canonical];
  }

  function riskLevel(index, thresholds) {
    if (index >= thresholds.impassable) {
      return "severe";
    }
    if (index >= thresholds.hazard) {
      return "high";
    }
    if (index >= 0.5) {
      return "moderate";
    }
    return "low";
  }

  function riskTable(snapshot, index) {
    var model = snapshot.risk_model;
    var tide = Number(snapshot.tide.water_level_m);
    var rain = Number(snapshot.rainfall.rainfall_24h_mm);
    var tideComponent = clamp(
      (tide - model.tide_base_m) / model.tide_span_m,
      0,
      model.tide_clamp
    );
    var rainComponent = clamp(rain / model.rain_span_mm, 0, model.rain_clamp);
    var risks = {};
    Object.keys(index.nodes).forEach(function (name) {
      var node = index.nodes[name];
      var value =
        model.susceptibility * Number(node.susceptibility) +
        model.tide * tideComponent +
        model.rain * rainComponent;
      risks[name] = pyRound(clamp(value, 0, 1), 4);
    });
    return risks;
  }

  function waterloggingPenalties(snapshot) {
    var model = snapshot.risk_model;
    var penalties = {};
    var overlay = snapshot.waterlogging || {};
    Object.keys(overlay).forEach(function (name) {
      var value = Number((overlay[name] || {}).index);
      if (isFinite(value) && value >= model.waterlogging_floor) {
        penalties[name] = pyRound(1 + model.waterlogging_factor * value * value, 3);
      }
    });
    return penalties;
  }

  function shortestPath(index, start, end, blocked, risks, penalties) {
    if (start === end) {
      return { path: [start], minutes: 0 };
    }
    var dist = {};
    var previous = {};
    var settled = {};
    var queue = [{ cost: 0, node: start }];
    dist[start] = 0;

    while (queue.length) {
      var bestAt = 0;
      for (var i = 1; i < queue.length; i += 1) {
        var candidate = queue[i];
        var current = queue[bestAt];
        if (
          candidate.cost < current.cost ||
          (candidate.cost === current.cost && candidate.node < current.node)
        ) {
          bestAt = i;
        }
      }
      var item = queue.splice(bestAt, 1)[0];
      if (settled[item.node]) {
        continue;
      }
      settled[item.node] = true;
      if (item.node === end) {
        break;
      }
      (index.adjacency[item.node] || []).forEach(function (edge) {
        var neighbour = edge[0];
        var minutes = edge[1];
        if (blocked[neighbour]) {
          return;
        }
        var factor = 1;
        if (risks) {
          factor += 6 * Math.pow(Number(risks[neighbour] || 0), 2);
        }
        if (penalties) {
          factor *= Math.max(1, Number(penalties[neighbour] || 1));
        }
        var next = item.cost + minutes * factor;
        if (next < (dist[neighbour] === undefined ? Infinity : dist[neighbour])) {
          dist[neighbour] = next;
          previous[neighbour] = item.node;
          queue.push({ cost: next, node: neighbour });
        }
      });
    }

    if (dist[end] === undefined) {
      return null;
    }
    var path = [end];
    while (path[path.length - 1] !== start) {
      path.push(previous[path[path.length - 1]]);
    }
    path.reverse();
    return { path: path, minutes: pyRound(dist[end], 2) };
  }

  function planRoute(index, risks, penalties, start, end, extraBlocked, impassable) {
    var cutoff = Number(impassable || 0.85);
    var blocked = {};
    Object.keys(extraBlocked || {}).forEach(function (name) {
      blocked[name] = true;
    });
    Object.keys(risks).forEach(function (name) {
      if (risks[name] >= cutoff) {
        blocked[name] = true;
      }
    });
    var directPlan = shortestPath(index, start, end, {}, null, null);
    var direct = directPlan || { path: [start, end], minutes: 0 };
    var planned = shortestPath(index, start, end, blocked, null, penalties);
    var fallback = false;
    if (!planned) {
      // Re-admit surge risk, never the vehicle clearance prune.
      planned = shortestPath(index, start, end, extraBlocked || {}, risks, penalties);
      fallback = true;
    }
    if (!planned) {
      planned = { path: [], minutes: null };
    }
    var avoided = direct.path.filter(function (name) {
      return blocked[name];
    });
    return {
      path: planned.path,
      minutes: planned.minutes === null ? null : pyRound(planned.minutes, 1),
      direct_path: direct.path,
      direct_minutes: pyRound(direct.minutes, 1),
      avoided: avoided,
      blocked: Object.keys(blocked).sort(),
      detour_active: avoided.length > 0,
      penalty_fallback: fallback,
      edge_penalties: penalties,
    };
  }

  function offsetPoint(lat, lon, bearing, distance) {
    var angular = distance / EARTH_RADIUS_M;
    var theta = (bearing * Math.PI) / 180;
    var phi1 = (lat * Math.PI) / 180;
    var lambda1 = (lon * Math.PI) / 180;
    var phi2 = Math.asin(
      Math.sin(phi1) * Math.cos(angular) +
        Math.cos(phi1) * Math.sin(angular) * Math.cos(theta)
    );
    var lambda2 =
      lambda1 +
      Math.atan2(
        Math.sin(theta) * Math.sin(angular) * Math.cos(phi1),
        Math.cos(angular) - Math.sin(phi1) * Math.sin(phi2)
      );
    return [
      (phi2 * 180) / Math.PI,
      ((((lambda2 * 180) / Math.PI + 540) % 360) - 180),
    ];
  }

  function point(lon, lat) {
    return [pyRound(lon, 6), pyRound(lat, 6)];
  }

  function lineFeature(coordinates, properties) {
    return {
      type: "Feature",
      geometry: { type: "LineString", coordinates: coordinates },
      properties: properties,
    };
  }

  function buildMatrix(snapshot, originName, destinationName, options) {
    options = options || {};
    var graph = snapshot.graph;
    var index = indexGraph(graph);
    index.aliases = graph.aliases || {};
    var start = resolveNode(index, originName);
    var end = resolveNode(index, destinationName);
    var thresholds = snapshot.thresholds;
    var model = snapshot.risk_model;
    var risks = riskTable(snapshot, index);
    var penalties = waterloggingPenalties(snapshot);

    var vehicleId = options.vehicle || "suv";
    var vehicleTable = snapshot.vehicles || {};
    var vehicle = vehicleTable[vehicleId] || vehicleTable.suv || {
      label: "SUV / BUS",
      wading_mm: 550,
      battery: false,
    };
    var wading = Number(vehicle.wading_mm);
    var depthTable = (snapshot.hydro && snapshot.hydro.depths_mm) || {};
    var depths = {};
    var clearanceBlocked = {};
    Object.keys(index.nodes).forEach(function (name) {
      var depth = Number(depthTable[name] || 0);
      depths[name] = depth;
      if (depth > wading) {
        clearanceBlocked[name] = true;
      }
    });

    var plan = planRoute(
      index,
      risks,
      penalties,
      start.name,
      end.name,
      clearanceBlocked,
      thresholds.impassable
    );

    // Mirrors app/core/water.py: same terminals, edge times and waits.
    function stitchWater() {
      if (!options.amphibious || !snapshot.water || !snapshot.water.terminals) {
        return null;
      }
      var terminals = {};
      snapshot.water.terminals.forEach(function (terminal) {
        terminals[terminal.name] = terminal;
      });
      var blocked = {};
      Object.keys(clearanceBlocked).forEach(function (name) {
        blocked[name] = true;
      });
      Object.keys(risks).forEach(function (name) {
        if (risks[name] >= thresholds.impassable) {
          blocked[name] = true;
        }
      });
      var boarding = Number(snapshot.water.boarding_wait_min || 6);
      var transfer = Number(snapshot.water.transfer_min || 4);
      var wait = boarding + transfer;
      var best = null;

      function consider(from, to, crossing) {
        if (blocked[from.node] || blocked[to.node]) {
          return;
        }
        var firstLeg = shortestPath(index, start.name, from.node, blocked, null, penalties);
        var secondLeg = shortestPath(index, to.node, end.name, blocked, null, penalties);
        if (!firstLeg || !secondLeg) {
          return;
        }

        var path = firstLeg.path.slice();
        if (path.indexOf(to.node) === -1) {
          path.push(to.node);
        }
        var coords = firstLeg.path.map(function (name) {
          return [index.nodes[name].lon, index.nodes[name].lat];
        });
        coords.push([from.lon, from.lat]);
        coords.push([to.lon, to.lat]);
        var remainder = secondLeg.path.slice(1);
        path = path.concat(remainder);
        coords = coords.concat(
          remainder.map(function (name) {
            return [index.nodes[name].lon, index.nodes[name].lat];
          })
        );

        var firstMinutes = pyRound(firstLeg.minutes, 1);
        var secondMinutes = pyRound(secondLeg.minutes, 1);
        var crossingMinutes = pyRound(Number(crossing), 1);
        var waitMinutes = pyRound(wait, 1);
        var candidate = {
          minutes: pyRound(
            firstMinutes + waitMinutes + crossingMinutes + secondMinutes,
            1
          ),
          path: path,
          coords: coords,
          water_minutes: crossingMinutes,
          wait_minutes: waitMinutes,
          legs: [
            {
              type: "road",
              from: firstLeg.path[0],
              to: from.node,
              minutes: firstMinutes,
              path: firstLeg.path,
            },
            {
              type: "water",
              from: from.name,
              to: to.name,
              minutes: crossingMinutes,
              wait_min: waitMinutes,
              service: "WATER METRO",
              path: [
                [from.lon, from.lat],
                [to.lon, to.lat],
              ],
            },
            {
              type: "road",
              from: to.node,
              to: secondLeg.path[secondLeg.path.length - 1],
              minutes: secondMinutes,
              path: secondLeg.path,
            },
          ],
          transfers: [
            { terminal: from.name, node: from.node },
            { terminal: to.name, node: to.node },
          ],
        };

        if (
          !best ||
          candidate.minutes < best.minutes ||
          (candidate.minutes === best.minutes &&
            candidate.path.join(">") < best.path.join(">"))
        ) {
          best = candidate;
        }
      }

      (snapshot.water.edges || []).forEach(function (edge) {
        var first = terminals[edge[0]];
        var second = terminals[edge[1]];
        if (!first || !second) {
          return;
        }
        consider(first, second, edge[2]);
        consider(second, first, edge[2]);
      });
      return best;
    }

    var stitched = stitchWater();
    var useWater = Boolean(
      stitched && (!plan.path.length || (plan.minutes !== null && stitched.minutes < plan.minutes))
    );
    var mode = useWater ? "amphibious" : "road";
    var chosenPath = useWater ? stitched.path : plan.path;
    var chosenMinutes = useWater ? stitched.minutes : plan.minutes;
    var chosenCoords = useWater
      ? stitched.coords.map(function (pair) {
          return point(pair[0], pair[1]);
        })
      : [];
    var features = [];

    Object.keys(index.nodes).forEach(function (name) {
      var node = index.nodes[name];
      var value = risks[name];
      features.push({
        type: "Feature",
        geometry: {
          type: "Point",
          coordinates: [pyRound(node.lon, 6), pyRound(node.lat, 6)],
        },
        properties: {
          kind: "node",
          node: name,
          corridor: node.corridor,
          elevation_m: node.elevation_m,
          risk_index: value,
          risk_level: riskLevel(value, thresholds),
          hazard: value >= thresholds.hazard,
          impassable: value >= thresholds.impassable,
          depth_mm: depths[name],
          wading_mm: wading,
          passable: depths[name] <= wading,
        },
      });
    });

    var hazardNodes = [];
    Object.keys(index.nodes).forEach(function (name) {
      var value = risks[name];
      if (value < thresholds.hazard) {
        return;
      }
      hazardNodes.push(name);
      var node = index.nodes[name];
      var tip = offsetPoint(
        node.lat,
        node.lon,
        model.hazard_bearing_deg,
        model.hazard_length_m
      );
      features.push(
        lineFeature(
          [[pyRound(node.lon, 6), pyRound(node.lat, 6)], point(tip[1], tip[0])],
          {
            kind: "hazard-vector",
            node: name,
            risk_index: value,
            risk_level: riskLevel(value, thresholds),
            corridor: node.corridor,
            bearing_deg: model.hazard_bearing_deg,
            length_m: model.hazard_length_m,
          }
        )
      );
    });

    function coords(path) {
      return path.map(function (name) {
        return point(index.nodes[name].lon, index.nodes[name].lat);
      });
    }

    if (!useWater) {
      chosenCoords = coords(chosenPath);
    }

    if (chosenPath.length) {
      features.push(
        lineFeature(chosenCoords, {
          kind: "route",
          label: "ADVISED",
          minutes: chosenMinutes,
          path: chosenPath,
          detour_active: plan.avoided.length > 0 || useWater,
          mode: mode,
          impassable: false,
          hazard: false,
        })
      );
    }

    if (useWater) {
      stitched.legs.forEach(function (leg) {
        if (leg.type !== "water") {
          return;
        }
        features.push(
          lineFeature(
            leg.path.map(function (pair) {
              return point(pair[0], pair[1]);
            }),
            {
              kind: "water-leg",
              service: leg.service,
              from: leg.from,
              to: leg.to,
              minutes: leg.minutes,
              wait_min: leg.wait_min,
              impassable: false,
              hazard: false,
            }
          )
        );
      });
      stitched.transfers.forEach(function (transfer) {
        var terminal = null;
        (snapshot.water.terminals || []).some(function (item) {
          if (item.name === transfer.terminal) {
            terminal = item;
            return true;
          }
          return false;
        });
        if (!terminal) {
          return;
        }
        features.push({
          type: "Feature",
          geometry: {
            type: "Point",
            coordinates: point(terminal.lon, terminal.lat),
          },
          properties: {
            kind: "transfer-node",
            terminal: terminal.name,
            node: terminal.node,
            service: "WATER METRO",
          },
        });
      });
    }

    if (plan.avoided.length) {
      features.push(
        lineFeature(coords(plan.direct_path), {
          kind: "direct",
          label: "DIRECT CORRIDOR FLOODED",
          minutes: plan.direct_minutes,
          path: plan.direct_path,
          impassable: true,
          hazard: true,
        })
      );
    }

    var clearanceAvoided = plan.avoided.filter(function (name) {
      return clearanceBlocked[name];
    });
    var advisory = "DIRECT CORRIDOR OPEN";
    if (!chosenPath.length) {
      advisory = "NO WADING-SAFE CORRIDOR";
    } else if (useWater) {
      advisory = "AMPHIBIOUS PONTOON HOP ACTIVE";
    } else if (clearanceAvoided.length) {
      advisory = "HYDRO-CLEARANCE DETOUR ACTIVE";
    } else if (plan.avoided.length) {
      advisory = "SURGE DETOUR ACTIVE";
    }
    var pathMax = 0;
    chosenPath.forEach(function (name) {
      pathMax = Math.max(pathMax, depths[name] || 0);
    });
    var canal = snapshot.canals || null;

    var summary = {
      level: riskLevel(risks[end.name], thresholds),
      max_risk: Math.max.apply(null, Object.keys(risks).map(function (name) {
        return risks[name];
      })),
      origin_risk: risks[start.name],
      destination_risk: risks[end.name],
      route_minutes: chosenMinutes,
      direct_minutes: plan.direct_minutes,
      detour_minutes:
        chosenMinutes === null
          ? null
          : pyRound(Math.max(0, chosenMinutes - plan.direct_minutes), 1),
      detour_active: plan.avoided.length > 0 || useWater,
      avoided: plan.avoided,
      path: chosenPath,
      advisory: advisory,
      penalty_fallback: plan.penalty_fallback,
      hazard_nodes: hazardNodes,
      waterlogging_nodes: Object.keys(penalties).sort(),
      waterlogging_detour:
        Object.keys(penalties).length > 0 &&
        chosenPath.join(">") !== plan.direct_path.join(">"),
      waterlogging_penalties: penalties,
      mode: mode,
      reachable: chosenPath.length > 0,
      water_minutes: useWater ? stitched.water_minutes : 0,
      wait_minutes: useWater ? stitched.wait_minutes : 0,
      path_max_depth_mm: pathMax,
      wading_mm: wading,
      clearance_margin_mm: wading - pathMax,
      sluice_lock_in_min: canal && canal.sluice ? canal.sluice.lock_in_min : null,
      canal_overflow_in_min: canal && canal.sluice ? canal.sluice.overflow_in_min : null,
    };

    return {
      type: "FeatureCollection",
      features: features,
      properties: {
        origin: start.name,
        destination: end.name,
        generated_at: snapshot.generated_at,
        tide: snapshot.tide,
        rainfall: snapshot.rainfall,
        summary: summary,
        vehicle: {
          id: vehicleId,
          label: vehicle.label || "SUV / BUS",
          wading_mm: wading,
          battery: Boolean(vehicle.battery),
          class: vehicle.class || "",
        },
        hydro: {
          vehicle: vehicleId,
          label: vehicle.label || "SUV / BUS",
          wading_mm: wading,
          battery: Boolean(vehicle.battery),
          path_max_depth_mm: pathMax,
          clearance_margin_mm: wading - pathMax,
          safe: chosenPath.length > 0 && pathMax <= wading,
          reachable: chosenPath.length > 0,
          nodes: Object.keys(index.nodes).map(function (name) {
            return {
              node: name,
              depth_mm: depths[name],
              passable: depths[name] <= wading,
            };
          }),
          pruned_edges: (graph.edges || [])
            .filter(function (edge) {
              return (
                Math.max(depths[edge[0]] || 0, depths[edge[1]] || 0) > wading
              );
            })
            .map(function (edge) {
              return [edge[0], edge[1]];
            }),
          canal_backflow_mm: Number((snapshot.hydro && snapshot.hydro.backflow_mm) || 0),
        },
        canal: canal,
        sluice: canal ? canal.sluice : null,
        amphibious: {
          enabled: Boolean(options.amphibious),
          used: useWater,
          legs: useWater ? stitched.legs : [],
          water_minutes: useWater ? stitched.water_minutes : 0,
          wait_minutes: useWater ? stitched.wait_minutes : 0,
          transfers: useWater ? stitched.transfers : [],
        },
        thresholds: thresholds,
        offline: true,
        snapshot_at: snapshot.generated_at,
      },
    };
  }

  /* ------------------------------------------------------------ SVG chart */

  function ellipse(cLat, cLon, rLat, rLon, steps) {
    var points = [];
    for (var i = 0; i <= steps; i += 1) {
      var angle = (i / steps) * Math.PI * 2;
      points.push([cLat + Math.sin(angle) * rLat, cLon + Math.cos(angle) * rLon]);
    }
    return points;
  }

  function svgEl(name, attrs) {
    var node = document.createElementNS(SVG_NS, name);
    Object.keys(attrs || {}).forEach(function (attr) {
      node.setAttribute(attr, attrs[attr]);
    });
    return node;
  }

  function renderSvg(svg, matrix) {
    if (!svg) {
      return;
    }
    while (svg.firstChild) {
      svg.removeChild(svg.firstChild);
    }

    var width = 800;
    var height = 600;
    var points = [];
    (matrix.features || []).forEach(function (feature) {
      if (feature.properties && feature.properties.kind === "node") {
        points.push(feature.geometry.coordinates);
      }
    });
    var lons = points.map(function (p) {
      return p[0];
    });
    var lats = points.map(function (p) {
      return p[1];
    });
    var padLon = 0.020;
    var padLat = 0.012;
    var x0 = Math.min.apply(null, lons) - padLon;
    var x1 = Math.max.apply(null, lons) + padLon;
    var y0 = Math.min.apply(null, lats) - padLat;
    var y1 = Math.max.apply(null, lats) + padLat;
    var scale = Math.min(width / (x1 - x0), height / (y1 - y0));
    var offsetX = (width - (x1 - x0) * scale) / 2;
    var offsetY = (height - (y1 - y0) * scale) / 2;

    function project(lon, lat) {
      return [
        offsetX + (lon - x0) * scale,
        offsetY + (y1 - lat) * scale,
      ];
    }

    function projectPoint(pair) {
      return project(pair[0], pair[1]);
    }

    function pathData(screenPoints) {
      return screenPoints
        .map(function (p, i) {
          return (i === 0 ? "M" : "L") + p[0].toFixed(2) + " " + p[1].toFixed(2);
        })
        .join(" ");
    }

    function addPath(screenPoints, attrs, closed) {
      var node = svgEl("path", attrs);
      node.setAttribute("d", pathData(screenPoints) + (closed ? " Z" : ""));
      node.setAttribute("fill", "none");
      svg.appendChild(node);
      return node;
    }

    svg.setAttribute("viewBox", "0 0 " + width + " " + height);
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    svg.setAttribute("role", "img");
    svg.setAttribute(
      "aria-label",
      "Offline vector routing chart · " +
        matrix.properties.origin +
        " to " +
        matrix.properties.destination
    );

    svg.appendChild(
      svgEl("rect", { x: 0, y: 0, width: width, height: height, fill: PAPER })
    );

    var water = ellipse(9.995, 76.272, 0.016, 0.034, 72).map(function (p) {
      return project(p[1], p[0]);
    });
    var waterPath = svgEl("path", {
      d: pathData(water) + " Z",
      fill: WATER,
      stroke: "#8C9995",
      "stroke-width": 0.8,
    });
    svg.appendChild(waterPath);

    [1.35, 1.75, 2.15].forEach(function (multiplier) {
      var contour = ellipse(
        9.995,
        76.272,
        0.016 * multiplier,
        0.034 * multiplier,
        72
      ).map(function (p) {
        return project(p[1], p[0]);
      });
      addPath(
        contour,
        {
          stroke: "#C4BCAE",
          "stroke-width": 0.7,
          "stroke-dasharray": "3 5",
        },
        true
      );
    });

    var lat;
    for (lat = 9.9; lat <= 10.06; lat += 0.02) {
      addPath([project(76.22, lat), project(76.36, lat)], {
        d: pathData([project(76.22, lat), project(76.36, lat)]),
        stroke: "#DCD5C7",
        "stroke-width": 0.6,
        "stroke-dasharray": "1 5",
      });
    }
    var lon;
    for (lon = 76.22; lon <= 76.36; lon += 0.02) {
      addPath([project(lon, 9.9), project(lon, 10.06)], {
        d: pathData([project(lon, 9.9), project(lon, 10.06)]),
        stroke: "#DCD5C7",
        "stroke-width": 0.6,
        "stroke-dasharray": "1 5",
      });
    }

    var channel = [
      project(76.289, 9.942),
      project(76.2424, 9.9658),
    ];
    addPath(channel, {
      d: pathData(channel),
      stroke: "#5A554D",
      "stroke-width": 1.1,
      "stroke-dasharray": "8 4",
    });

    var drawOrder = {
      route: 0,
      "water-leg": 1,
      direct: 2,
      node: 3,
      "transfer-node": 4,
      "hazard-vector": 5,
    };
    var ordered = (matrix.features || []).slice().sort(function (first, second) {
      var a = drawOrder[first.properties && first.properties.kind];
      var b = drawOrder[second.properties && second.properties.kind];
      return (a === undefined ? 9 : a) - (b === undefined ? 9 : b);
    });

    ordered.forEach(function (feature) {
      var props = feature.properties || {};
      var geometry = feature.geometry || {};
      if (props.kind === "node") {
        var centre = projectPoint(geometry.coordinates);
        var marker = svgEl("circle", {
          cx: centre[0].toFixed(2),
          cy: centre[1].toFixed(2),
          r: props.hazard ? 7 : 4.5,
          fill: props.impassable ? HAZARD : PAPER,
          stroke: props.hazard ? HAZARD : INK,
          "stroke-width": props.hazard ? 2.5 : 1.5,
          class: "node-marker" + (props.hazard ? " node-hazard" : ""),
        });
        svg.appendChild(marker);
        var label = svgEl("text", {
          x: centre[0].toFixed(2),
          y: (centre[1] - 11).toFixed(2),
          "text-anchor": "middle",
          "font-family": "ui-monospace, Consolas, monospace",
          "font-size": 8,
          "letter-spacing": "0.06em",
          fill: props.hazard ? HAZARD : INK_SOFT,
          class: "chart-label",
        });
        label.textContent = String(props.node).toUpperCase();
        svg.appendChild(label);
      } else if (props.kind === "hazard-vector") {
        var hazard = geometry.coordinates.map(projectPoint);
        addPath(hazard, {
          d: pathData(hazard),
          stroke: HAZARD,
          "stroke-width": 3,
          "stroke-linecap": "round",
          class: "hazard-vector",
        });
        var tip = hazard[hazard.length - 1];
        svg.appendChild(
          svgEl("circle", {
            cx: tip[0].toFixed(2),
            cy: tip[1].toFixed(2),
            r: 2.6,
            fill: HAZARD,
            class: "hazard-tip",
          })
        );
      } else if (props.kind === "route") {
        var route = geometry.coordinates.map(projectPoint);
        addPath(route, {
          d: pathData(route),
          stroke: INK,
          "stroke-width": 3.5,
          "stroke-linecap": "round",
          class: "route-line",
        });
      } else if (props.kind === "direct") {
        var direct = geometry.coordinates.map(projectPoint);
        addPath(direct, {
          d: pathData(direct),
          stroke: HAZARD,
          "stroke-width": 2,
          "stroke-dasharray": "4 6",
          class: "direct-line",
        });
      } else if (props.kind === "water-leg") {
        var waterLeg = geometry.coordinates.map(projectPoint);
        addPath(waterLeg, {
          d: pathData(waterLeg),
          stroke: INK,
          "stroke-width": 2.5,
          "stroke-dasharray": "10 6",
          class: "water-line",
        });
      } else if (props.kind === "transfer-node") {
        var transfer = projectPoint(geometry.coordinates);
        svg.appendChild(
          svgEl("rect", {
            x: (transfer[0] - 3.5).toFixed(2),
            y: (transfer[1] - 3.5).toFixed(2),
            width: 7,
            height: 7,
            fill: PAPER,
            stroke: INK,
            "stroke-width": 2,
            class: "transfer-node",
          })
        );
      }
    });

    var stamp = svgEl("text", {
      x: width - 10,
      y: 16,
      "text-anchor": "end",
      "font-family": "ui-monospace, Consolas, monospace",
      "font-size": 8,
      "letter-spacing": "0.12em",
      fill: RULE,
    });
    stamp.textContent = "VECTOR ONLY · NO TILES";
    svg.appendChild(stamp);
  }

  /* ------------------------------------------------------------ timetables */

  function minutesOf(value) {
    var parts = String(value).split(":");
    return parseInt(parts[0], 10) * 60 + parseInt(parts[1], 10);
  }

  function clock(total) {
    var value = ((total % 1440) + 1440) % 1440;
    var hh = Math.floor(value / 60);
    var mm = value % 60;
    return (hh < 10 ? "0" : "") + hh + ":" + (mm < 10 ? "0" : "") + mm;
  }

  function nextDepartures(at, config) {
    var now = at.getUTCHours() * 60 + at.getUTCMinutes();
    var first = minutesOf(config.first);
    var departure;
    if (now <= first) {
      departure = first;
    } else {
      departure = first + Math.ceil((now - first) / config.interval_min) * config.interval_min;
    }
    var rows = [];
    for (var i = 0; i < config.departures_shown; i += 1) {
      var dep = departure + i * config.interval_min;
      rows.push({
        departure: clock(dep),
        arrival: clock(dep + config.travel_min),
        wait_min: dep - now,
        vehicle: config.travel_min < 25 ? "electric-hybrid" : "low-floor",
        status: "FALLBACK TIMETABLE",
      });
    }
    return rows;
  }

  function schedulePayload(at, config, origin, destination, note) {
    return {
      service: config.service,
      operator: config.operator,
      corridor: config.corridor,
      origin: origin,
      destination: destination,
      generated_at: at.toISOString().replace(/\.\d{3}Z$/, "+00:00"),
      departures: nextDepartures(at, config),
      source: "static-fallback",
      notes: note,
    };
  }

  function schedules(atISO, origin, destination) {
    var at = new Date(atISO);
    if (!isFinite(at.getTime())) {
      at = new Date();
    }
    return {
      ksrtc: schedulePayload(
        at,
        KSRTC,
        origin,
        destination,
        "Fallback timetable - live KSRTC feed not configured"
      ),
      watermetro: schedulePayload(
        at,
        WATER_METRO,
        origin,
        destination,
        "Fallback timetable - high tide may suspend jetty landings"
      ),
    };
  }

  global.KochiEngine = {
    HAZARD: HAZARD,
    INK: INK,
    buildMatrix: buildMatrix,
    renderSvg: renderSvg,
    riskTable: riskTable,
    schedules: schedules,
    nextDepartures: nextDepartures,
  };
})(window);
