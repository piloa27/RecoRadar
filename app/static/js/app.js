/* RecoRadar MVD - mapa Leaflet.
 *
 * No hay GPS público en tiempo real de los camiones: todo lo que se muestra
 * como "franja" es una estimación estadística calculada en el servidor.
 */
(() => {
  'use strict';

  const cfg = JSON.parse(document.getElementById('recoradar-config').textContent);
  const WEEKDAYS = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo'];
  const MUNICIPIO_COLORS = {
    A: '#1c7ed6', B: '#ae3ec9', C: '#0ca678', CH: '#f08c00',
    D: '#e03131', E: '#4263eb', F: '#74b816', G: '#d6336c',
  };
  const ZONE_COLOR = '#0b7285';
  const REPORT_LABELS = { passed: 'Pasó el camión', full: 'Está lleno', empty: 'Está vacío' };
  // Mismos umbrales que _confidence() en app/services/estimate.py.
  const CONFIDENCE_HELP = {
    alta: 'Alta: 6 o más levantes registrados ese día de la semana, siempre a horas parecidas (varían 2 horas o menos).',
    media: 'Media: al menos 4 levantes registrados, con horas que varían hasta 4 horas.',
    baja: 'Baja: muy pocos levantes registrados, o a horas muy distintas entre sí. Tomala solo como orientación.',
  };

  const $ = (id) => document.getElementById(id);
  const statusEl = $('status');

  // --- Utilidades ---------------------------------------------------------

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  async function fetchJSON(url, options) {
    let response;
    try {
      response = await fetch(url, options);
    } catch (err) {
      throw new Error('No se pudo conectar con el servidor.');
    }
    let body = null;
    try { body = await response.json(); } catch (err) { /* respuesta sin JSON */ }
    if (!response.ok) {
      throw new Error(body?.error?.message || `Error ${response.status}`);
    }
    return body;
  }

  function setStatus(text, isError = false) {
    statusEl.textContent = text;
    statusEl.classList.toggle('error', isError);
  }

  function debounce(fn, ms) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
  }

  const dayFmt = new Intl.DateTimeFormat('es-UY', {
    timeZone: cfg.timezone, weekday: 'long', day: 'numeric', month: 'numeric',
  });
  const timeFmt = new Intl.DateTimeFormat('es-UY', {
    timeZone: cfg.timezone, hour: '2-digit', minute: '2-digit', hour12: false,
  });
  const dateTimeFmt = new Intl.DateTimeFormat('es-UY', {
    timeZone: cfg.timezone, day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  });
  const fmtDateTime = (iso) => (iso ? dateTimeFmt.format(new Date(iso)) : null);
  // Fecha de hoy en Montevideo como AAAA-MM-DD (el formato en-CA la da así).
  const isoDayFmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: cfg.timezone, year: 'numeric', month: '2-digit', day: '2-digit',
  });
  const todayIso = () => isoDayFmt.format(new Date());

  function colorForDays(days) {
    if (days === null || days === undefined) return '#868e96';
    if (days <= 1) return '#2f9e44';
    if (days <= 3) return '#e6a700';
    if (days <= 6) return '#e8590c';
    return '#c92a2a';
  }
  // Mismos colores, en el orden en que se dibujan en el anillo de los grupos.
  const STATUS_COLORS = ['#2f9e44', '#e6a700', '#e8590c', '#c92a2a', '#868e96'];

  // --- Mapa ---------------------------------------------------------------

  const [minLon, minLat, maxLon, maxLat] = cfg.bbox;
  const cityBounds = L.latLngBounds([minLat, minLon], [maxLat, maxLon]);

  const map = L.map('map', {
    minZoom: 10,
    maxBounds: cityBounds.pad(0.5),
    maxBoundsViscosity: 0.8,
  }).setView(cfg.center, cfg.zoom);

  const mobileLayout = window.matchMedia('(max-width: 720px)');
  const isMobileLayout = () => getComputedStyle(document.body).getPropertyValue('--mobile-layout').trim() === '1';

  function refreshScrollCue(scroller, button, enabled) {
    const remaining = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
    button.hidden = !enabled || remaining <= 12;
  }

  function scrollForMore(scroller) {
    scroller.scrollBy({ top: Math.max(scroller.clientHeight * 0.72, 160), behavior: 'smooth' });
  }

  function centerAboveMobileSheet(latlng) {
    const size = map.getSize();
    const current = map.latLngToContainerPoint(latlng);
    const target = L.point(size.x / 2, Math.max(90, size.y * 0.18));
    const offset = current.subtract(target);
    if (Math.abs(offset.x) > 2 || Math.abs(offset.y) > 2) {
      map.panBy(offset, { animate: true, duration: 0.25 });
    }
  }

  function showMobileSheet(box, latlng) {
    if (latlng) centerAboveMobileSheet(latlng);
    $('container-sheet-content').replaceChildren(box);
    $('container-sheet').hidden = false;
    requestAnimationFrame(updateSheetScrollCue);
  }

  function updatePanelScrollCue() {
    refreshScrollCue(
      $('panel-body'),
      $('panel-scroll-cue'),
      isMobileLayout() && !$('panel').classList.contains('collapsed'),
    );
  }

  function updateSheetScrollCue() {
    refreshScrollCue($('container-sheet-content'), $('container-sheet-scroll-cue'), isMobileLayout() && !$('container-sheet').hidden);
  }

  L.tileLayer(cfg.tileUrl, { maxZoom: 19, attribution: cfg.tileAttribution }).addTo(map);

  // Orden fijo de abajo hacia arriba: circuitos, zonas de Hogares Sustentables
  // y contenedores (que quedan en el panel por defecto, z-index 400). Así un
  // contenedor siempre se puede tocar aunque esté dentro de una zona.
  map.createPane('circuits').style.zIndex = 380;
  map.createPane('zones').style.zIndex = 390;
  map.createPane('userLocation').style.zIndex = 650;

  let userLocationMarker = null;
  let userAccuracyCircle = null;

  function locationErrorMessage(error) {
    if (error.code === 1) return 'El navegador no dio permiso para la ubicación. Permitilo y volvé a tocar el botón.';
    if (error.code === 2) return 'No se pudo determinar tu ubicación. Revisá los servicios de ubicación del dispositivo.';
    if (error.code === 3) return 'La ubicación demoró demasiado. Volvé a intentarlo.';
    return 'No se pudo obtener tu ubicación. Volvé a intentarlo.';
  }

  function locateUser(button) {
    if (!navigator.geolocation) {
      const message = 'Este navegador no permite obtener la ubicación.';
      button.title = message;
      button.setAttribute('aria-label', message);
      setStatus(message, true);
      return;
    }

    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    button.title = 'Obteniendo tu ubicación…';
    button.setAttribute('aria-label', 'Obteniendo tu ubicación');
    setStatus('Obteniendo tu ubicación…');

    navigator.geolocation.getCurrentPosition((position) => {
      const point = L.latLng(position.coords.latitude, position.coords.longitude);
      const accuracy = Math.max(position.coords.accuracy || 0, 10);
      if (userLocationMarker) map.removeLayer(userLocationMarker);
      if (userAccuracyCircle) map.removeLayer(userAccuracyCircle);

      userAccuracyCircle = L.circle(point, {
        pane: 'userLocation',
        radius: accuracy,
        color: '#1c7ed6',
        weight: 1.5,
        fillColor: '#1c7ed6',
        fillOpacity: 0.14,
      }).addTo(map);
      userLocationMarker = L.circleMarker(point, {
        pane: 'userLocation',
        radius: 8,
        color: '#ffffff',
        weight: 3,
        fillColor: '#1c7ed6',
        fillOpacity: 1,
      }).bindTooltip('Tu ubicación', { permanent: true, direction: 'top', offset: [0, -8], className: 'user-location-label' }).addTo(map);

      if (!cityBounds.pad(0.5).contains(point)) map.setMaxBounds(null);
      map.setView(point, Math.max(map.getZoom(), 16), { animate: true });
      button.disabled = false;
      button.removeAttribute('aria-busy');
      button.classList.add('has-location');
      button.title = `Tu ubicación · precisión aproximada ${Math.round(accuracy)} m`;
      button.setAttribute('aria-label', `Volver a mi ubicación. Precisión aproximada ${Math.round(accuracy)} metros`);
      setStatus('Mapa centrado en tu ubicación.');
    }, (error) => {
      const message = locationErrorMessage(error);
      button.disabled = false;
      button.removeAttribute('aria-busy');
      button.title = message;
      button.setAttribute('aria-label', message);
      setStatus(message, true);
      if (isMobileLayout()) {
        $('panel').classList.remove('collapsed');
        $('panel-toggle').textContent = 'Ocultar';
        $('panel-toggle').setAttribute('aria-expanded', 'true');
      }
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 });
  }

  const locationControl = L.control({ position: 'bottomright' });
  locationControl.onAdd = () => {
    const container = L.DomUtil.create('div', 'locate-control');
    const button = L.DomUtil.create('button', 'locate-button', container);
    button.type = 'button';
    button.title = 'Ir a mi ubicación';
    button.setAttribute('aria-label', 'Ir a mi ubicación');
    button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v4m0 12v4M2 12h4m12 0h4"></path></svg>';
    L.DomEvent.disableClickPropagation(container);
    L.DomEvent.disableScrollPropagation(container);
    L.DomEvent.on(button, 'click', () => locateUser(button));
    return container;
  };
  locationControl.addTo(map);

  const circuitsLayer = L.geoJSON(null, {
    pane: 'circuits',
    style: (feature) => circuitStyle(feature, false),
    onEachFeature: (feature, layer) => {
      layer.on('click', (event) => openCircuitPopup(feature, event.latlng));
    },
  }).addTo(map);

  // Ícono de grupo: un anillo con la proporción de cada color entre sus
  // contenedores. El ícono por defecto del plugin pinta según la CANTIDAD
  // (verde <10, amarillo <100, naranja), lo que se confunde con la leyenda.
  function clusterIcon(group) {
    const counts = new Map();
    for (const marker of group.getAllChildMarkers()) {
      const color = marker.options.fillColor;
      counts.set(color, (counts.get(color) || 0) + 1);
    }
    const total = group.getChildCount();
    const stops = [];
    let seen = 0;
    for (const color of STATUS_COLORS) {
      const n = counts.get(color);
      if (!n) continue;
      const from = (seen / total) * 100;
      seen += n;
      stops.push(`${color} ${from.toFixed(2)}% ${((seen / total) * 100).toFixed(2)}%`);
    }
    const size = (total < 10 ? 34 : total < 100 ? 40 : 46) + (isMobileLayout() ? 6 : 0);
    return L.divIcon({
      html: `<div style="background:conic-gradient(${stops.join(', ')})"><span>${total}</span></div>`,
      className: 'cluster-ring',
      iconSize: L.point(size, size),
    });
  }

  const cluster = L.markerClusterGroup({
    iconCreateFunction: clusterIcon,
    chunkedLoading: true,
    maxClusterRadius: 50,
    disableClusteringAtZoom: 17,
    spiderfyOnMaxZoom: false,
  }).addTo(map);

  const zonesLayer = L.geoJSON(null, {
    pane: 'zones',
    style: { color: ZONE_COLOR, weight: 1.5, opacity: 0.9, dashArray: '5 4', fillColor: ZONE_COLOR, fillOpacity: 0.22 },
    onEachFeature: (feature, layer) => {
      layer.on('click', (event) => openZonePopup(feature.properties, event.latlng));
    },
  }).addTo(map);
  let zonesMeta = null;

  const markers = new Map(); // container_id -> marcador
  const circuits = new Map(); // circuit_id -> propiedades
  let circuitFilter = '';
  let includeStale = false;
  let requestSeq = 0;
  let fitToMarkers = false; // circuito sin polígono: se encuadra con sus contenedores

  function circuitStyle(feature, selected) {
    const color = MUNICIPIO_COLORS[(feature.properties.municipio || '').trim()] || '#495057';
    return {
      color,
      weight: selected ? 3 : 1,
      opacity: selected ? 0.95 : 0.55,
      fillColor: color,
      fillOpacity: selected ? 0.14 : 0.04,
    };
  }

  function restyleCircuits() {
    circuitsLayer.eachLayer((layer) => {
      layer.setStyle(circuitStyle(layer.feature, layer.feature.properties.circuit_id === circuitFilter));
    });
  }

  // --- Circuitos ----------------------------------------------------------

  async function loadCircuits() {
    const data = await fetchJSON('/api/circuits');
    circuitsLayer.addData(data);
    const select = $('circuit-filter');
    for (const feature of data.features) {
      const props = feature.properties;
      circuits.set(props.circuit_id, props);
      const option = document.createElement('option');
      option.value = props.circuit_id;
      option.textContent = `${props.name} (${props.container_count})`;
      select.appendChild(option);
    }
  }

  function openCircuitPopup(feature, latlng) {
    const props = feature.properties;
    const box = document.createElement('div');
    box.className = 'popup';
    box.innerHTML = `
      <h2>Circuito ${esc(props.name)}</h2>
      <p class="sub">${esc(props.circuit_id)}${props.municipio ? ` · Municipio ${esc(props.municipio)}` : ''}</p>
      <p>${esc(props.frequency || 'Sin turno declarado')}</p>
      <p>${esc(props.container_count)} contenedores con datos recientes.</p>`;
    const button = document.createElement('button');
    button.type = 'button';
    const active = circuitFilter === props.circuit_id;
    button.textContent = active ? 'Ver todos los circuitos' : 'Ver solo este circuito';
    button.addEventListener('click', () => {
      setCircuitFilter(active ? '' : props.circuit_id);
      map.closePopup();
    });
    box.appendChild(button);
    L.popup({ maxWidth: 300 }).setLatLng(latlng).setContent(box).openOn(map);
  }

  function setCircuitFilter(circuitId) {
    circuitFilter = circuitId;
    $('circuit-filter').value = circuitId;
    restyleCircuits();
    fitToMarkers = Boolean(circuitId);
    circuitsLayer.eachLayer((layer) => {
      if (circuitId && layer.feature.properties.circuit_id === circuitId) {
        map.fitBounds(layer.getBounds(), { padding: [30, 30] });
        fitToMarkers = false;
      }
    });
    resetContainers();
  }

  // --- Zonas de Hogares Sustentables --------------------------------------

  async function loadZones() {
    const data = await fetchJSON('/api/zones');
    zonesMeta = data.meta;
    zonesLayer.addData(data);
  }

  function openZonePopup(props, latlng) {
    const inHome = props.kind === 'intradomiciliario';
    const date = props.delivered_on ? props.delivered_on.split('-').reverse().join('/') : null;
    const pending = Boolean(props.delivered_on) && props.delivered_on > todayIso();
    const rows = [
      ['Residuos mezclados', props.mixed_pickup],
      ['Reciclables', props.recyclables_pickup],
      [pending ? 'Entrega prevista' : 'Entrega', date],
      ['Hogares', props.households],
      ['Contenedores retirados de la calle', props.removed_containers],
      ['Dirección', props.address],
      ['Límites', props.boundaries],
      ['Equipamiento', props.equipment],
      ['Islas de reciclables', props.recycling_points],
    ].filter(([, value]) => value);

    const box = document.createElement('div');
    box.className = 'popup zone';
    box.innerHTML = `
      <h2>${esc(props.name)}</h2>
      <p class="sub">Programa Hogares Sustentables · ${inHome ? 'contenedores en cada hogar' : 'contenedores dentro del predio'}</p>
      <p>${pending
        ? 'La IM anunció la entrega de contenedores para usar dentro de los hogares de esta zona. Después retira los de la calle.'
        : `Acá los residuos se sacan en contenedores que están dentro de ${inHome ? 'cada hogar' : 'el predio'}: la IM retira los de la calle.`}</p>
      ${rows.length ? `<table><tbody>${rows.map(([label, value]) => `<tr><th scope="row">${esc(label)}</th><td>${esc(value)}</td></tr>`).join('')}</tbody></table>` : ''}
      <p class="disclaimer">Días y horarios declarados por la IM en el mapa del programa${zonesMeta?.synced_at ? `, leídos el ${esc(fmtDateTime(zonesMeta.synced_at))}` : ''}. No son una estimación de RecoRadar.${zonesMeta?.source_url ? ` <a href="${esc(zonesMeta.source_url)}" target="_blank" rel="noopener noreferrer">Ver el programa</a>` : ''}</p>`;
    if (isMobileLayout()) {
      showMobileSheet(box, latlng);
      return;
    }
    // El margen izquierdo evita que el título quede debajo de los botones de zoom.
    L.popup({ maxWidth: 340, minWidth: 240, maxHeight: Math.max(240, map.getSize().y - 90), autoPanPaddingTopLeft: [56, 10] })
      .setLatLng(latlng).setContent(box).openOn(map);
  }

  // --- Contenedores -------------------------------------------------------

  function resetContainers() {
    cluster.clearLayers();
    markers.clear();
    loadContainers();
  }

  function visibleBbox() {
    const view = map.getBounds().pad(0.25);
    const west = Math.max(view.getWest(), minLon - 0.3);
    const east = Math.min(view.getEast(), maxLon + 0.3);
    const south = Math.max(view.getSouth(), minLat - 0.3);
    const north = Math.min(view.getNorth(), maxLat + 0.3);
    if (west >= east || south >= north) return null;
    return [west, south, east, north].map((n) => n.toFixed(5)).join(',');
  }

  async function loadContainers() {
    if (!map.hasLayer(cluster)) return;
    const params = new URLSearchParams();
    if (circuitFilter) {
      params.set('circuit_id', circuitFilter);
    } else {
      const bbox = visibleBbox();
      if (!bbox) return;
      params.set('bbox', bbox);
    }
    if (includeStale) params.set('include_stale', '1');

    const seq = ++requestSeq;
    try {
      const data = await fetchJSON(`/api/containers?${params}`);
      if (seq !== requestSeq) return; // llegó una respuesta vieja
      const fresh = [];
      for (const feature of data.features) {
        const id = feature.properties.container_id;
        if (markers.has(id)) continue;
        const marker = makeMarker(feature);
        markers.set(id, marker);
        fresh.push(marker);
      }
      cluster.addLayers(fresh);
      if (fitToMarkers && fresh.length) {
        fitToMarkers = false;
        map.fitBounds(L.latLngBounds(fresh.map((m) => m.getLatLng())), { padding: [30, 30], maxZoom: 17 });
      }
      if (!markers.size) {
        setStatus('No hay contenedores cargados en esta zona.');
      } else {
        setStatus(`${markers.size} contenedores cargados${data.meta.truncated ? ' (resultado recortado: acercá el mapa)' : ''}.`);
      }
    } catch (err) {
      if (seq === requestSeq) setStatus(err.message, true);
    }
  }

  function makeMarker(feature) {
    const [lon, lat] = feature.geometry.coordinates;
    const props = feature.properties;
    const marker = L.circleMarker([lat, lon], {
      radius: isMobileLayout() ? 9 : 7,
      color: '#ffffff',
      weight: 1.5,
      fillColor: colorForDays(props.days_without_pickup),
      fillOpacity: props.inactive ? 0.45 : 0.95,
    });
    marker.on('click', () => openContainerPopup(props.container_id, marker.getLatLng()));
    return marker;
  }

  // --- Popup de contenedor: estimación y reportes -------------------------

  async function openContainerPopup(containerId, latlng) {
    const box = document.createElement('div');
    box.className = 'popup';
    box.innerHTML = `<h2>Contenedor</h2><p class="sub">${esc(containerId)}</p><p>Calculando estimación…</p>`;
    let popup = null;
    if (isMobileLayout()) {
      showMobileSheet(box, latlng);
    } else {
      // maxHeight: en pantallas bajas el popup hace scroll en vez de salirse del mapa.
      popup = L.popup({ maxWidth: 340, minWidth: 260, maxHeight: Math.max(240, map.getSize().y - 90) })
        .setLatLng(latlng).setContent(box).openOn(map);
    }
    try {
      const data = await fetchJSON(`/api/containers/${encodeURIComponent(containerId)}/estimate`);
      box.innerHTML = renderEstimate(data);
      box.appendChild(buildReportForm(containerId));
    } catch (err) {
      box.innerHTML = `<h2>Contenedor</h2><p class="sub">${esc(containerId)}</p><p>${esc(err.message)}</p>`;
    }
    if (popup) popup.update();
    else requestAnimationFrame(updateSheetScrollCue);
  }

  function confidenceTip(window, windowDays) {
    const parts = [CONFIDENCE_HELP[window.confidence] || ''];
    if (window.basis === 'declared_schedule') {
      parts.push('Acá no hay historial: es el turno declarado por la IM, no una medición.');
    } else {
      parts.push(`Este día: ${window.samples} levantes en ${windowDays} días.`);
      parts.push(window.basis === 'all_days'
        ? 'Son pocos, así que la franja se calculó con los levantes de todos los días juntos.'
        : `La hora varió unos ${window.iqr_minutes} minutos.`);
    }
    return parts.join(' ');
  }

  function slotText(start, end) {
    const sameDay = start.weekday === end.weekday;
    return `${WEEKDAYS[start.weekday]} ${start.time} – ${sameDay ? '' : `${WEEKDAYS[end.weekday]} `}${end.time}`;
  }

  function renderNextWindow(estimate) {
    const next = estimate.next_window;
    if (!next) {
      return '<div class="next fallback"><small>Próximo paso</small><strong>Sin datos suficientes para estimar</strong></div>';
    }
    const start = new Date(next.start);
    const end = new Date(next.end);
    const sameDay = dayFmt.format(start) === dayFmt.format(end);
    const range = `${dayFmt.format(start)}, entre ${timeFmt.format(start)} y ${sameDay ? '' : `${dayFmt.format(end)} `}${timeFmt.format(end)}`;
    const historical = estimate.method === 'historical';
    const title = next.in_progress ? 'Franja estimada en curso' : 'Próxima franja estimada';
    return `<div class="next${historical ? '' : ' fallback'}">
      <small>${title}</small>
      <strong>${esc(range)}</strong>
      ${historical ? '' : '<span>Según el turno declarado por la IM (sin historial suficiente). <span class="chip tip baja" title="Sin historial de levantes: se muestra el turno completo declarado por la IM, no una medición.">Confianza baja</span></span>'}
    </div>`;
  }

  function renderEstimate(data) {
    const { container, estimate } = data;
    const parts = [];
    parts.push(`<h2>Contenedor ${esc(container.circuit_name)} · ${esc(container.position)}</h2>`);
    parts.push(`<p class="sub">${esc(container.container_id)}</p>`);

    if (container.inactive) {
      parts.push('<p><span class="chip baja">La IM lo informa como inactivo</span></p>');
    }
    if (container.days_without_pickup !== null && container.days_without_pickup !== undefined) {
      const days = container.days_without_pickup;
      const when = fmtDateTime(container.status_at);
      const text = days === 0 ? 'Levantado en las últimas 24 horas' : `${days} ${days === 1 ? 'día' : 'días'} sin levantar`;
      parts.push(`<p><span class="chip" style="background:${colorForDays(days)};color:#fff">${esc(text)}</span>${when ? ` <span class="sub">dato IM del ${esc(when)}</span>` : ''}</p>`);
    } else if (container.last_pickup_at) {
      parts.push(`<p class="sub">Fuera del feed en vivo. Último levante registrado: ${esc(fmtDateTime(container.last_pickup_at))}.</p>`);
    }

    parts.push(renderNextWindow(estimate));

    if (estimate.method === 'historical') {
      const chips = [];
      if (estimate.next_window) chips.push(`<span class="chip tip ${esc(estimate.next_window.confidence)}" title="${esc(CONFIDENCE_HELP[estimate.next_window.confidence] || '')}">Confianza ${esc(estimate.next_window.confidence)}</span>`);
      chips.push(`<span class="chip">~${esc(estimate.pickups_per_week)} levantes por semana</span>`);
      parts.push(`<p>${chips.join('')}</p>`);

      const rows = estimate.weekdays.map((w) => `
        <tr>
          <td>${esc(slotText(w.start, w.end))}</td>
          <td>${w.probability === null ? '–' : `${Math.round(w.probability * 100)}%`}</td>
          <td><span class="chip tip ${esc(w.confidence)}" title="${esc(confidenceTip(w, estimate.window_days))}">${esc(w.confidence)}</span></td>
        </tr>`).join('');
      parts.push(`<table>
        <thead><tr><th>Franja habitual (p25–p75)</th><th><span class="tip" title="Proporción de semanas en que hubo levante ese día.">Semanas</span></th><th><span class="tip" title="Qué tan fiable es la franja: depende de cuántos levantes hay registrados y de cuánto varía la hora.">Confianza</span></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`);
      parts.push(`<details class="help">
        <summary>¿Qué significa la confianza?</summary>
        <p>Indica qué tan fiable es la franja de ese día. Depende de cuántos levantes hay registrados y de cuánto cambió la hora de uno a otro.</p>
        <ul>
          <li><span class="chip alta">alta</span> 6 o más levantes ese día de la semana, a horas parecidas (varían 2 horas o menos).</li>
          <li><span class="chip media">media</span> al menos 4 levantes, con horas que varían hasta 4 horas.</li>
          <li><span class="chip baja">baja</span> muy pocos levantes, o a horas muy distintas. También cuando solo hay turno declarado por la IM.</li>
        </ul>
        <p>Con confianza baja el camión puede pasar bastante antes o después de la franja.</p>
      </details>`);
      const crowd = estimate.sources.crowdsourced || 0;
      parts.push(`<p class="sub">Basado en ${esc(estimate.samples)} levantes de los últimos ${esc(estimate.window_days)} días${crowd ? ` (${esc(crowd)} informados por usuarios)` : ''}. "Semanas" es la proporción de semanas en que hubo levante ese día.</p>`);
    }

    if (container.frequency) {
      parts.push(`<p class="sub"><strong>Turno declarado:</strong> ${esc(container.frequency)}</p>`);
    }
    const reports = data.reports_last_24h || {};
    const reported = Object.entries(reports).filter(([, count]) => count > 0)
      .map(([kind, count]) => `${REPORT_LABELS[kind].toLowerCase()} (${count})`);
    if (reported.length) {
      parts.push(`<p class="sub">Reportes de usuarios en 24 h: ${esc(reported.join(', '))}.</p>`);
    }
    parts.push(`<p class="disclaimer">${esc(estimate.disclaimer)}</p>`);
    return parts.join('');
  }

  function buildReportForm(containerId) {
    const form = document.createElement('div');
    form.className = 'report';
    form.innerHTML = `
      <p>¿Qué ves en este contenedor?</p>
      <div class="buttons"></div>
      <input type="text" maxlength="${Number(cfg.noteMaxLength)}" placeholder="Nota opcional" aria-label="Nota opcional">
      <p class="result" aria-live="polite"></p>`;
    const buttons = form.querySelector('.buttons');
    const note = form.querySelector('input');
    const result = form.querySelector('.result');

    for (const [type, label] of Object.entries(REPORT_LABELS)) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = type === 'passed' ? '' : 'secondary';
      button.textContent = label;
      button.addEventListener('click', async () => {
        buttons.querySelectorAll('button').forEach((b) => { b.disabled = true; });
        result.classList.remove('error');
        result.textContent = 'Enviando…';
        try {
          const payload = { container_id: containerId, report_type: type };
          if (note.value.trim()) payload.note = note.value.trim();
          const data = await fetchJSON('/api/reports', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          result.textContent = data.message || 'Reporte registrado.';
          note.value = '';
        } catch (err) {
          result.classList.add('error');
          result.textContent = err.message;
        } finally {
          buttons.querySelectorAll('button').forEach((b) => { b.disabled = false; });
        }
      });
      buttons.appendChild(button);
    }
    return form;
  }

  // --- Búsqueda de direcciones --------------------------------------------

  let searchMarker = null;

  function setupSearch() {
    const form = $('search-form');
    if (!form) return;
    const input = $('search-input');
    const list = $('search-results');
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const query = input.value.trim();
      list.innerHTML = '';
      if (query.length < 3) return;
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      try {
        const data = await fetchJSON(`/api/geocode?q=${encodeURIComponent(query)}`);
        if (!data.results.length) {
          list.innerHTML = '<li class="empty">Sin resultados en Montevideo.</li>';
        }
        for (const item of data.results) {
          const li = document.createElement('li');
          const button = document.createElement('button');
          button.type = 'button';
          button.textContent = item.label;
          button.addEventListener('click', () => {
            if (searchMarker) searchMarker.remove();
            searchMarker = L.marker([item.lat, item.lon]).addTo(map).bindPopup(esc(item.label));
            map.setView([item.lat, item.lon], 17);
            list.innerHTML = '';
          });
          li.appendChild(button);
          list.appendChild(li);
        }
      } catch (err) {
        list.innerHTML = `<li class="empty">${esc(err.message)}</li>`;
      } finally {
        submit.disabled = false;
      }
    });
  }

  // --- Estado de los datos ------------------------------------------------

  async function loadMeta() {
    const el = $('meta');
    try {
      const meta = await fetchJSON('/api/meta');
      if (!meta.dataset) {
        el.innerHTML = 'Todavía no hay datos cargados. Corré <code>flask sync</code> o <code>flask sync --seed-mock</code>.';
        return;
      }
      const lines = [];
      if (meta.dataset === 'mock') lines.push('<span class="mock">Datos de PRUEBA (mock), no reales.</span>');
      else lines.push('Fuente: datos abiertos de la Intendencia de Montevideo.');
      if (meta.live_feed_at) lines.push(`Estado de contenedores: ${esc(fmtDateTime(meta.live_feed_at))}.`);
      if (meta.history_snapshot_at) lines.push(`Historial de levantes hasta: ${esc(fmtDateTime(meta.history_snapshot_at))}.`);
      lines.push(`${esc(meta.counts.containers)} contenedores · ${esc(meta.counts.circuits)} circuitos.`);
      if (meta.counts.zones) {
        lines.push(`${esc(meta.counts.zones)} zonas de Hogares Sustentables${meta.zones_synced_at ? ` (mapa de la IM leído el ${esc(fmtDateTime(meta.zones_synced_at))})` : ''}.`);
      }
      el.innerHTML = lines.join('<br>');
    } catch (err) {
      el.textContent = err.message;
    }
  }

  // --- Eventos ------------------------------------------------------------

  map.on('moveend', debounce(() => { if (!circuitFilter) loadContainers(); }, 250));

  $('circuit-filter').addEventListener('change', (event) => setCircuitFilter(event.target.value));
  $('include-stale').addEventListener('change', (event) => {
    includeStale = event.target.checked;
    resetContainers();
  });
  $('layer-containers').addEventListener('change', (event) => {
    if (event.target.checked) { map.addLayer(cluster); loadContainers(); } else { map.removeLayer(cluster); }
  });
  $('layer-circuits').addEventListener('change', (event) => {
    if (event.target.checked) map.addLayer(circuitsLayer); else map.removeLayer(circuitsLayer);
  });
  $('layer-zones').addEventListener('change', (event) => {
    if (event.target.checked) map.addLayer(zonesLayer); else map.removeLayer(zonesLayer);
  });
  $('panel-toggle').addEventListener('click', (event) => {
    const collapsed = $('panel').classList.toggle('collapsed');
    event.target.textContent = collapsed ? (isMobileLayout() ? 'Mas info y filtros' : 'Mostrar') : 'Ocultar';
    event.target.setAttribute('aria-expanded', String(!collapsed));
    requestAnimationFrame(updatePanelScrollCue);
    setTimeout(() => map.invalidateSize(), 50);
  });
  $('panel-body').addEventListener('scroll', updatePanelScrollCue, { passive: true });
  $('container-sheet-content').addEventListener('scroll', updateSheetScrollCue, { passive: true });
  $('panel-scroll-cue').addEventListener('click', () => scrollForMore($('panel-body')));
  $('container-sheet-scroll-cue').addEventListener('click', () => scrollForMore($('container-sheet-content')));
  $('container-sheet-close').addEventListener('click', () => {
    $('container-sheet').hidden = true;
    updateSheetScrollCue();
  });

  new MutationObserver(() => requestAnimationFrame(updatePanelScrollCue))
    .observe($('panel-body'), { childList: true, subtree: true, characterData: true });
  new MutationObserver(() => requestAnimationFrame(updateSheetScrollCue))
    .observe($('container-sheet-content'), { childList: true, subtree: true, characterData: true });

  function syncMobileLayout() {
    if (isMobileLayout()) {
      $('panel').classList.add('collapsed');
      $('panel-toggle').textContent = 'Mas info y filtros';
      $('panel-toggle').setAttribute('aria-expanded', 'false');
    } else {
      $('panel-toggle').textContent = 'Ocultar';
      $('panel-toggle').setAttribute('aria-expanded', 'true');
      $('container-sheet').hidden = true;
    }
    markers.forEach((marker) => marker.setRadius(isMobileLayout() ? 9 : 7));
    requestAnimationFrame(() => {
      updatePanelScrollCue();
      updateSheetScrollCue();
    });
    requestAnimationFrame(() => map.invalidateSize());
  }
  mobileLayout.addEventListener('change', syncMobileLayout);
  syncMobileLayout();

  setupSearch();
  loadMeta();
  loadCircuits().catch((err) => setStatus(err.message, true));
  loadZones().catch((err) => setStatus(err.message, true));
  loadContainers();
})();
