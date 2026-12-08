(() => {
  const JNCT_CENTER = [23.2580, 77.4480];

  const state = {
    overview: null,
    selectedRouteFilter: "all",
    showStores: true,
    followBusCode: null,
    studentGps: null, // { lat, lng, accuracy, label }
    studentWatchId: null,
    driverWatchId: null,
    wakeLock: null,
    autoDriveTimer: null,
    liveSyncTimer: null,
    sseSource: null,
    sseConnected: false,
    boardingDraft: null,
    activePass: null,
    map: null,
    streetLayer: null,
    satelliteLayer: null,
    staticLayerGroup: null, // polylines + stoppages + stores
    roadRouteCache: new Map(), // signature -> [[lat, lng], ...]
    busMarkers: new Map(), // route_code -> { marker, animFrame, lat, lng }
    userMarker: null,
    userAccCircle: null,
    etaGuideLine: null,
    hasFittedOnce: false,
    lastRouteSignature: "",
    serverGeminiConfigured: false,
    serverModel: "gemini-2.5-flash",
    chatHistory: [],
    watchedAlert: null, // { route_code, stop_name, thresholdMins, fired }
    recognition: null,
    selectedManageBusCode: "JNCT-01",
    timingsSearch: "",
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const toast = $("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => toast.classList.add("hidden"), 3000);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatAgo(isoStr) {
    if (!isoStr) return "just now";
    const diffSec = Math.max(0, Math.round((Date.now() - new Date(isoStr).getTime()) / 1000));
    if (Number.isNaN(diffSec) || diffSec < 3) return "just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    return `${Math.round(diffSec / 60)}m ago`;
  }

  function placeIcon(category) {
    const map = { store: "Store", medical: "Medical", food: "Cafe", fuel: "Fuel" };
    return map[category] || "POI";
  }

  function sessionApiKey() {
    return (sessionStorage.getItem("campuspulse_gemini_key") || "").trim();
  }

  function sessionModel() {
    return (sessionStorage.getItem("campuspulse_gemini_model") || state.serverModel || "gemini-2.5-flash").trim();
  }

  function sessionAdminPin() {
    return (sessionStorage.getItem("campuspulse_admin_pin") || "").trim();
  }

  async function api(path, method = "GET", body = null) {
    const opts = { method, headers: {} };
    const pin = sessionAdminPin();
    if (pin) opts.headers["X-Admin-Pin"] = pin;
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function overviewUrl() {
    if (state.studentGps) {
      return `/api/campus/overview?student_lat=${state.studentGps.lat}&student_lng=${state.studentGps.lng}`;
    }
    return "/api/campus/overview";
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.toggle("active", c.id === `tab-${tabName}`));
    if (tabName === "busmap" && state.map) {
      setTimeout(() => state.map.invalidateSize(), 60);
    }
  }

  function updateGeminiStatusUI() {
    const dot = $("geminiStatusDot");
    const txt = $("geminiStatusText");
    const badge = $("assistantModeBadge");
    const hasSession = Boolean(sessionApiKey());
    const live = hasSession || state.serverGeminiConfigured;

    dot.classList.toggle("live", true);
    if (hasSession || state.serverGeminiConfigured) {
      txt.textContent = "Gemini Active";
      badge.textContent = "Live";
    } else {
      txt.textContent = "Assistant Key";
      badge.textContent = "Live";
    }
  }

  /* ------------------ REAL ROAD ROUTING + SMOOTH LEAFLET MAP ------------------ */

  async function fetchRoadGeometry(stops) {
    if (!stops || stops.length < 2) return null;
    const key = stops.map((s) => `${Number(s.lat).toFixed(4)},${Number(s.lng).toFixed(4)}`).join(";");
    if (state.roadRouteCache.has(key)) {
      return state.roadRouteCache.get(key);
    }
    const coordsStr = stops.map((s) => `${Number(s.lng)},${Number(s.lat)}`).join(";");
    const url = `https://router.project-osrm.org/route/v1/driving/${coordsStr}?overview=full&geometries=geojson`;
    try {
      const controller = new AbortController();
      const t = setTimeout(() => controller.abort(), 3500);
      const res = await fetch(url, { signal: controller.signal });
      clearTimeout(t);
      if (!res.ok) return null;
      const data = await res.json();
      const geom = data.routes?.[0]?.geometry?.coordinates;
      if (!geom || !geom.length) return null;
      const latLngs = geom.map(([lng, lat]) => [lat, lng]);
      state.roadRouteCache.set(key, latLngs);
      return latLngs;
    } catch (_) {
      return null;
    }
  }

  function initLeafletMap() {
    if (typeof window.L === "undefined") {
      $("leafletMap").innerHTML =
        '<div style="padding:24px;color:#94a3b8;font-size:13px;">Map tiles require internet connection.</div>';
      return;
    }

    const map = L.map("leafletMap", {
      center: JNCT_CENTER,
      zoom: 13,
      zoomControl: true,
    });

    const street = L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; OpenStreetMap &copy; CARTO",
      maxZoom: 19,
    });

    const satellite = L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      {
        attribution: "Tiles &copy; Esri",
        maxZoom: 19,
      }
    );

    street.addTo(map);
    state.map = map;
    state.streetLayer = street;
    state.satelliteLayer = satellite;
    state.staticLayerGroup = L.layerGroup().addTo(map);

    map.on("click", async (evt) => {
      const lat = Number(evt.latlng.lat.toFixed(5));
      const lng = Number(evt.latlng.lng.toFixed(5));
      const mode = $("mapClickMode").value;

      if (mode === "add_stop") {
        $("stopLatInput").value = lat;
        $("stopLngInput").value = lng;
        switchTab("customize");
        $("stopNameInput").focus();
        showToast(`Stoppage coordinates captured (${lat}, ${lng})`);
      } else if (mode === "add_store") {
        $("placeLatInput").value = lat;
        $("placeLngInput").value = lng;
        switchTab("customize");
        $("placeNameInput").focus();
        showToast(`Store coordinates captured (${lat}, ${lng})`);
      } else if (mode === "move_bus") {
        const busCode = $("driverBusSelect").value;
        if (!busCode) return;
        try {
          const res = await api("/api/bus/gps", "POST", {
            route_code: busCode,
            lat,
            lng,
            gps_source: "phone_gps",
            gps_accuracy_m: 8,
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          renderAll(res.overview);
          showToast(`Moved ${busCode} (${res.bus.driver_name}) to [${lat}, ${lng}]`);
        } catch (err) {
          showToast(err.message);
        }
      }
    });
  }

  function makeBusHtml(bus) {
    const color = escapeHtml(bus.route_color || "#2563eb");
    const isLive = bus.gps_source === "phone_gps";
    const heading = Number(bus.heading_deg ?? 45);
    return `<div class="lf-bus-marker">
      <div class="lf-bus-pill ${isLive ? "live-gps" : ""}" style="background:${color}">
        <span class="lf-bus-arrow" style="transform:rotate(${heading}deg)">▲</span>
        <span>${escapeHtml(bus.route_code)} · ${Math.round(bus.speed_kmh)} km/h</span>
      </div>
      <div class="lf-bus-driver">${escapeHtml(bus.driver_name)}${isLive ? " ● LIVE" : ""}</div>
    </div>`;
  }

  function makeBusPopupHtml(bus) {
    const isLive = bus.gps_source === "phone_gps";
    const inc = bus.incident_status && bus.incident_status !== "On Time"
      ? `<br/><strong style="color:#dc2626">${escapeHtml(bus.incident_status)}${bus.delay_mins ? ` (+${escapeHtml(bus.delay_mins)}m)` : ""}</strong>${bus.incident_note ? ` — ${escapeHtml(bus.incident_note)}` : ""}`
      : "";
    return `<div class="popup-card">
      <strong>${escapeHtml(bus.route_code)} · ${escapeHtml(bus.route_name)}</strong><br/>
      Timing: <strong>${escapeHtml(bus.departure_time)}</strong> (every ${escapeHtml(bus.frequency_mins)}m)<br/>
      Driver: <strong>${escapeHtml(bus.driver_name)}</strong> · <a href="tel:${escapeHtml(bus.driver_phone)}">${escapeHtml(bus.driver_phone)}</a><br/>
      Next Stop: <strong>${escapeHtml(bus.next_stoppage)}</strong> in <strong>${escapeHtml(bus.next_eta_mins)}m</strong> (${escapeHtml(bus.next_eta_clock)})<br/>
      Reaches ${escapeHtml(bus.destination_name)}: <strong>~${escapeHtml(bus.campus_eta_mins)}m (${escapeHtml(bus.reach_campus_at)})</strong><br/>
      Crowd: <strong>${escapeHtml(bus.crowd_status || "Seats Available")}</strong> (${escapeHtml(bus.seats_available)}/${escapeHtml(bus.capacity)} seats) · ${isLive ? "Live Phone GPS" : "Route Sim"}${inc}
    </div>`;
  }

  function glideBusMarker(entry, targetLat, targetLng, followThisBus) {
    if (entry.animFrame) {
      cancelAnimationFrame(entry.animFrame);
      entry.animFrame = null;
    }
    const startLat = entry.lat;
    const startLng = entry.lng;
    const dLat = targetLat - startLat;
    const dLng = targetLng - startLng;

    if (Math.abs(dLat) < 0.000005 && Math.abs(dLng) < 0.000005) {
      entry.marker.setLatLng([targetLat, targetLng]);
      entry.lat = targetLat;
      entry.lng = targetLng;
      return;
    }

    const duration = 950;
    const startTime = performance.now();

    function step(now) {
      const t = Math.min(1, (now - startTime) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      const curLat = startLat + dLat * eased;
      const curLng = startLng + dLng * eased;
      entry.marker.setLatLng([curLat, curLng]);
      entry.lat = curLat;
      entry.lng = curLng;

      if (followThisBus && state.map && t === 1) {
        state.map.panTo([curLat, curLng], { animate: true, duration: 0.45 });
      }

      if (t < 1) {
        entry.animFrame = requestAnimationFrame(step);
      } else {
        entry.animFrame = null;
      }
    }

    entry.animFrame = requestAnimationFrame(step);
  }

  async function renderStaticMapLayers(visibleBuses, places) {
    if (!state.staticLayerGroup) return;
    state.staticLayerGroup.clearLayers();

    // Draw road routes (with OSRM real road geometry upgraded asynchronously if not cached)
    for (const bus of visibleBuses) {
      const color = bus.route_color || "#2563eb";
      const stops = bus.stoppages || [];
      if (stops.length >= 2) {
        const key = stops.map((s) => `${Number(s.lat).toFixed(4)},${Number(s.lng).toFixed(4)}`).join(";");
        const cachedRoad = state.roadRouteCache.get(key);
        const linePts = cachedRoad || stops.map((s) => [Number(s.lat), Number(s.lng)]);
        const poly = L.polyline(linePts, { color, weight: 5, opacity: 0.8 }).addTo(state.staticLayerGroup);

        if (!cachedRoad) {
          fetchRoadGeometry(stops).then((roadPts) => {
            if (roadPts && state.staticLayerGroup.hasLayer(poly)) {
              poly.setLatLngs(roadPts);
            }
          });
        }
      }

      for (const st of stops) {
        const pt = [Number(st.lat), Number(st.lng)];
        const icon = L.divIcon({
          className: "",
          iconSize: [22, 22],
          iconAnchor: [11, 11],
          html: `<div class="lf-stop-pin" style="border-color:${escapeHtml(color)}">${escapeHtml(st.stop_order)}</div>`,
        });
        const m = L.marker(pt, { icon }).addTo(state.staticLayerGroup);
        m.bindPopup(
          `<div class="popup-card">
            <strong>${escapeHtml(st.stop_name)}</strong> (${escapeHtml(bus.route_code)})<br/>
            Landmark: ${escapeHtml(st.landmark || "Main Stop")}<br/>
            Bus Arrival: <strong>${escapeHtml(st.eta_mins)} min</strong> (${escapeHtml(st.eta_clock)})<br/>
            Reaches ${escapeHtml(bus.destination_name)}: <strong>${escapeHtml(bus.reach_campus_at)}</strong><br/>
            Driver: ${escapeHtml(bus.driver_name)}
          </div>`
        );
      }
    }

    // Draw Nearby Stores & Landmarks
    if (state.showStores) {
      for (const p of places) {
        const icon = L.divIcon({
          className: "",
          iconSize: [0, 0],
          html: `<div class="lf-store-pin">${placeIcon(p.category)} ${escapeHtml(p.name.split(" ")[0])}</div>`,
        });
        const m = L.marker([Number(p.lat), Number(p.lng)], { icon }).addTo(state.staticLayerGroup);
        m.bindPopup(
          `<div class="popup-card">
            <strong>${placeIcon(p.category)} ${escapeHtml(p.name)}</strong><br/>
            Category: ${escapeHtml(p.category)} · ${escapeHtml(p.distance_km)} km away<br/>
            Hours: ${escapeHtml(p.open_hours)}<br/>
            ${escapeHtml(p.notes || "")}
          </div>`
        );
      }
    }
  }

  function renderLeafletMap(overview) {
    if (!state.map || !state.staticLayerGroup) return;

    const allBuses = overview.campus_buses || [];
    const visibleBuses =
      state.selectedRouteFilter === "all"
        ? allBuses
        : allBuses.filter((b) => b.route_code === state.selectedRouteFilter);
    const places = overview.nearby_places || [];

    const routeSignature = JSON.stringify({
      showStores: state.showStores,
      buses: visibleBuses.map((b) => ({
        c: b.route_code,
        col: b.route_color,
        s: (b.stoppages || []).map((st) => [st.id, st.lat, st.lng, st.stop_name, st.stop_order]),
      })),
      places: places.map((p) => [p.id, p.name, p.lat, p.lng, p.category]),
    });

    if (routeSignature !== state.lastRouteSignature) {
      state.lastRouteSignature = routeSignature;
      renderStaticMapLayers(visibleBuses, places);
    }

    const boundsPts = [];
    for (const bus of visibleBuses) {
      for (const st of bus.stoppages || []) boundsPts.push([Number(st.lat), Number(st.lng)]);
    }

    const visibleCodes = new Set(visibleBuses.map((b) => b.route_code));
    for (const [code, entry] of state.busMarkers.entries()) {
      if (!visibleCodes.has(code)) {
        if (entry.animFrame) cancelAnimationFrame(entry.animFrame);
        state.map.removeLayer(entry.marker);
        state.busMarkers.delete(code);
      }
    }

    for (const bus of visibleBuses) {
      const targetLat = Number(bus.current_lat);
      const targetLng = Number(bus.current_lng);
      boundsPts.push([targetLat, targetLng]);

      const busIcon = L.divIcon({
        className: "",
        iconSize: [0, 0],
        html: makeBusHtml(bus),
      });

      const existing = state.busMarkers.get(bus.route_code);
      const followThis = state.followBusCode === bus.route_code;

      if (existing) {
        existing.marker.setIcon(busIcon);
        existing.marker.setPopupContent(makeBusPopupHtml(bus));
        glideBusMarker(existing, targetLat, targetLng, followThis);
      } else {
        const marker = L.marker([targetLat, targetLng], { icon: busIcon, zIndexOffset: 500 }).addTo(state.map);
        marker.bindPopup(makeBusPopupHtml(bus));
        marker.on("click", () => {
          $("driverBusSelect").value = bus.route_code;
        });
        state.busMarkers.set(bus.route_code, {
          marker,
          animFrame: null,
          lat: targetLat,
          lng: targetLng,
        });
      }
    }

    if (state.studentGps) {
      const uPt = [state.studentGps.lat, state.studentGps.lng];
      boundsPts.push(uPt);
      if (!state.userMarker) {
        const userIcon = L.divIcon({
          className: "",
          iconSize: [16, 16],
          iconAnchor: [8, 8],
          html: '<div class="lf-user-dot"></div>',
        });
        state.userMarker = L.marker(uPt, { icon: userIcon, zIndexOffset: 700 }).addTo(state.map);
      } else {
        state.userMarker.setLatLng(uPt);
      }
      state.userMarker.bindPopup(
        `<div class="popup-card"><strong>Your Phone Location</strong><br/>${state.studentGps.lat.toFixed(5)}, ${state.studentGps.lng.toFixed(5)}</div>`
      );

      if (!state.userAccCircle) {
        state.userAccCircle = L.circle(uPt, {
          radius: state.studentGps.accuracy || 40,
          color: "#2563eb",
          fillColor: "#38bdf8",
          fillOpacity: 0.12,
          weight: 1,
        }).addTo(state.map);
      } else {
        state.userAccCircle.setLatLng(uPt);
        state.userAccCircle.setRadius(state.studentGps.accuracy || 40);
      }

      if (visibleBuses.length > 0) {
        const nearestBus = visibleBuses[0];
        const guidePts = [uPt, [Number(nearestBus.current_lat), Number(nearestBus.current_lng)]];
        if (!state.etaGuideLine) {
          state.etaGuideLine = L.polyline(guidePts, {
            color: "#38bdf8",
            weight: 2.5,
            dashArray: "6 6",
            opacity: 0.8,
          }).addTo(state.map);
        } else {
          state.etaGuideLine.setLatLngs(guidePts);
        }
      }
    } else {
      if (state.userMarker) {
        state.map.removeLayer(state.userMarker);
        state.userMarker = null;
      }
      if (state.userAccCircle) {
        state.map.removeLayer(state.userAccCircle);
        state.userAccCircle = null;
      }
      if (state.etaGuideLine) {
        state.map.removeLayer(state.etaGuideLine);
        state.etaGuideLine = null;
      }
    }

    const nextBus = overview.summary?.next_bus;
    if (nextBus) {
      $("mapFloatingStatus").textContent =
        `${nextBus.route_code} (${nextBus.driver_name}) · Next: ${nextBus.next_stoppage} (${nextBus.next_eta_mins}m) · Campus: ${nextBus.reach_campus_at}`;
    }

    if (!state.hasFittedOnce && boundsPts.length > 0) {
      state.map.fitBounds(boundsPts, { padding: [36, 36], maxZoom: 14 });
      state.hasFittedOnce = true;
    }
  }

  /* ------------------ NEARBY STOPS, STORES, DRIVERS & CUSTOMIZER ------------------ */

  function renderNearbyStops(overview) {
    const grid = $("nearbyStopsGrid");
    grid.innerHTML = "";
    const stops = (overview.nearby_stoppages || []).slice(0, 6);

    if (stops.length === 0) {
      grid.innerHTML = '<div class="info-card">No stoppages configured yet.</div>';
      return;
    }

    for (const st of stops) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "nearby-card";

      const top = document.createElement("div");
      top.className = "nearby-card-top";
      const name = document.createElement("span");
      name.textContent = `${st.stop_name} (${st.route_code})`;
      const eta = document.createElement("span");
      eta.className = "kpi-badge badge-info";
      eta.textContent = `Bus ${st.bus_eta_mins}m · Campus ${st.reach_campus_at}`;
      top.append(name, eta);

      const sub = document.createElement("div");
      sub.className = "nearby-card-sub";
      sub.textContent = `${st.user_distance_km} km (~${st.user_walk_mins}m walk) · Driver: ${st.driver_name} · ${st.crowd_status || "Seats Available"}`;

      const alertRow = document.createElement("div");
      alertRow.style.marginTop = "6px";
      alertRow.style.display = "flex";
      alertRow.style.gap = "6px";
      alertRow.style.flexWrap = "wrap";
      const alertBtn = document.createElement("span");
      alertBtn.className = "mini-link-btn";
      alertBtn.textContent = "Notify <= 4m";
      alertBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        startArrivalAlert(st.route_code, st.stop_name, 4);
      });
      const reserveBtn = document.createElement("span");
      reserveBtn.className = "mini-link-btn";
      reserveBtn.textContent = "Reserve Seat";
      reserveBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        openBoardingModal(st.route_code, st.stop_name);
      });
      alertRow.append(alertBtn, reserveBtn);

      btn.append(top, sub, alertRow);
      btn.addEventListener("click", () => {
        if (state.map) {
          state.followBusCode = null;
          $("followBusBtn").classList.remove("active");
          state.map.flyTo([Number(st.lat), Number(st.lng)], 15, { duration: 0.7 });
        }
        showToast(`${st.stop_name}: ${st.route_code} arrives in ${st.bus_eta_mins}m · Campus ${st.reach_campus_at}`);
      });
      grid.appendChild(btn);
    }
  }

  function renderNearbyPlaces(overview) {
    const grid = $("nearbyPlacesGrid");
    grid.innerHTML = "";
    const places = (overview.nearby_places || []).slice(0, 6);

    if (places.length === 0) {
      grid.innerHTML = '<div class="info-card">No nearby stores added yet.</div>';
      return;
    }

    for (const p of places) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "nearby-card";

      const top = document.createElement("div");
      top.className = "nearby-card-top";
      const name = document.createElement("span");
      name.textContent = p.name;
      const dist = document.createElement("span");
      dist.className = "kpi-badge";
      dist.textContent = `${placeIcon(p.category)} · ${p.distance_km} km`;
      top.append(name, dist);

      const sub = document.createElement("div");
      sub.className = "nearby-card-sub";
      sub.textContent = `${p.open_hours} · ${p.notes || p.category}`;

      btn.append(top, sub);
      btn.addEventListener("click", () => {
        if (state.map) {
          state.followBusCode = null;
          state.map.flyTo([Number(p.lat), Number(p.lng)], 16, { duration: 0.7 });
        }
        showToast(`${p.name} (${p.distance_km} km away)`);
      });
      grid.appendChild(btn);
    }
  }

  function renderBusControlsAndRoster(overview) {
    const buses = overview.campus_buses || [];

    document.querySelectorAll(".scenario-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.scenario === overview.scenario);
    });

    const filterWrap = $("mapRouteFilters");
    filterWrap.innerHTML = "";
    const allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = `filter-chip ${state.selectedRouteFilter === "all" ? "active" : ""}`;
    allBtn.textContent = "All Buses";
    allBtn.addEventListener("click", () => {
      state.selectedRouteFilter = "all";
      state.hasFittedOnce = false;
      renderBusControlsAndRoster(state.overview);
      renderLeafletMap(state.overview);
    });
    filterWrap.appendChild(allBtn);

    for (const b of buses) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `filter-chip ${state.selectedRouteFilter === b.route_code ? "active" : ""}`;
      btn.textContent = b.route_code;
      btn.addEventListener("click", () => {
        state.selectedRouteFilter = b.route_code;
        state.hasFittedOnce = false;
        renderBusControlsAndRoster(state.overview);
        renderLeafletMap(state.overview);
      });
      filterWrap.appendChild(btn);
    }

    const prevDriverVal = $("driverBusSelect").value;
    const prevStopRoute = $("stopRouteSelect").value;
    $("driverBusSelect").innerHTML = "";
    $("stopRouteSelect").innerHTML = "";

    for (const b of buses) {
      const opt1 = document.createElement("option");
      opt1.value = b.route_code;
      opt1.textContent = `${b.route_code} · ${b.driver_name}`;
      $("driverBusSelect").appendChild(opt1);

      const opt2 = document.createElement("option");
      opt2.value = b.route_code;
      opt2.textContent = `${b.route_code} — ${b.route_name}`;
      $("stopRouteSelect").appendChild(opt2);
    }
    if (prevDriverVal && buses.some((b) => b.route_code === prevDriverVal)) $("driverBusSelect").value = prevDriverVal;
    if (prevStopRoute && buses.some((b) => b.route_code === prevStopRoute)) $("stopRouteSelect").value = prevStopRoute;

    // Update Timings summary stats
    const busesSortedAll = [...buses];
    if ($("statTotalBuses")) {
      $("statTotalBuses").textContent = String(overview.summary?.total_buses ?? buses.length);
      $("statTotalDrivers").textContent = String(overview.summary?.total_drivers ?? buses.length);
      const nxt = overview.summary?.next_bus;
      $("statNextEta").textContent = nxt ? `${nxt.next_eta_mins} min (${nxt.route_code})` : "--";
      $("statLiveGps").textContent = `${overview.summary?.live_gps_buses ?? 0} Active`;
    }

    const q = (state.timingsSearch || "").trim().toLowerCase();
    const filteredRoster = !q
      ? busesSortedAll
      : busesSortedAll.filter((b) => {
          const hitBus = b.route_code.toLowerCase().includes(q) || b.route_name.toLowerCase().includes(q);
          const hitDrv =
            b.driver_name.toLowerCase().includes(q) ||
            (b.drivers || []).some((d) => d.driver_name.toLowerCase().includes(q));
          const hitStop = (b.stoppages || []).some((s) => s.stop_name.toLowerCase().includes(q));
          return hitBus || hitDrv || hitStop;
        });

    const roster = $("busRosterGrid");
    roster.innerHTML = "";
    if (filteredRoster.length === 0) {
      roster.innerHTML = '<div class="nearby-card">No bus, driver, or stoppage matched your search.</div>';
      return;
    }

    for (const bus of filteredRoster) {
      const card = document.createElement("article");
      card.className = "bus-card";
      card.style.borderLeftColor = bus.route_color || "#1a73e8";

      const head = document.createElement("div");
      head.className = "bus-card-head";
      const left = document.createElement("div");
      const title = document.createElement("div");
      title.className = "bus-code-title";
      title.textContent = `${bus.route_code} · ${bus.route_name}`;
      const sub = document.createElement("div");
      sub.className = "muted-text";
      sub.textContent = `${bus.bay} · ${Math.round(bus.speed_kmh)} km/h · ${bus.traffic_note || "Moving"}`;
      left.append(title, sub);

      const crowdBadge = document.createElement("span");
      const crowd = bus.crowd_status || "Seats Available";
      crowdBadge.className = `kpi-badge ${crowd === "Seats Available" ? "badge-good" : crowd === "Bus Full" ? "badge-warn" : "badge-info"}`;
      crowdBadge.textContent = `${crowd} (${bus.seats_available}/${bus.capacity})`;
      head.append(left, crowdBadge);

      // 4-Cell Schedule Grid
      const schedGrid = document.createElement("div");
      schedGrid.className = "bus-schedule-grid";
      const cells = [
        ["First Bus", bus.departure_time || "08:00 AM"],
        ["Frequency", `Every ${bus.frequency_mins || 30}m`],
        ["Next Stop", `${bus.next_eta_mins}m (${bus.next_eta_clock})`],
        ["Campus Reach", `~${bus.campus_eta_mins}m (${bus.reach_campus_at})`],
      ];
      for (const [lbl, val] of cells) {
        const cell = document.createElement("div");
        cell.className = "sched-cell";
        const lEl = document.createElement("span");
        lEl.className = "sched-label";
        lEl.textContent = lbl;
        const vEl = document.createElement("span");
        vEl.className = "sched-val";
        vEl.textContent = val;
        cell.append(lEl, vEl);
        schedGrid.appendChild(cell);
      }

      // Assigned Drivers List (Active + Extra Shift Drivers)
      const driversRow = document.createElement("div");
      driversRow.className = "driver-badge-list";
      const driversList = bus.drivers && bus.drivers.length > 0
        ? bus.drivers
        : [{ driver_name: bus.driver_name, driver_phone: bus.driver_phone, shift_label: "Primary", is_active: true }];
      for (const d of driversList) {
        const badge = document.createElement("span");
        badge.className = `driver-badge ${d.is_active ? "on-duty" : ""}`;
        const label = document.createElement("span");
        label.textContent = `${d.is_active ? "● On Duty: " : ""}${d.driver_name} (${d.shift_label})`;
        const phoneLink = document.createElement("a");
        phoneLink.href = `tel:${d.driver_phone}`;
        phoneLink.textContent = d.driver_phone;
        badge.append(label, phoneLink);
        driversRow.appendChild(badge);
      }

      const timeline = document.createElement("div");
      timeline.className = "stoppage-timeline";
      for (const st of bus.stoppages || []) {
        const chip = document.createElement("span");
        chip.className = "stop-chip";
        const strong = document.createElement("strong");
        strong.textContent = `${st.stop_order}. ${st.stop_name}`;
        chip.append(strong, document.createTextNode(` · ${st.eta_clock} (${st.eta_mins}m)`));
        timeline.appendChild(chip);
      }

      const footer = document.createElement("div");
      footer.className = "bus-card-actions";
      const gpsTxt = document.createElement("span");
      gpsTxt.textContent =
        "student_eta_mins" in bus
          ? `To your GPS: ~${bus.student_eta_mins}m (${bus.student_pickup_clock})`
          : `GPS ${bus.gps_source === "phone_gps" ? "Live Phone" : "Route"} · ${formatAgo(bus.last_gps_at)}`;

      const btnGroup = document.createElement("div");
      btnGroup.style.display = "flex";
      btnGroup.style.gap = "5px";

      const locateBtn = document.createElement("button");
      locateBtn.type = "button";
      locateBtn.className = "mini-link-btn";
      locateBtn.textContent = "Track Live";
      locateBtn.addEventListener("click", () => {
        switchTab("busmap");
        state.followBusCode = bus.route_code;
        $("driverBusSelect").value = bus.route_code;
        $("followBusBtn").classList.add("active");
        $("followBusBtn").textContent = `Following ${bus.route_code}`;
        if (state.map) state.map.flyTo([Number(bus.current_lat), Number(bus.current_lng)], 15);
      });

      const reserveBtn = document.createElement("button");
      reserveBtn.type = "button";
      reserveBtn.className = "mini-link-btn";
      reserveBtn.textContent = "Reserve Seat";
      reserveBtn.addEventListener("click", () => {
        openBoardingModal(bus.route_code, bus.next_stoppage || bus.route_name);
      });

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "mini-link-btn";
      editBtn.textContent = "Edit / Add Driver";
      editBtn.addEventListener("click", () => loadBusIntoCustomizer(bus));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "mini-link-btn danger";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => deleteBusRoute(bus.route_code));

      btnGroup.append(reserveBtn, locateBtn, editBtn, delBtn);
      footer.append(gpsTxt, btnGroup);

      card.append(head, schedGrid, driversRow, timeline, footer);
      roster.appendChild(card);
    }
  }

  function renderManageFleetSelector(overview) {
    const wrap = $("manageBusSelectorGrid");
    if (!wrap) return;
    wrap.innerHTML = "";
    const buses = [...(overview.campus_buses || [])].sort((a, b) => a.route_code.localeCompare(b.route_code));

    if (
      state.selectedManageBusCode &&
      state.selectedManageBusCode !== "__NEW__" &&
      !buses.some((b) => b.route_code === state.selectedManageBusCode)
    ) {
      state.selectedManageBusCode = buses[0]?.route_code || null;
    }

    for (const bus of buses) {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = `fleet-pill ${state.selectedManageBusCode === bus.route_code ? "active" : ""}`;

      const dot = document.createElement("span");
      dot.className = "fleet-dot";
      dot.style.background = bus.route_color || "#1a73e8";

      const txt = document.createElement("span");
      txt.textContent = `${bus.route_code} · ${bus.driver_name}`;

      pill.append(dot, txt);
      pill.addEventListener("click", () => loadBusIntoCustomizer(bus, false));
      wrap.appendChild(pill);
    }
  }

  function renderBusDriversManager(overview) {
    const list = $("busDriversList");
    const heading = $("driversManagerHeading");
    const card = $("busDriversManagerCard");
    if (!list || !card) return;

    const code = state.selectedManageBusCode;
    const bus = (overview.campus_buses || []).find((b) => b.route_code === code);
    if (!bus) {
      heading.textContent = "Assigned Drivers (Save new bus first)";
      list.innerHTML = '<div class="muted-text">Save your new bus above, then add extra shift drivers here.</div>';
      return;
    }

    heading.textContent = `Assigned Drivers — ${bus.route_code}`;
    list.innerHTML = "";
    const drivers = bus.drivers || [];
    if (drivers.length === 0) {
      list.innerHTML = '<div class="muted-text">No extra shift drivers yet. Add one below.</div>';
      return;
    }

    for (const d of drivers) {
      const row = document.createElement("div");
      row.className = "order-row";

      const info = document.createElement("div");
      const badge = document.createElement("span");
      badge.className = `kpi-badge ${d.is_active ? "badge-good" : ""}`;
      badge.style.marginRight = "8px";
      badge.textContent = d.is_active ? "On Duty" : d.shift_label;
      const txt = document.createElement("span");
      txt.textContent = `${d.driver_name} · ${d.driver_phone}`;
      info.append(badge, txt);

      const actions = document.createElement("div");
      actions.style.display = "flex";
      actions.style.gap = "6px";

      if (!d.is_active) {
        const actBtn = document.createElement("button");
        actBtn.type = "button";
        actBtn.className = "mini-link-btn";
        actBtn.textContent = "Set On Duty";
        actBtn.addEventListener("click", async () => {
          try {
            const res = await api("/api/driver/activate", "POST", { id: d.id });
            renderAll(res.overview);
            const updatedBus = res.overview.campus_buses.find((b) => b.route_code === bus.route_code);
            if (updatedBus) loadBusIntoCustomizer(updatedBus, false);
            showToast(`${d.driver_name} is now On Duty for ${bus.route_code}`);
          } catch (err) {
            showToast(err.message);
          }
        });
        actions.appendChild(actBtn);
      }

      if (drivers.length > 1) {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "mini-link-btn danger";
        delBtn.textContent = "Remove";
        delBtn.addEventListener("click", async () => {
          try {
            const res = await api("/api/driver/delete", "POST", { id: d.id });
            renderAll(res.overview);
            showToast(`Removed driver ${d.driver_name}`);
          } catch (err) {
            showToast(err.message);
          }
        });
        actions.appendChild(delBtn);
      }

      row.append(info, actions);
      list.appendChild(row);
    }
  }

  function renderCustomStoppagesList(overview) {
    const list = $("customStoppagesList");
    const titleEl = $("manageStopsTitle");
    if (!list) return;
    list.innerHTML = "";

    const showAll = $("showAllStopsToggle")?.checked;
    const selectedCode = state.selectedManageBusCode;
    const stops = (overview.bus_stoppages || []).filter((st) => {
      if (showAll || !selectedCode || selectedCode === "__NEW__") return true;
      return st.route_code === selectedCode;
    });

    if (titleEl) {
      titleEl.textContent =
        !showAll && selectedCode && selectedCode !== "__NEW__"
          ? `Stoppages for ${selectedCode} (${stops.length})`
          : `All Route Stoppages (${stops.length})`;
    }

    if (stops.length === 0) {
      list.innerHTML = '<div class="muted-text">No stoppages on this bus yet. Add one above!</div>';
      return;
    }

    for (const st of stops) {
      const row = document.createElement("div");
      row.className = "order-row";

      const info = document.createElement("div");
      const tag = document.createElement("span");
      tag.className = "token-tag";
      tag.textContent = `${st.route_code} #${st.stop_order}`;
      const txt = document.createElement("span");
      txt.textContent = `${st.stop_name} (${st.landmark || "Main"}) · [${Number(st.lat).toFixed(4)}, ${Number(st.lng).toFixed(4)}]`;
      info.append(tag, txt);

      const actions = document.createElement("div");
      actions.style.display = "flex";
      actions.style.gap = "6px";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "mini-link-btn";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => {
        $("stopEditId").value = st.id;
        $("stopRouteSelect").value = st.route_code;
        $("stopOrderInput").value = st.stop_order;
        $("stopNameInput").value = st.stop_name;
        $("stopLandmarkInput").value = st.landmark || "";
        $("stopLatInput").value = st.lat;
        $("stopLngInput").value = st.lng;
        showToast(`Editing stoppage: ${st.stop_name}`);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "mini-link-btn danger";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        try {
          const res = await api("/api/stoppage/delete", "POST", { id: st.id });
          renderAll(res.overview);
          showToast(`Deleted stoppage ${st.stop_name}`);
        } catch (err) {
          showToast(err.message);
        }
      });

      actions.append(editBtn, delBtn);
      row.append(info, actions);
      list.appendChild(row);
    }
  }

  function renderCustomPlacesList(overview) {
    const list = $("customPlacesList");
    if (!list) return;
    list.innerHTML = "";
    for (const p of overview.nearby_places || []) {
      const row = document.createElement("div");
      row.className = "order-row";

      const info = document.createElement("div");
      const tag = document.createElement("span");
      tag.className = "token-tag";
      tag.textContent = `${placeIcon(p.category)} ${p.category.toUpperCase()}`;
      const txt = document.createElement("span");
      txt.textContent = `${p.name} · ${p.open_hours} (${p.notes || "Store"})`;
      info.append(tag, txt);

      const actions = document.createElement("div");
      actions.style.display = "flex";
      actions.style.gap = "6px";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "mini-link-btn";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => {
        $("placeEditId").value = p.id;
        $("placeNameInput").value = p.name;
        $("placeCatSelect").value = p.category;
        $("placeHoursInput").value = p.open_hours;
        $("placeLatInput").value = p.lat;
        $("placeLngInput").value = p.lng;
        $("placeNotesInput").value = p.notes || "";
        showToast(`Editing store: ${p.name}`);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "mini-link-btn danger";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        try {
          const res = await api("/api/place/delete", "POST", { id: p.id });
          renderAll(res.overview);
          showToast(`Deleted store ${p.name}`);
        } catch (err) {
          showToast(err.message);
        }
      });

      actions.append(editBtn, delBtn);
      row.append(info, actions);
      list.appendChild(row);
    }
  }

  function loadBusIntoCustomizer(bus, shouldSwitchTab = true) {
    state.selectedManageBusCode = bus.route_code;
    if ($("busFormHeading")) $("busFormHeading").textContent = `Edit ${bus.route_code}`;
    $("custRouteCode").value = bus.route_code;
    $("custRouteColor").value = bus.route_color || "#1a73e8";
    $("custRouteName").value = bus.route_name;
    $("custDriverName").value = bus.driver_name;
    $("custDriverPhone").value = bus.driver_phone;
    $("custDepTime").value = bus.departure_time || "08:00 AM";
    $("custFreqMins").value = bus.frequency_mins || 30;
    $("custBusBay").value = bus.bay;
    $("custBusSpeed").value = bus.speed_kmh;
    $("custBusSeats").value = bus.seats_available;
    $("custBusLat").value = Number(bus.current_lat).toFixed(5);
    $("custBusLng").value = Number(bus.current_lng).toFixed(5);
    if ($("stopRouteSelect")) $("stopRouteSelect").value = bus.route_code;
    if ($("stopOrderInput")) $("stopOrderInput").value = (bus.stoppages?.length || 0) + 1;
    if (shouldSwitchTab) switchTab("customize");
    if (state.overview) {
      renderManageFleetSelector(state.overview);
      renderBusDriversManager(state.overview);
      renderCustomStoppagesList(state.overview);
    }
    showToast(`Loaded ${bus.route_code} into editor`);
  }

  async function deleteBusRoute(routeCode) {
    try {
      const res = await api("/api/bus/delete", "POST", { route_code: routeCode });
      renderAll(res.overview);
      showToast(`Deleted bus route ${routeCode}`);
    } catch (err) {
      showToast(err.message);
    }
  }

  function playChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      [587.33, 880].forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.08, ctx.currentTime + idx * 0.14);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + idx * 0.14 + 0.28);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(ctx.currentTime + idx * 0.14);
        osc.stop(ctx.currentTime + idx * 0.14 + 0.3);
      });
    } catch (_) {
      // ignore audio restrictions
    }
  }

  function startArrivalAlert(routeCode, stopName, thresholdMins = 4) {
    state.watchedAlert = { route_code: routeCode, stop_name: stopName, thresholdMins, fired: false };
    if ("Notification" in window && Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }
    checkArrivalAlert(state.overview);
    showToast(`Arrival alert set for ${routeCode} at ${stopName} (≤ ${thresholdMins}m)`);
  }

  function checkArrivalAlert(overview) {
    const bar = $("alertWatcherBar");
    if (!state.watchedAlert || !overview) {
      bar.classList.add("hidden");
      bar.classList.remove("triggered");
      return;
    }
    const { route_code, stop_name, thresholdMins } = state.watchedAlert;
    const bus = (overview.campus_buses || []).find((b) => b.route_code === route_code);
    const stop = (bus?.stoppages || []).find((s) => s.stop_name === stop_name);
    bar.classList.remove("hidden");
    if (!stop) {
      $("alertWatcherText").textContent = `🔔 Watching ${route_code} → ${stop_name}`;
      return;
    }
    if (stop.eta_mins <= thresholdMins) {
      bar.classList.add("triggered");
      $("alertWatcherText").textContent = `🔔 BUS ARRIVING: ${route_code} is ${stop.eta_mins} min away from ${stop_name}! (${stop.eta_clock})`;
      if (!state.watchedAlert.fired) {
        state.watchedAlert.fired = true;
        playChime();
        showToast(`🔔 ${route_code} arriving at ${stop_name} in ${stop.eta_mins} min!`);
        if ("Notification" in window && Notification.permission === "granted") {
          new Notification(`JNCT Bus ${route_code} Arriving`, {
            body: `${stop.eta_mins} min away from ${stop_name} (Driver: ${bus.driver_name})`,
          });
        }
      }
    } else {
      bar.classList.remove("triggered");
      $("alertWatcherText").textContent = `🔔 Alert active: ${route_code} → ${stop_name} (currently ${stop.eta_mins}m away · notify ≤ ${thresholdMins}m)`;
    }
  }

  function renderIncidentBanner(overview) {
    const banner = $("incidentAlertBanner");
    const txt = $("incidentBannerText");
    if (!banner || !txt || !overview) return;
    const incidents = (overview.campus_buses || []).filter(
      (b) => (b.incident_status && b.incident_status !== "On Time") || Number(b.delay_mins || 0) > 0
    );
    if (incidents.length === 0) {
      banner.classList.add("hidden");
      return;
    }
    banner.classList.remove("hidden");
    const summary = incidents
      .slice(0, 2)
      .map((b) => {
        const delayPart = b.delay_mins ? ` (+${b.delay_mins}m)` : "";
        const notePart = b.incident_note ? ` — ${b.incident_note}` : "";
        return `${b.route_code}: ${b.incident_status}${delayPart}${notePart}`;
      })
      .join(" | ");
    txt.textContent = summary;
  }

  function buildQrMatrixSvg(codeText) {
    const size = 21;
    let seed = 2166136261;
    for (let i = 0; i < codeText.length; i += 1) {
      seed ^= codeText.charCodeAt(i);
      seed = Math.imul(seed, 16777619);
    }
    const isFinder = (r, c) =>
      (r < 7 && c < 7) || (r < 7 && c >= size - 7) || (r >= size - 7 && c < 7);
    const finderOn = (r, c) => {
      const lr = r < 7 ? r : r - (size - 7);
      const lc = c < 7 ? c : c - (size - 7);
      return lr === 0 || lr === 6 || lc === 0 || lc === 6 || (lr >= 2 && lr <= 4 && lc >= 2 && lc <= 4);
    };
    const cells = [];
    for (let r = 0; r < size; r += 1) {
      for (let c = 0; c < size; c += 1) {
        let on = false;
        if (isFinder(r, c)) {
          on = finderOn(r, c);
        } else {
          seed ^= (r * 31 + c * 17 + 7);
          seed = Math.imul(seed, 16777619);
          on = ((seed >>> 28) & 1) === 1;
        }
        if (on) cells.push(`<rect x="${c}" y="${r}" width="1" height="1" fill="#111827"/>`);
      }
    }
    return `<svg viewBox="0 0 ${size} ${size}" width="100%" height="100%" shape-rendering="crispEdges">${cells.join("")}</svg>`;
  }

  function openBoardingModal(routeCode, stopName) {
    const bus = (state.overview?.campus_buses || []).find((b) => b.route_code === routeCode);
    state.boardingDraft = { route_code: routeCode, stop_name: stopName || bus?.next_stoppage || "Main Stop" };
    $("boardingFormPane").classList.remove("hidden");
    $("boardingTicketPane").classList.add("hidden");
    $("bpRouteSummary").textContent = `${routeCode}${bus ? ` (${bus.route_name}) · ${bus.seats_available} seats left` : ""}`;
    $("bpStopSelect").value = state.boardingDraft.stop_name;
    $("boardingModal").classList.remove("hidden");
  }

  function showConfirmedBoardingPass(bp) {
    if (!bp) return;
    state.activePass = bp;
    $("boardingFormPane").classList.add("hidden");
    $("boardingTicketPane").classList.remove("hidden");
    $("bpTicketCode").textContent = bp.pass_code;
    $("bpTicketStatus").textContent = String(bp.status || "CONFIRMED").toUpperCase();
    $("bpTicketRoute").textContent = bp.route_code;
    $("bpTicketStop").textContent = bp.stop_name;
    $("bpTicketStudent").textContent = bp.student_name || "JNCT Student";
    $("bpTicketEta").textContent = bp.reach_campus_at ? `${bp.reach_campus_at} (~${bp.campus_eta_mins}m)` : "--";
    $("bpQrBox").innerHTML = buildQrMatrixSvg(`${bp.pass_code}|${bp.route_code}|${bp.stop_name}`);
    $("boardingModal").classList.remove("hidden");
  }

  function closeBoardingModal() {
    $("boardingModal").classList.add("hidden");
  }

  function syncDriverCockpit(overview) {
    const sel = $("cockpitBusSelect");
    if (!sel || !overview) return;
    const buses = overview.campus_buses || [];
    const prev = sel.value || $("driverBusSelect").value;
    sel.innerHTML = "";
    for (const b of buses) {
      const opt = document.createElement("option");
      opt.value = b.route_code;
      opt.textContent = `${b.route_code} · ${b.driver_name} (${b.route_name})`;
      sel.appendChild(opt);
    }
    if (prev && buses.some((b) => b.route_code === prev)) sel.value = prev;
    const activeCode = sel.value || buses[0]?.route_code;
    if (activeCode && $("driverBusSelect")) $("driverBusSelect").value = activeCode;
    const bus = buses.find((b) => b.route_code === activeCode);
    if (!bus) return;

    if ($("cockpitSpeed")) $("cockpitSpeed").textContent = `${Math.round(bus.speed_kmh || 0)} km/h`;
    if ($("cockpitNextStop")) $("cockpitNextStop").textContent = `${bus.next_stoppage || "--"} (${bus.next_eta_mins}m)`;
    if ($("cockpitAccuracy")) {
      $("cockpitAccuracy").textContent = bus.gps_accuracy_m ? `±${Math.round(bus.gps_accuracy_m)}m` : (bus.gps_source === "phone_gps" ? "Live" : "Sim");
    }
    if ($("cockpitWaitingPasses")) $("cockpitWaitingPasses").textContent = String(bus.waiting_passengers ?? 0);

    document.querySelectorAll(".cockpit-crowd-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.crowd === (bus.crowd_status || "Seats Available"));
    });
    document.querySelectorAll(".cockpit-incident-btn").forEach((btn) => {
      const matchStatus = btn.dataset.status === (bus.incident_status || "On Time");
      const matchDelay = Number(btn.dataset.delay || 0) === Number(bus.delay_mins || 0);
      btn.classList.toggle("active", matchStatus && (bus.incident_status === "On Time" || bus.incident_status === "Breakdown" || matchDelay));
    });

    const passes = (overview.boarding_passes || []).filter((p) => p.route_code === activeCode && p.status === "confirmed");
    if ($("cockpitPassCountBadge")) $("cockpitPassCountBadge").textContent = `${passes.length} waiting`;
    const list = $("cockpitPassList");
    if (list) {
      list.innerHTML = "";
      if (passes.length === 0) {
        list.innerHTML = '<div class="muted-text">No student boarding passes reserved on this bus yet.</div>';
      } else {
        for (const p of passes) {
          const row = document.createElement("div");
          row.className = "order-row";
          row.innerHTML = `<div><span class="token-tag">${escapeHtml(p.pass_code)}</span><span>${escapeHtml(p.student_name)} · ${escapeHtml(p.stop_name)}</span></div><span class="kpi-badge badge-good">Confirmed</span>`;
          list.appendChild(row);
        }
      }
    }
  }

  function openDriverCockpit(busCode) {
    if (busCode && $("cockpitBusSelect")) {
      if ([...$("cockpitBusSelect").options].some((o) => o.value === busCode)) {
        $("cockpitBusSelect").value = busCode;
      }
      if ($("driverBusSelect") && [...$("driverBusSelect").options].some((o) => o.value === busCode)) {
        $("driverBusSelect").value = busCode;
      }
    }
    syncDriverCockpit(state.overview);
    $("driverCockpitOverlay")?.classList.remove("hidden");
  }

  function closeDriverCockpit() {
    $("driverCockpitOverlay")?.classList.add("hidden");
  }

  function renderAll(overview) {
    state.overview = overview;
    $("adminLockText").textContent = overview.admin_locked ? "Routes Locked (PIN)" : "Lock Routes (PIN)";
    const dir = overview.trip_direction || "to_campus";
    document.querySelectorAll(".dir-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.direction === dir);
    });
    renderIncidentBanner(overview);
    renderBusControlsAndRoster(overview);
    renderNearbyStops(overview);
    renderNearbyPlaces(overview);
    renderLeafletMap(overview);
    renderManageFleetSelector(overview);
    renderBusDriversManager(overview);
    renderCustomStoppagesList(overview);
    renderCustomPlacesList(overview);
    checkArrivalAlert(overview);
    syncDriverCockpit(overview);
  }

  /* ------------------ ACTIONS, LIVE SYNC & PHONE GPS ------------------ */

  async function refreshOverview() {
    const overview = await api(overviewUrl());
    renderAll(overview);
  }

  function startLiveSync() {
    if (state.liveSyncTimer) clearInterval(state.liveSyncTimer);
    const startFallbackPoll = (ms) => {
      if (state.liveSyncTimer) clearInterval(state.liveSyncTimer);
      state.liveSyncTimer = setInterval(async () => {
        if (state.sseConnected) return;
        try {
          await refreshOverview();
        } catch (_) {
          // silent retry next tick
        }
      }, ms);
    };

    if ("EventSource" in window) {
      if (state.sseSource) state.sseSource.close();
      const es = new EventSource("/api/stream");
      state.sseSource = es;
      let pendingRefresh = null;

      es.addEventListener("update", () => {
        state.sseConnected = true;
        if ($("liveStreamBadge")) {
          $("liveStreamBadge").textContent = "SSE Live";
          $("liveStreamBadge").className = "status-pill badge-good";
        }
        clearTimeout(pendingRefresh);
        pendingRefresh = setTimeout(() => {
          refreshOverview().catch(() => {});
        }, 80);
      });

      es.onerror = () => {
        state.sseConnected = false;
        if ($("liveStreamBadge")) {
          $("liveStreamBadge").textContent = "Sync Poll";
          $("liveStreamBadge").className = "status-pill";
        }
        startFallbackPoll(4000);
      };
      startFallbackPoll(12000);
    } else {
      startFallbackPoll(3000);
    }
  }

  function fillWithMyGps(latInputId, lngInputId) {
    if (state.studentGps) {
      $(latInputId).value = state.studentGps.lat.toFixed(5);
      $(lngInputId).value = state.studentGps.lng.toFixed(5);
      showToast("Filled with your current GPS location!");
      return;
    }
    if (!navigator.geolocation) {
      showToast("Turn ON My GPS first or tap on the map!");
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        $(latInputId).value = pos.coords.latitude.toFixed(5);
        $(lngInputId).value = pos.coords.longitude.toFixed(5);
        showToast("Captured your phone GPS location!");
      },
      () => showToast("GPS unavailable — turn on Demo Pin or Pick on Map!")
    );
  }

  function searchOnMap(query) {
    const q = query.trim().toLowerCase();
    if (!q || !state.overview || !state.map) return;

    for (const bus of state.overview.campus_buses || []) {
      if (bus.route_code.toLowerCase().includes(q) || bus.driver_name.toLowerCase().includes(q) || bus.route_name.toLowerCase().includes(q)) {
        state.followBusCode = bus.route_code;
        $("followBusBtn").classList.add("active");
        $("followBusBtn").textContent = `Following ${bus.route_code}`;
        state.map.flyTo([Number(bus.current_lat), Number(bus.current_lng)], 15);
        showToast(`${bus.route_code} · Driver: ${bus.driver_name} · Reaches Campus: ${bus.reach_campus_at}`);
        return;
      }
      for (const st of bus.stoppages || []) {
        if (st.stop_name.toLowerCase().includes(q) || (st.landmark || "").toLowerCase().includes(q)) {
          state.followBusCode = null;
          $("followBusBtn").classList.remove("active");
          $("followBusBtn").textContent = "Follow Bus";
          state.map.flyTo([Number(st.lat), Number(st.lng)], 15);
          showToast(`Stoppage: ${st.stop_name} (${bus.route_code} in ${st.eta_mins}m)`);
          return;
        }
      }
    }
    for (const p of state.overview.nearby_places || []) {
      if (p.name.toLowerCase().includes(q) || p.category.toLowerCase().includes(q)) {
        state.followBusCode = null;
        state.map.flyTo([Number(p.lat), Number(p.lng)], 16);
        showToast(`Store: ${p.name} (${p.distance_km} km)`);
        return;
      }
    }
    showToast(`No bus, stoppage, or store matched "${query}"`);
  }

  function toggleStudentGps() {
    if (state.studentWatchId !== null) {
      navigator.geolocation.clearWatch(state.studentWatchId);
      state.studentWatchId = null;
      state.studentGps = null;
      const lblSpan = $("toggleStudentGpsBtn").querySelector("span");
      if (lblSpan) lblSpan.textContent = "Use My GPS";
      $("studentGpsBadge").textContent = "GPS Off";
      $("studentGpsBadge").className = "status-pill";
      $("studentGpsCoords").textContent = "Relative to JNCT Campus";
      refreshOverview();
      return;
    }

    if (!navigator.geolocation) {
      showToast("Browser Geolocation unsupported — use Demo Pin button.");
      return;
    }

    $("studentGpsBadge").textContent = "Locating...";
    state.studentWatchId = navigator.geolocation.watchPosition(
      async (pos) => {
        const firstFix = !state.studentGps;
        state.studentGps = {
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy: Math.round(pos.coords.accuracy || 30),
          label: "Phone GPS",
        };
        const lblSpan = $("toggleStudentGpsBtn").querySelector("span");
        if (lblSpan) lblSpan.textContent = "Stop GPS";
        $("studentGpsBadge").textContent = `GPS ±${state.studentGps.accuracy}m`;
        $("studentGpsBadge").className = "status-pill badge-good";
        $("studentGpsCoords").textContent = `Your Phone GPS: ${state.studentGps.lat.toFixed(5)}, ${state.studentGps.lng.toFixed(5)}`;
        await refreshOverview();
        if (firstFix && state.map) {
          state.map.flyTo([state.studentGps.lat, state.studentGps.lng], 14);
        }
      },
      (err) => {
        showToast(`Phone GPS blocked (${err.message}). Try Demo Pin!`);
        $("studentGpsBadge").textContent = "Phone GPS Off";
        state.studentWatchId = null;
      },
      { enableHighAccuracy: true, maximumAge: 3000, timeout: 10000 }
    );
  }

  async function requestWakeLock() {
    if ("wakeLock" in navigator && navigator.wakeLock.request) {
      try {
        state.wakeLock = await navigator.wakeLock.request("screen");
      } catch (_) {
        // ignore
      }
    }
  }

  function releaseWakeLock() {
    if (state.wakeLock) {
      try {
        state.wakeLock.release();
      } catch (_) {
        // ignore
      }
      state.wakeLock = null;
    }
  }

  function toggleDriverGps() {
    const busCode = $("driverBusSelect").value;
    if (!busCode) return;

    if (state.driverWatchId !== null) {
      navigator.geolocation.clearWatch(state.driverWatchId);
      state.driverWatchId = null;
      releaseWakeLock();
      $("toggleDriverGpsBtn").textContent = "Start Driver GPS";
      $("driverGpsBadge").textContent = "Standby";
      $("driverGpsBadge").className = "kpi-badge";
      $("driverConsoleBar").classList.remove("broadcasting");
      $("driverGpsInfo").textContent = "Driver Phone GPS stopped.";
      if ($("cockpitToggleGpsBtn")) {
        $("cockpitToggleGpsBtn").textContent = "Start Live GPS Broadcast";
        $("cockpitToggleGpsBtn").classList.remove("broadcasting");
      }
      if ($("cockpitGpsBadge")) {
        $("cockpitGpsBadge").textContent = "GPS Off";
        $("cockpitGpsBadge").className = "status-pill";
      }
      return;
    }

    if (!navigator.geolocation) {
      showToast("Phone GPS unavailable — use 'Tap Map: Move Selected Bus'.");
      return;
    }

    $("driverGpsBadge").textContent = "Connecting GPS...";
    $("driverGpsBadge").className = "kpi-badge badge-good";
    $("toggleDriverGpsBtn").textContent = "Stop Driver GPS";
    $("driverConsoleBar").classList.add("broadcasting");
    if ($("cockpitToggleGpsBtn")) {
      $("cockpitToggleGpsBtn").textContent = "Stop Live GPS Broadcast";
      $("cockpitToggleGpsBtn").classList.add("broadcasting");
    }
    if ($("cockpitGpsBadge")) {
      $("cockpitGpsBadge").textContent = "Connecting...";
      $("cockpitGpsBadge").className = "status-pill badge-good";
    }
    requestWakeLock();

    state.driverWatchId = navigator.geolocation.watchPosition(
      async (pos) => {
        const speedKmh = pos.coords.speed && pos.coords.speed > 0 ? Math.round(pos.coords.speed * 3.6) : 28;
        const acc = Math.round(pos.coords.accuracy || 15);
        const heading = pos.coords.heading !== null && !Number.isNaN(pos.coords.heading) ? pos.coords.heading : null;
        try {
          const res = await api("/api/bus/gps", "POST", {
            route_code: $("driverBusSelect").value,
            lat: pos.coords.latitude,
            lng: pos.coords.longitude,
            speed_kmh: speedKmh,
            heading_deg: heading,
            gps_accuracy_m: acc,
            gps_source: "phone_gps",
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          $("driverGpsBadge").textContent = `LIVE ● ±${acc}m`;
          $("driverGpsInfo").textContent = `Broadcasting ${res.bus.route_code} (${res.bus.driver_name}) · ${speedKmh} km/h · Campus ETA: ${res.bus.reach_campus_at}`;
          if ($("cockpitGpsBadge")) $("cockpitGpsBadge").textContent = `LIVE ±${acc}m`;
          if ($("cockpitGpsMeta")) {
            $("cockpitGpsMeta").textContent = `Streaming ${res.bus.route_code} · ${speedKmh} km/h · Reach ${res.bus.reach_campus_at}`;
          }
          renderAll(res.overview);
        } catch (e) {
          showToast(e.message);
        }
      },
      (err) => {
        showToast(`Driver GPS error (${err.message}). Use 'Tap Map: Move Selected Bus'.`);
        releaseWakeLock();
        $("driverGpsBadge").textContent = "Standby";
        $("driverGpsBadge").className = "kpi-badge";
        $("toggleDriverGpsBtn").textContent = "Start Driver GPS";
        $("driverConsoleBar").classList.remove("broadcasting");
        if ($("cockpitToggleGpsBtn")) {
          $("cockpitToggleGpsBtn").textContent = "Start Live GPS Broadcast";
          $("cockpitToggleGpsBtn").classList.remove("broadcasting");
        }
        if ($("cockpitGpsBadge")) {
          $("cockpitGpsBadge").textContent = "GPS Off";
          $("cockpitGpsBadge").className = "status-pill";
        }
        state.driverWatchId = null;
      },
      { enableHighAccuracy: true, maximumAge: 2000, timeout: 12000 }
    );
  }

  /* ------------------ GEMINI BUS ASSISTANT ------------------ */

  function appendFormattedText(container, text) {
    const parts = text.split(/(\*\*[^*]+\*\*)/g);
    for (const part of parts) {
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
        const strong = document.createElement("strong");
        strong.textContent = part.slice(2, -2);
        container.appendChild(strong);
      } else {
        const lines = part.split("\n");
        lines.forEach((line, idx) => {
          container.appendChild(document.createTextNode(line));
          if (idx < lines.length - 1) container.appendChild(document.createElement("br"));
        });
      }
    }
  }

  function appendChatMessage(role, text, meta = null, toolTrace = [], actions = []) {
    const box = $("chatMessages");
    const msg = document.createElement("div");
    msg.className = `msg ${role === "user" ? "msg-user" : "msg-assistant"}`;

    if (meta) {
      const m = document.createElement("div");
      m.className = "msg-meta";
      m.textContent = meta;
      msg.appendChild(m);
    }

    const body = document.createElement("div");
    body.className = "msg-body";
    appendFormattedText(body, text);
    msg.appendChild(body);

    if (toolTrace && toolTrace.length > 0) {
      const traceWrap = document.createElement("div");
      traceWrap.className = "tool-trace";
      for (const t of toolTrace) {
        const pill = document.createElement("span");
        pill.className = "trace-pill";
        pill.textContent = `⚙ ${t.tool}()`;
        traceWrap.appendChild(pill);
      }
      msg.appendChild(traceWrap);
    }

    if (actions && actions.length > 0) {
      const actRow = document.createElement("div");
      actRow.className = "action-row";
      for (const act of actions) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ai-action-btn";
        btn.textContent = act.label;
        btn.addEventListener("click", () => {
          if (act.type === "create_boarding") {
            openBoardingModal(act.payload.route_code, act.payload.stop_name);
            return;
          }
          if (act.type === "show_boarding_pass") {
            showConfirmedBoardingPass(act.payload.boarding_pass);
            return;
          }
          switchTab("busmap");
          if (act.type === "focus_bus") {
            const bus = (state.overview?.campus_buses || []).find((b) => b.route_code === act.payload.route_code);
            if (bus && state.map) {
              state.followBusCode = bus.route_code;
              $("followBusBtn").classList.add("active");
              $("followBusBtn").textContent = `Following ${bus.route_code}`;
              state.map.flyTo([Number(bus.current_lat), Number(bus.current_lng)], 15);
            }
          } else if (act.type === "focus_stop" && state.map) {
            state.followBusCode = null;
            state.map.flyTo([Number(act.payload.lat), Number(act.payload.lng)], 15);
          }
        });
        actRow.appendChild(btn);
      }
      msg.appendChild(actRow);
    }

    box.appendChild(msg);
    box.scrollTop = box.scrollHeight;
  }

  async function sendAssistantMessage(text) {
    const cleaned = text.trim();
    if (!cleaned) return;

    appendChatMessage("user", cleaned);
    state.chatHistory.push({ role: "user", text: cleaned });

    const btn = $("chatSendBtn");
    btn.disabled = true;
    btn.textContent = "Checking...";

    try {
      const res = await api("/api/assistant", "POST", {
        message: cleaned,
        api_key: sessionApiKey() || undefined,
        model: sessionModel(),
        history: state.chatHistory.slice(-6),
        student_lat: state.studentGps?.lat,
        student_lng: state.studentGps?.lng,
      });

      const modeLabel = res.mode === "gemini_live" ? "Gemini Transit Assistant" : "Transit Schedule";

      appendChatMessage("assistant", res.reply, modeLabel, res.tool_trace, res.suggested_actions);
      state.chatHistory.push({ role: "assistant", text: res.reply });
      if (res.overview) renderAll(res.overview);
    } catch (err) {
      appendChatMessage("assistant", "Schedule data checked — please try again.", "Transit Schedule");
    } finally {
      btn.disabled = false;
      btn.textContent = "Send";
    }
  }

  function wireEvents() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll(".scenario-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api("/api/scenario", "POST", { scenario: btn.dataset.scenario });
          renderAll(res.overview);
          showToast(`Traffic mode: ${btn.textContent}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    document.querySelectorAll(".dir-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api("/api/direction", "POST", {
            direction: btn.dataset.direction,
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          state.hasFittedOnce = false;
          renderAll(res.overview);
          showToast(btn.dataset.direction === "to_city" ? "Switched to Evening Return (To City)" : "Switched to Morning (To Campus)");
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    const openCockpitEl = $("openDriverCockpitBtn");
    if (openCockpitEl) {
      openCockpitEl.addEventListener("click", () => openDriverCockpit($("driverBusSelect").value || "JNCT-01"));
    }
    const exitCockpitEl = $("exitCockpitBtn");
    if (exitCockpitEl) {
      exitCockpitEl.addEventListener("click", closeDriverCockpit);
    }
    if ($("cockpitBusSelect")) {
      $("cockpitBusSelect").addEventListener("change", () => {
        $("driverBusSelect").value = $("cockpitBusSelect").value;
        syncDriverCockpit(state.overview);
      });
    }
    if ($("cockpitToggleGpsBtn")) {
      $("cockpitToggleGpsBtn").addEventListener("click", toggleDriverGps);
    }
    if ($("cockpitCopyLinkBtn")) {
      $("cockpitCopyLinkBtn").addEventListener("click", async () => {
        const code = $("cockpitBusSelect").value || "JNCT-01";
        const driverUrl = `${window.location.origin}/?mode=driver&driver=${encodeURIComponent(code)}`;
        try {
          await navigator.clipboard?.writeText(driverUrl);
        } catch (_) {
          // ignore
        }
        showToast(`Driver Cockpit link copied for ${code}`);
      });
    }
    document.querySelectorAll(".cockpit-crowd-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = $("cockpitBusSelect").value || $("driverBusSelect").value;
        if (!code) return;
        try {
          const res = await api("/api/bus/crowd", "POST", { route_code: code, crowd_status: btn.dataset.crowd });
          renderAll(res.overview);
          showToast(`${code} load: ${btn.dataset.crowd}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });
    document.querySelectorAll(".cockpit-incident-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = $("cockpitBusSelect").value || $("driverBusSelect").value;
        if (!code) return;
        try {
          const res = await api("/api/bus/incident", "POST", {
            route_code: code,
            incident_status: btn.dataset.status,
            delay_mins: Number(btn.dataset.delay || 0),
            incident_note: $("cockpitIncidentNote")?.value?.trim() || "",
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          renderAll(res.overview);
          showToast(`${code}: ${btn.dataset.status}${Number(btn.dataset.delay) > 0 ? ` (+${btn.dataset.delay}m)` : ""}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    if ($("findAlternateBtn")) {
      $("findAlternateBtn").addEventListener("click", async () => {
        const incidents = (state.overview?.campus_buses || []).filter(
          (b) => (b.incident_status && b.incident_status !== "On Time") || Number(b.delay_mins || 0) > 0
        );
        const brokenCode = incidents[0]?.route_code || "JNCT-01";
        try {
          const qs = new URLSearchParams({ route_code: brokenCode });
          if (state.studentGps) {
            qs.set("student_lat", String(state.studentGps.lat));
            qs.set("student_lng", String(state.studentGps.lng));
          }
          const data = await api(`/api/bus/alternates?${qs.toString()}`);
          const best = data.alternates?.[0];
          if (best && state.map) {
            state.followBusCode = best.route_code;
            $("followBusBtn").classList.add("active");
            $("followBusBtn").textContent = `Following ${best.route_code}`;
            state.map.flyTo([Number(best.current_lat), Number(best.current_lng)], 15);
            showToast(`Alternate ${best.route_code}: ${best.seats_available} seats · Campus ${best.reach_campus_at}`);
          } else {
            showToast("No alternate bus needed right now.");
          }
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    if ($("askAiAlternateBtn")) {
      $("askAiAlternateBtn").addEventListener("click", () => {
        $("helpPopover").classList.remove("hidden");
        sendAssistantMessage("Kaunsi bus delay ya breakdown hai aur best alternate bus kaunsi hai?");
      });
    }

    if ($("closeBoardingModalBtn")) $("closeBoardingModalBtn").addEventListener("click", closeBoardingModal);
    if ($("cancelBoardingFormBtn")) $("cancelBoardingFormBtn").addEventListener("click", closeBoardingModal);
    if ($("doneBoardingBtn")) $("doneBoardingBtn").addEventListener("click", closeBoardingModal);
    if ($("confirmBoardingBtn")) {
      $("confirmBoardingBtn").addEventListener("click", async () => {
        if (!state.boardingDraft) return;
        try {
          const res = await api("/api/boarding/create", "POST", {
            route_code: state.boardingDraft.route_code,
            stop_name: $("bpStopSelect").value || state.boardingDraft.stop_name,
            student_name: $("bpStudentNameInput").value.trim() || "JNCT Student",
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          showConfirmedBoardingPass(res.boarding_pass);
          if (res.overview) renderAll(res.overview);
          showToast(`Boarding pass ${res.boarding_pass.pass_code} issued!`);
        } catch (err) {
          showToast(err.message);
        }
      });
    }
    if ($("cancelBoardingBtn")) {
      $("cancelBoardingBtn").addEventListener("click", async () => {
        if (!state.activePass) return;
        try {
          const res = await api("/api/boarding/cancel", "POST", {
            pass_code: state.activePass.pass_code,
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          state.activePass = null;
          closeBoardingModal();
          if (res.overview) renderAll(res.overview);
          showToast("Boarding pass cancelled & seat restored.");
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    $("mapLayerSelect").addEventListener("change", () => {
      if (!state.map) return;
      const mode = $("mapLayerSelect").value;
      if (mode === "satellite") {
        state.map.removeLayer(state.streetLayer);
        state.satelliteLayer.addTo(state.map);
      } else {
        state.map.removeLayer(state.satelliteLayer);
        state.streetLayer.addTo(state.map);
      }
    });

    $("expandMapBtn").addEventListener("click", () => {
      const ws = $("mainWorkspace");
      const mapEl = $("leafletMap");
      const isExp = ws.classList.toggle("expanded");
      mapEl.classList.toggle("expanded", isExp);
      $("expandMapBtn").classList.toggle("active", isExp);
      $("expandMapBtn").textContent = isExp ? "Split View" : "Expand";
      if (state.map) setTimeout(() => state.map.invalidateSize(), 80);
    });

    $("showStoresToggle").addEventListener("change", () => {
      state.showStores = $("showStoresToggle").checked;
      renderLeafletMap(state.overview);
    });

    $("mapSearchBtn").addEventListener("click", () => searchOnMap($("mapSearchInput").value));
    $("mapSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        searchOnMap($("mapSearchInput").value);
      }
    });

    $("followBusBtn").addEventListener("click", () => {
      if (state.followBusCode) {
        state.followBusCode = null;
        $("followBusBtn").classList.remove("active");
        $("followBusBtn").textContent = "Follow Bus";
        showToast("Unlocked map camera");
        return;
      }
      const code = $("driverBusSelect").value;
      if (!code) return;
      state.followBusCode = code;
      $("followBusBtn").classList.add("active");
      $("followBusBtn").textContent = `Following ${code}`;
      const bus = (state.overview?.campus_buses || []).find((b) => b.route_code === code);
      if (bus && state.map) state.map.flyTo([Number(bus.current_lat), Number(bus.current_lng)], 15);
      showToast(`Camera locked onto ${code}`);
    });

    $("recenterGpsBtn").addEventListener("click", () => {
      if (!state.map) return;
      state.followBusCode = null;
      $("followBusBtn").classList.remove("active");
      $("followBusBtn").textContent = "Follow Bus";
      if (state.studentGps) {
        state.map.flyTo([state.studentGps.lat, state.studentGps.lng], 15);
      } else {
        state.hasFittedOnce = false;
        renderLeafletMap(state.overview);
      }
    });

    document.querySelectorAll(".rail-seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".rail-seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const isStops = btn.dataset.rail === "stops";
        $("railStopsView").classList.toggle("hidden", !isStops);
        $("railStoresView").classList.toggle("hidden", isStops);
      });
    });

    $("toggleStudentGpsBtn").addEventListener("click", toggleStudentGps);
    $("simStudentGpsBtn").addEventListener("click", async () => {
      state.studentGps = { lat: 23.2355, lng: 77.4352, accuracy: 25, label: "MP Nagar" };
      $("studentGpsBadge").textContent = "Demo Pin";
      $("studentGpsBadge").className = "kpi-badge badge-info";
      $("studentGpsCoords").textContent = "Demo Location: MP Nagar Zone 2 (23.23550, 77.43520)";
      await refreshOverview();
      if (state.map) state.map.flyTo([state.studentGps.lat, state.studentGps.lng], 14);
      showToast("Demo Pin set near MP Nagar!");
    });

    $("toggleDriverGpsBtn").addEventListener("click", toggleDriverGps);

    $("driverBusSelect").addEventListener("change", () => {
      const bus = (state.overview?.campus_buses || []).find((b) => b.route_code === $("driverBusSelect").value);
      if (bus && bus.crowd_status) $("driverCrowdSelect").value = bus.crowd_status;
    });

    $("driverCrowdSelect").addEventListener("change", async () => {
      const code = $("driverBusSelect").value;
      const crowdStatus = $("driverCrowdSelect").value;
      if (!code) return;
      try {
        const res = await api("/api/bus/crowd", "POST", { route_code: code, crowd_status: crowdStatus });
        renderAll(res.overview);
        showToast(`${code} status updated: ${crowdStatus}`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("clearAlertBtn").addEventListener("click", () => {
      state.watchedAlert = null;
      checkArrivalAlert(state.overview);
      showToast("Arrival alert cleared");
    });

    $("adminLockBtn").addEventListener("click", async () => {
      const currentlyLocked = Boolean(state.overview?.admin_locked);
      const pin = prompt(
        currentlyLocked ? "Enter Admin PIN to UNLOCK editing (default 1234):" : "Enter Admin PIN to LOCK public editing (default 1234):",
        sessionAdminPin() || "1234"
      );
      if (pin === null) return;
      sessionStorage.setItem("campuspulse_admin_pin", pin.trim());
      try {
        const res = await api("/api/admin/lock", "POST", { locked: !currentlyLocked, admin_pin: pin.trim() });
        renderAll(res.overview);
        showToast(res.admin_locked ? "Presenter Lock ON — public edits blocked!" : "Unlocked — editing enabled");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("resetDemoBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/demo/reset", "POST", {});
        state.hasFittedOnce = false;
        renderAll(res.overview);
        showToast("Demo fleet reset to default routes & timings!");
      } catch (err) {
        showToast(err.message);
      }
    });

    // Voice Search with Gemini (Web Speech API)
    $("voiceMicBtn").addEventListener("click", () => {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        showToast("Voice input Chrome/Edge/Android browser me supported hai — type karke poochein!");
        return;
      }
      if (state.recognition) {
        state.recognition.stop();
        return;
      }
      const rec = new SR();
      rec.lang = "en-IN";
      rec.interimResults = false;
      rec.maxAlternatives = 1;
      state.recognition = rec;
      $("voiceMicBtn").classList.add("listening");
      showToast("Listening... Hindi ya English me bolein!");

      rec.onresult = (evt) => {
        const spoken = evt.results?.[0]?.[0]?.transcript || "";
        if (spoken.trim()) {
          $("chatInput").value = "";
          sendAssistantMessage(spoken.trim());
        }
      };
      rec.onerror = (evt) => {
        showToast(`Mic error: ${evt.error}`);
      };
      rec.onend = () => {
        state.recognition = null;
        $("voiceMicBtn").classList.remove("listening");
      };
      rec.start();
    });

    $("copyDriverLinkBtn").addEventListener("click", async () => {
      const code = $("driverBusSelect").value || "JNCT-01";
      const driverUrl = `${window.location.origin}/?mode=driver&driver=${encodeURIComponent(code)}`;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText(driverUrl);
        } catch (_) {
          // ignore
        }
      }
      showToast(`Driver Cockpit link copied for ${code}`);
    });

    $("quickAddBusBtn").addEventListener("click", () => {
      state.selectedManageBusCode = "__NEW__";
      if ($("busFormHeading")) $("busFormHeading").textContent = "Add New Bus & Route";
      $("busCustomizeForm").reset();
      switchTab("customize");
      renderManageFleetSelector(state.overview);
      renderBusDriversManager(state.overview);
      $("custRouteCode").focus();
    });

    if ($("newBusModeBtn")) {
      $("newBusModeBtn").addEventListener("click", () => {
        state.selectedManageBusCode = "__NEW__";
        if ($("busFormHeading")) $("busFormHeading").textContent = "Add New Bus & Route";
        $("busCustomizeForm").reset();
        const nextNum = (state.overview?.campus_buses?.length || 10) + 1;
        $("custRouteCode").value = `JNCT-${String(nextNum).padStart(2, "0")}`;
        renderManageFleetSelector(state.overview);
        renderBusDriversManager(state.overview);
        $("custRouteName").focus();
      });
    }

    if ($("deleteSelectedBusBtn")) {
      $("deleteSelectedBusBtn").addEventListener("click", async () => {
        const code = ($("custRouteCode").value || "").trim().toUpperCase();
        if (!code) {
          showToast("Select a bus to delete");
          return;
        }
        await deleteBusRoute(code);
      });
    }

    if ($("timingsSearchInput")) {
      $("timingsSearchInput").addEventListener("input", () => {
        state.timingsSearch = $("timingsSearchInput").value;
        if (state.overview) renderBusControlsAndRoster(state.overview);
      });
    }

    if ($("showAllStopsToggle")) {
      $("showAllStopsToggle").addEventListener("change", () => {
        if (state.overview) renderCustomStoppagesList(state.overview);
      });
    }

    if ($("addExtraDriverForm")) {
      $("addExtraDriverForm").addEventListener("submit", async (evt) => {
        evt.preventDefault();
        const code = state.selectedManageBusCode;
        if (!code || code === "__NEW__") {
          showToast("Select or save a bus first before adding extra drivers!");
          return;
        }
        try {
          const res = await api("/api/driver/add", "POST", {
            route_code: code,
            driver_name: $("extraDriverName").value,
            driver_phone: $("extraDriverPhone").value,
            shift_label: $("extraDriverShift").value,
            make_active: $("extraDriverMakeActive").checked,
          });
          $("addExtraDriverForm").reset();
          renderAll(res.overview);
          showToast(`Added driver ${res.driver.driver_name} to ${code}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    $("autoDriveBtn").addEventListener("click", () => {
      if (state.autoDriveTimer) {
        clearInterval(state.autoDriveTimer);
        state.autoDriveTimer = null;
        $("autoDriveBtn").classList.remove("active");
        $("autoDriveBtn").textContent = "Simulate Move";
        return;
      }
      $("autoDriveBtn").classList.add("active");
      $("autoDriveBtn").textContent = "Pause";
      state.autoDriveTimer = setInterval(async () => {
        try {
          const res = await api("/api/bus/simulate", "POST", {
            student_lat: state.studentGps?.lat,
            student_lng: state.studentGps?.lng,
          });
          renderAll(res.overview);
        } catch (_) {
          // ignore
        }
      }, 2200);
    });

    // Customization Forms + Use My GPS helpers
    $("useGpsForBusBtn").addEventListener("click", () => fillWithMyGps("custBusLat", "custBusLng"));
    $("useGpsForStopBtn").addEventListener("click", () => fillWithMyGps("stopLatInput", "stopLngInput"));
    $("useGpsForPlaceBtn").addEventListener("click", () => fillWithMyGps("placeLatInput", "placeLngInput"));

    $("busCustomizeForm").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      try {
        const seatsRaw = $("custBusSeats").value.trim();
        const seats = seatsRaw === "" ? 24 : Number(seatsRaw);
        const speedRaw = $("custBusSpeed").value.trim();
        const speed = speedRaw === "" ? 28 : Number(speedRaw);
        const freqRaw = $("custFreqMins").value.trim();
        const freq = freqRaw === "" ? 30 : Number(freqRaw);
        const res = await api("/api/bus/customize", "POST", {
          route_code: $("custRouteCode").value,
          route_name: $("custRouteName").value,
          driver_name: $("custDriverName").value,
          driver_phone: $("custDriverPhone").value,
          departure_time: $("custDepTime").value,
          frequency_mins: freq,
          bay: $("custBusBay").value,
          speed_kmh: speed,
          seats_available: seats,
          capacity: Math.max(12, seats + 12),
          route_color: $("custRouteColor").value,
          current_lat: $("custBusLat").value || undefined,
          current_lng: $("custBusLng").value || undefined,
        });
        state.selectedManageBusCode = res.bus.route_code;
        state.hasFittedOnce = false;
        renderAll(res.overview);
        showToast(`Saved ${res.bus.route_code} · Driver: ${res.bus.driver_name}`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("resetBusFormBtn").addEventListener("click", () => $("busCustomizeForm").reset());

    $("stoppageForm").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      try {
        const idVal = $("stopEditId").value;
        const res = await api("/api/stoppage/save", "POST", {
          id: idVal ? Number(idVal) : null,
          route_code: $("stopRouteSelect").value,
          stop_order: Number($("stopOrderInput").value || 1),
          stop_name: $("stopNameInput").value,
          landmark: $("stopLandmarkInput").value,
          lat: Number($("stopLatInput").value),
          lng: Number($("stopLngInput").value),
        });
        $("stopEditId").value = "";
        renderAll(res.overview);
        showToast(`Saved stoppage: ${res.stoppage.stop_name}`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("resetStopFormBtn").addEventListener("click", () => {
      $("stopEditId").value = "";
      $("stoppageForm").reset();
    });

    $("placeForm").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      try {
        const idVal = $("placeEditId").value;
        const res = await api("/api/place/save", "POST", {
          id: idVal ? Number(idVal) : null,
          name: $("placeNameInput").value,
          category: $("placeCatSelect").value,
          open_hours: $("placeHoursInput").value,
          lat: Number($("placeLatInput").value),
          lng: Number($("placeLngInput").value),
          notes: $("placeNotesInput").value,
        });
        $("placeEditId").value = "";
        $("placeForm").reset();
        renderAll(res.overview);
        showToast(`Saved store: ${res.place.name}`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("pickOnMapBtn").addEventListener("click", () => {
      $("mapClickMode").value = "add_stop";
      switchTab("busmap");
      showToast("Tap anywhere on the map to drop your custom stoppage!");
    });

    $("pickStoreOnMapBtn").addEventListener("click", () => {
      $("mapClickMode").value = "add_store";
      switchTab("busmap");
      showToast("Tap anywhere on the map to place your nearby store!");
    });

    // Assistant Events
    document.querySelectorAll(".prompt-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("chatInput").value = chip.dataset.prompt;
        sendAssistantMessage(chip.dataset.prompt);
        $("chatInput").value = "";
      });
    });

    $("chatForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const val = $("chatInput").value;
      $("chatInput").value = "";
      sendAssistantMessage(val);
    });

    // Floating Help Card & More Menu
    $("helpFabBtn").addEventListener("click", () => {
      $("helpPopover").classList.toggle("hidden");
    });
    $("closeHelpBtn").addEventListener("click", () => {
      $("helpPopover").classList.add("hidden");
    });

    $("moreMenuBtn").addEventListener("click", (evt) => {
      evt.stopPropagation();
      $("moreMenuDropdown").classList.toggle("hidden");
    });
    document.addEventListener("click", (evt) => {
      const dd = $("moreMenuDropdown");
      if (!dd.classList.contains("hidden") && !dd.contains(evt.target) && evt.target !== $("moreMenuBtn")) {
        dd.classList.add("hidden");
      }
    });
    $("driverDrawerToggleBtn").addEventListener("click", () => {
      $("driverConsoleBar").classList.toggle("hidden");
      $("moreMenuDropdown").classList.add("hidden");
    });

    // Modal & Share events
    $("geminiConfigBtn").addEventListener("click", () => {
      $("moreMenuDropdown").classList.add("hidden");
      $("apiKeyInput").value = sessionApiKey();
      $("modelInput").value = sessionModel();
      $("geminiModal").classList.remove("hidden");
    });
    $("closeModalBtn").addEventListener("click", () => $("geminiModal").classList.add("hidden"));
    $("saveKeyBtn").addEventListener("click", () => {
      const k = $("apiKeyInput").value.trim();
      const m = $("modelInput").value.trim() || "gemini-2.5-flash";
      if (k) sessionStorage.setItem("campuspulse_gemini_key", k);
      else sessionStorage.removeItem("campuspulse_gemini_key");
      sessionStorage.setItem("campuspulse_gemini_model", m);
      updateGeminiStatusUI();
      $("geminiModal").classList.add("hidden");
      showToast(k ? "Gemini API key saved for this session!" : "Using Smart Transit AI");
    });
    $("clearKeyBtn").addEventListener("click", () => {
      sessionStorage.removeItem("campuspulse_gemini_key");
      $("apiKeyInput").value = "";
      updateGeminiStatusUI();
      $("geminiModal").classList.add("hidden");
      showToast("Using Live DB Transit AI");
    });

    $("shareWhatsappBtn").addEventListener("click", async () => {
      const shareUrl = window.location.href;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText(shareUrl);
        } catch (_) {
          // ignore
        }
      }
      const msg = `JNCT Bus Live — Track live bus GPS, timings, drivers & nearby stores:\n${shareUrl}`;
      window.open(`https://wa.me/?text=${encodeURIComponent(msg)}`, "_blank", "noopener");
    });
  }

  function applyUrlParams() {
    const params = new URLSearchParams(window.location.search);
    const tab = params.get("tab");
    if (tab && $(`tab-${tab}`)) switchTab(tab);
    const route = params.get("route");
    if (route) state.selectedRouteFilter = route.toUpperCase();
    const driverBus = params.get("driver");
    const mode = params.get("mode");
    if (driverBus && $("driverBusSelect")) {
      $("driverBusSelect").value = driverBus.toUpperCase();
      state.followBusCode = driverBus.toUpperCase();
      $("followBusBtn").classList.add("active");
      $("followBusBtn").textContent = `Following ${driverBus.toUpperCase()}`;
    }
    if (mode === "driver") {
      openDriverCockpit((driverBus || "JNCT-01").toUpperCase());
    }
  }

  async function init() {
    initLeafletMap();
    wireEvents();
    try {
      const [health, overview] = await Promise.all([api("/api/health"), api(overviewUrl())]);
      state.serverGeminiConfigured = Boolean(health.gemini_configured);
      state.serverModel = health.model || "gemini-2.5-flash";
      updateGeminiStatusUI();
      renderAll(overview);
      const firstBus = (overview.campus_buses || []).find((b) => b.route_code === "JNCT-01") || overview.campus_buses?.[0];
      if (firstBus) {
        state.selectedManageBusCode = firstBus.route_code;
        $("custRouteCode").value = firstBus.route_code;
        $("custRouteColor").value = firstBus.route_color || "#1a73e8";
        $("custRouteName").value = firstBus.route_name;
        $("custDriverName").value = firstBus.driver_name;
        $("custDriverPhone").value = firstBus.driver_phone;
        $("custDepTime").value = firstBus.departure_time || "07:30 AM";
        $("custFreqMins").value = firstBus.frequency_mins || 20;
        $("custBusBay").value = firstBus.bay;
        $("custBusSpeed").value = firstBus.speed_kmh;
        $("custBusSeats").value = firstBus.seats_available;
        $("custBusLat").value = Number(firstBus.current_lat).toFixed(5);
        $("custBusLng").value = Number(firstBus.current_lng).toFixed(5);
        renderManageFleetSelector(overview);
        renderBusDriversManager(overview);
        renderCustomStoppagesList(overview);
      }
      applyUrlParams();
      renderBusControlsAndRoster(overview);
      renderLeafletMap(overview);
      startLiveSync();
    } catch (err) {
      showToast(`Startup error: ${err.message}`);
    }
  }

  init();
})();
