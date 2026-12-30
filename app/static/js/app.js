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

  function colorForDays(days) {
    if (days === null || days === undefined) return '#868e96';
    if (days <= 1) return '#2f9e44';
    if (days <= 3) return '#e6a700';
    if (days <= 6) return '#e8590c';
    return '#c92a2a';
  }

  // --- Mapa ---------------------------------------------------------------

  const [minLon, minLat, maxLon, maxLat] = cfg.bbox;
  const cityBounds = L.latLngBounds([minLat, minLon], [maxLat, maxLon]);

  const map = L.map('map', {
    minZoom: 10,
    maxBounds: cityBounds.pad(0.5),
    maxBoundsViscosity: 0.8,
  }).setView(cfg.center, cfg.zoom);

  L.tileLayer(cfg.tileUrl, { maxZoom: 19, attribution: cfg.tileAttribution }).addTo(map);

  const circuitsLayer = L.geoJSON(null, {
    style: (feature) => circuitStyle(feature, false),
    onEachFeature: (feature, layer) => {
      layer.on('click', (event) => openCircuitPopup(feature, event.latlng));
    },
  }).addTo(map);

  const cluster = L.markerClusterGroup({
    chunkedLoading: true,
    maxClusterRadius: 50,
    disableClusteringAtZoom: 17,
    spiderfyOnMaxZoom: false,
  }).addTo(map);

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
      radius: 7,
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
    // maxHeight: en pantallas bajas el popup hace scroll en vez de salirse del mapa.
    const popup = L.popup({ maxWidth: 340, minWidth: 260, maxHeight: Math.max(240, map.getSize().y - 90) })
      .setLatLng(latlng).setContent(box).openOn(map);
    try {
      const data = await fetchJSON(`/api/containers/${encodeURIComponent(containerId)}/estimate`);
      box.innerHTML = renderEstimate(data);
      box.appendChild(buildReportForm(containerId));
    } catch (err) {
      box.innerHTML = `<h2>Contenedor</h2><p class="sub">${esc(containerId)}</p><p>${esc(err.message)}</p>`;
    }
    popup.update();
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
  $('panel-toggle').addEventListener('click', (event) => {
    const collapsed = $('panel').classList.toggle('collapsed');
    event.target.textContent = collapsed ? 'Mostrar' : 'Ocultar';
    event.target.setAttribute('aria-expanded', String(!collapsed));
    setTimeout(() => map.invalidateSize(), 50);
  });

  setupSearch();
  loadMeta();
  loadCircuits().catch((err) => setStatus(err.message, true));
  loadContainers();
})();
