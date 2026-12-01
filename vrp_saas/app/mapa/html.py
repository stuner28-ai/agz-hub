"""Mapa HTML autocontenido (Leaflet) a partir del GeoJSON del resultado.

Seguridad: los datos provienen del cliente (IDs, nombres, detalles). Se incrustan como JSON con "<" escapado dentro
de <script type="application/json"> y el DOM se arma con textContent: nunca se interpola texto del cliente en HTML.
Tiles configurables del lado del servidor: VRP_MAPA_TILES_URL / VRP_MAPA_TILES_ATRIBUCION.
"""
from __future__ import annotations

import html
import json
import os

from app.cdm import ResultadoOptimizacion

from .geojson import resultado_a_geojson

LEAFLET_VERSION = "1.9.4"
_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
_ATRIB = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'


def _json_seguro(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace(
        "&", "\\u0026")


def resultado_a_html(res: ResultadoOptimizacion, titulo: str = "Plan de ruteo") -> str:
    config = {"tiles": os.getenv("VRP_MAPA_TILES_URL", _TILES),
              "atribucion": os.getenv("VRP_MAPA_TILES_ATRIBUCION", _ATRIB)}
    return (_PLANTILLA
            .replace("__LEAFLET__", LEAFLET_VERSION)
            .replace("__TITULO__", html.escape(titulo))
            .replace("__DATOS__", _json_seguro(resultado_a_geojson(res)))
            .replace("__CONFIG__", _json_seguro(config)))


_PLANTILLA = r"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITULO__</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/__LEAFLET__/leaflet.min.css" crossorigin="anonymous">
<style>
  :root { --fondo:#f8fafc; --panel:#ffffff; --texto:#0f172a; --suave:#64748b; --borde:#e2e8f0; --rechazo:#475569; }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; font:14px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
               color:var(--texto); background:var(--fondo); }
  #app { display:flex; height:100%; }
  #panel { width:340px; flex:none; overflow:auto; background:var(--panel); border-right:1px solid var(--borde);
           padding:16px; }
  #mapa { flex:1; min-height:300px; }
  h1 { font-size:16px; margin:0 0 4px; }
  h2 { font-size:12px; text-transform:uppercase; letter-spacing:.06em; color:var(--suave); margin:18px 0 8px; }
  .estado { color:var(--suave); font-size:12px; }
  .kpis { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:12px; }
  .kpi { border:1px solid var(--borde); border-radius:8px; padding:8px; }
  .kpi b { display:block; font-size:18px; font-variant-numeric:tabular-nums; }
  .kpi span { color:var(--suave); font-size:12px; }
  .veh { display:flex; gap:8px; align-items:flex-start; padding:6px 0; border-bottom:1px solid var(--borde); }
  .veh input { margin-top:3px; }
  .muestra { width:12px; height:12px; border-radius:3px; flex:none; margin-top:3px; }
  .veh small, .rech small { color:var(--suave); display:block; }
  .rech { padding:6px 0; border-bottom:1px solid var(--borde); cursor:pointer; }
  .rech:hover { background:var(--fondo); }
  .codigo { font-family:ui-monospace, monospace; font-size:12px; }
  .aviso { background:#fef3c7; border:1px solid #fcd34d; border-radius:6px; padding:8px; font-size:12px; margin-top:8px; }
  .num { display:flex; align-items:center; justify-content:center; width:24px; height:24px; border-radius:50%;
         color:#fff; font:600 12px system-ui, sans-serif; border:2px solid #fff; box-shadow:0 1px 3px rgba(0,0,0,.4); }
  .dep { width:18px; height:18px; background:#0f172a; border:3px solid #fff; border-radius:3px;
         box-shadow:0 1px 3px rgba(0,0,0,.5); }
  .x { display:flex; align-items:center; justify-content:center; width:20px; height:20px; border-radius:50%;
       background:var(--rechazo); color:#fff; font:700 13px system-ui; border:2px solid #fff; }
  .pop table { border-collapse:collapse; }
  .pop td { padding:1px 6px 1px 0; vertical-align:top; }
  .pop td:first-child { color:var(--suave); white-space:nowrap; }
  .pop strong { display:block; margin-bottom:4px; }
  @media (max-width: 720px) {
    #app { flex-direction:column; }
    #panel { width:auto; max-height:42vh; border-right:none; border-bottom:1px solid var(--borde); }
  }
</style>
</head>
<body>
<div id="app">
  <aside id="panel">
    <h1 id="titulo"></h1>
    <div class="estado" id="estado"></div>
    <div class="kpis" id="kpis"></div>
    <div id="avisos"></div>
    <h2>Vehículos</h2>
    <div id="vehiculos"></div>
    <h2>Pedidos rechazados</h2>
    <div id="rechazados"></div>
  </aside>
  <div id="mapa"></div>
</div>
<script type="application/json" id="datos">__DATOS__</script>
<script type="application/json" id="config">__CONFIG__</script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/__LEAFLET__/leaflet.min.js" crossorigin="anonymous"></script>
<script>
(function () {
  "use strict";
  var D = JSON.parse(document.getElementById("datos").textContent);
  var C = JSON.parse(document.getElementById("config").textContent);
  var P = D.properties, R = P.resumen;

  function el(tag, cls, texto) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (texto !== undefined && texto !== null) e.textContent = String(texto);
    return e;
  }
  function popup(titulo, filas) {
    var c = el("div", "pop"); c.appendChild(el("strong", null, titulo));
    var t = el("table");
    filas.forEach(function (f) {
      if (f[1] === null || f[1] === undefined || f[1] === "") return;
      var tr = el("tr"); tr.appendChild(el("td", null, f[0])); tr.appendChild(el("td", null, f[1])); t.appendChild(tr);
    });
    c.appendChild(t); return c;
  }

  // ---- Panel ----
  document.getElementById("titulo").textContent = "Plan de ruteo · " + P.empresa_id;
  document.getElementById("estado").textContent = "Solver: " + P.estado_solver +
    (P.cartografia ? " · Red vial: " + Object.keys(P.cartografia.fuente_por_perfil).map(function (k) {
      return k + "=" + P.cartografia.fuente_por_perfil[k]; }).join(", ") : "");
  var kpis = [["Ruteados", R.pedidos_ruteados + " / " + R.pedidos_recibidos], ["Rechazados", R.pedidos_rechazados],
              ["Vehículos", R.vehiculos_utilizados + " (" + R.viajes + " viajes)"], ["Distancia", R.distancia_total_km + " km"],
              ["Costo", Math.round(R.costo_total).toLocaleString("es-AR")], ["Cómputo", R.tiempo_computo_seg + " s"]];
  kpis.forEach(function (k) { var d = el("div", "kpi"); d.appendChild(el("b", null, k[1])); d.appendChild(el("span", null, k[0]));
    document.getElementById("kpis").appendChild(d); });
  ((P.cartografia && P.cartografia.advertencias) || []).forEach(function (a) {
    document.getElementById("avisos").appendChild(el("div", "aviso", a)); });

  if (!window.L) {
    document.getElementById("mapa").appendChild(el("div", "aviso",
      "No se pudo cargar Leaflet (sin acceso a cdnjs). Los datos del plan siguen disponibles en el panel."));
  }
  var map = window.L ? L.map("mapa") : null;
  if (map) L.tileLayer(C.tiles, { maxZoom: 19, attribution: C.atribucion }).addTo(map);
  var grupos = {}, rechazados = window.L ? L.layerGroup() : null, limites = [], marcadoresRech = {};
  function grupo(v) { if (!grupos[v]) grupos[v] = window.L ? L.layerGroup() : null; return grupos[v]; }

  D.features.forEach(function (f) {
    var p = f.properties, g = f.geometry;
    if (g.type === "Point") limites.push([g.coordinates[1], g.coordinates[0]]);
    else g.coordinates.forEach(function (c) { limites.push([c[1], c[0]]); });
    if (!map) return;
    var ll = g.type === "Point" ? [g.coordinates[1], g.coordinates[0]] : null;
    if (p.tipo === "ruta") {
      L.polyline(g.coordinates.map(function (c) { return [c[1], c[0]]; }),
        { color: p.color, weight: 4, opacity: .85, dashArray: p.viaje > 1 ? "8 6" : null })
        .bindPopup(popup(p.vehiculo_id + " · viaje " + p.viaje, [
          ["Horario", p.salida + " → " + p.regreso], ["Distancia", p.distancia_km + " km"],
          ["Paradas", p.paradas], ["Clases", (p.clases_carga || []).join(", ")],
          ["Uso", "peso " + p.peso_pct + "% · vol " + p.volumen_pct + "% · piso " + p.piso_pct + "%"],
          ["Chofer", p.chofer_id], ["Trazado", p.trazado + " (" + p.perfil_ruteo + ")"]]))
        .addTo(grupo(p.vehiculo_id));
    } else if (p.tipo === "parada") {
      var n = el("div", "num", p.viaje > 1 ? p.viaje + "." + p.secuencia : p.secuencia);
      n.style.background = p.color;
      if (p.viaje > 1) { n.style.width = "30px"; n.style.borderRadius = "12px"; }
      var transito = p.tiempo_en_transito_min + " min" + (p.tiempo_max_en_transito_min ? " (máx " + p.tiempo_max_en_transito_min + ")" : "");
      L.marker(ll, { icon: L.divIcon({ html: n, className: "", iconSize: [24, 24], iconAnchor: [12, 12] }) })
        .bindPopup(popup(p.pedido_id + " · " + p.cliente_id, [
          ["Vehículo", p.vehiculo_id + " · viaje " + p.viaje + " · parada " + p.secuencia],
          ["Llegada", p.llegada], ["Descarga", p.inicio_servicio + " → " + p.fin_servicio],
          ["Espera", p.espera_min ? p.espera_min + " min" : null], ["Ventana", p.ventana],
          ["Carga", p.clase_carga + " / " + p.rango_termico], ["Tránsito", transito],
          ["Consumo", p.peso_kg + " kg · " + p.volumen_m3 + " m³ · " + p.piso_m2 + " m² piso"]]))
        .addTo(grupo(p.vehiculo_id));
    } else if (p.tipo === "deposito") {
      L.marker(ll, { icon: L.divIcon({ html: el("div", "dep"), className: "", iconSize: [18, 18], iconAnchor: [9, 9] }),
                     zIndexOffset: 1000 }).bindPopup(popup("Depósito " + p.id, [["Nombre", p.nombre]])).addTo(map);
    } else if (p.tipo === "rechazado") {
      var filas = [["Código", p.codigo], ["Etapa", p.etapa], ["Detalle", p.detalle]];
      (p.sugerencias || []).forEach(function (s, i) { filas.push(["→ " + (p.restricciones_limitantes[i] || ""), s]); });
      marcadoresRech[p.pedido_id] = L.marker(ll, { icon: L.divIcon({ html: el("div", "x", "×"), className: "",
        iconSize: [20, 20], iconAnchor: [10, 10] }) }).bindPopup(popup(p.pedido_id + " · rechazado", filas),
        { maxWidth: 320 }).addTo(rechazados);
    }
  });

  // ---- Leyenda de vehículos con capas conmutables ----
  var cont = document.getElementById("vehiculos");
  (P.jornadas || []).forEach(function (j) {
    var fila = el("label", "veh"), chk = el("input"); chk.type = "checkbox"; chk.checked = true;
    var m = el("span", "muestra"); m.style.background = P.colores[j.vehiculo_id];
    var txt = el("div"); txt.appendChild(el("span", null, j.vehiculo_id));
    txt.appendChild(el("small", null, j.inicio + "–" + j.fin + " · " + j.viajes + " viaje(s) · " + j.pedidos +
      " pedidos · " + j.distancia_km + " km"));
    (j.pausas || []).forEach(function (pa) {
      txt.appendChild(el("small", null, pa.nombre + " " + pa.inicio + "–" + pa.fin + " (" + pa.lugar + ")")); });
    fila.appendChild(chk); fila.appendChild(m); fila.appendChild(txt); cont.appendChild(fila);
    chk.addEventListener("change", function () { var gr = grupos[j.vehiculo_id];
      if (map && gr) { if (chk.checked) gr.addTo(map); else map.removeLayer(gr); } });
  });
  if (!(P.jornadas || []).length) cont.appendChild(el("div", "estado", "Ningún vehículo utilizado"));

  var lr = document.getElementById("rechazados");
  D.features.filter(function (f) { return f.properties.tipo === "rechazado"; }).forEach(function (f) {
    var p = f.properties, d = el("div", "rech");
    d.appendChild(el("span", null, p.pedido_id + " "));
    d.appendChild(el("span", "codigo", p.codigo));
    if (p.sugerencias && p.sugerencias.length) d.appendChild(el("small", null, p.sugerencias[0]));
    d.addEventListener("click", function () { var mk = marcadoresRech[p.pedido_id];
      if (map && mk) { map.setView(mk.getLatLng(), Math.max(map.getZoom(), 15)); mk.openPopup(); } });
    lr.appendChild(d);
  });
  if (!lr.childNodes.length) lr.appendChild(el("div", "estado", "Ninguno"));

  if (map) {
    Object.keys(grupos).forEach(function (v) { grupos[v].addTo(map); });
    rechazados.addTo(map);
    if (limites.length) map.fitBounds(limites, { padding: [30, 30] }); else map.setView([0, 0], 2);
  }
})();
</script>
</body>
</html>
"""
