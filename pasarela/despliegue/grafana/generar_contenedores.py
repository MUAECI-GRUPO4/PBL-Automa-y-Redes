#!/usr/bin/env python3
"""Genera contenedores.json: estado, salud y consumo de los contenedores del despliegue (datos de Telegraf).

Uso: python3 generar_contenedores.py   -> escribe contenedores.json junto a este script.
Necesita el servicio telegraf (compose.monitor.yml), que escribe las medidas docker_* en InfluxDB.
"""
import json

import generar_maqueta as m

SRV = 'r["com.docker.compose.service"]'
# un color fijo por servicio (los simuladores, en gris: son intercambiables)
COLOR_SRV = {"pasarela": "#338ced", "mosquitto": "#e76624", "alimentador": "#00a888", "influxdb": "#d28e05",
             "grafana": "#e24d8b", "telegraf": "#0aac23", "plc-sim-camara": "#8e9196",
             "plc-sim-backcover": "#8e9196", "plc-sim-prensa": "#8e9196", "plc-sim-out": "#8e9196"}
ESTADO = {3: ("Sano", m.GOOD), 2: ("En marcha", m.AZUL), 1: ("Arrancando", m.WARN), -1: ("Con fallos", m.CRIT),
          0: ("Parado", m.CRIT)}

ULTIMO_ESTADO = f"""est = from(bucket: "planta") |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "docker_container_status" and r._field == "uptime_ns")
  |> last()
  |> map(fn: (r) => ({{srv: {SRV}, imagen: r.container_image, corriendo: r.container_status == "running", uptime: r._value}}))
  |> group()
sal = from(bucket: "planta") |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "docker_container_health" and r._field == "health_status")
  |> last()
  |> map(fn: (r) => ({{srv: {SRV}, salud: r._value}}))
  |> group()
codigo = (r) => if not r.corriendo then 0
  else if not exists r.salud then 2
  else if r.salud == "healthy" then 3
  else if r.salud == "starting" then 1
  else -1
import "join"
estado = join.left(left: est, right: sal, on: (l, r) => l.srv == r.srv, as: (l, r) => ({{l with salud: r.salud}}))
"""


def colores():
    return [{"matcher": {"id": "byName", "options": n},
             "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
            for n, c in COLOR_SRV.items()]


def serie(titulo, x, y, w, h, query, unidad, descripcion=""):
    p = m.panel("timeseries", titulo, x, y, w, h, query, descripcion)
    p["fieldConfig"]["defaults"] = {"unit": unidad, "min": 0,
                                    "custom": {"lineWidth": 2, "fillOpacity": 6, "showPoints": "never",
                                               "drawStyle": "line", "lineInterpolation": "smooth",
                                               "gradientMode": "opacity", "axisSoftMin": 0}}
    p["fieldConfig"]["overrides"] = colores()
    p["options"] = {"legend": {"showLegend": True, "displayMode": "table", "placement": "right",
                               "calcs": ["lastNotNull", "max"], "sortBy": "Last *", "sortDesc": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}}
    return p


def por_servicio(medida, campo, extra="", conversion="r._value"):
    return f"""from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "{medida}" and r._field == "{campo}"{extra})
  |> map(fn: (r) => ({{_time: r._time, _value: float(v: {conversion}), _field: {SRV}}}))
  |> group(columns: ["_field"])
  |> aggregateWindow(every: v.windowPeriod, fn: mean, createEmpty: false)
"""


def construir():
    m._id[0] = 0
    paneles = []
    y = 0
    paneles.append(m.fila("Estado ahora", y)); y += 1

    q = ULTIMO_ESTADO + """estado
  |> map(fn: (r) => ({k: 1, srv: r.srv, _value: codigo(r: r)}))
  |> group() |> pivot(rowKey: ["k"], columnKey: ["srv"], valueColumn: "_value") |> drop(columns: ["k"])
"""
    paneles.append(m.stat("Contenedores", 0, y, 24, 4, q, mappings=m.mapeo(ESTADO), texto="value_and_name",
                          descripcion="Sano: en marcha y su healthcheck pasa. En marcha: sin healthcheck. "
                                      "Arrancando: healthcheck aún sin resultado. Con fallos: healthcheck falla."))
    y += 4

    q = ULTIMO_ESTADO + f"""cpu = from(bucket: "planta") |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "docker_container_cpu" and r._field == "usage_percent" and r.cpu == "cpu-total")
  |> last() |> map(fn: (r) => ({{srv: {SRV}, cpu: r._value}})) |> group()
mem = from(bucket: "planta") |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "docker_container_mem" and r._field == "usage")
  |> last() |> map(fn: (r) => ({{srv: {SRV}, mem: float(v: r._value) / 1048576.0}})) |> group()
rei = from(bucket: "planta") |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "docker_container_status" and r._field == "restart_count")
  |> last() |> map(fn: (r) => ({{srv: {SRV}, reinicios: r._value}})) |> group()
a = join.left(left: estado, right: cpu, on: (l, r) => l.srv == r.srv, as: (l, r) => ({{l with cpu: r.cpu}}))
b = join.left(left: a, right: mem, on: (l, r) => l.srv == r.srv, as: (l, r) => ({{l with mem: r.mem}}))
join.left(left: b, right: rei, on: (l, r) => l.srv == r.srv, as: (l, r) => ({{l with reinicios: r.reinicios}}))
  |> map(fn: (r) => ({{"Servicio": r.srv, "Estado": codigo(r: r),
                      "En marcha": if r.corriendo then float(v: r.uptime) / 1000000000.0 else 0.0,
                      "Reinicios": r.reinicios, "CPU": r.cpu, "Memoria": r.mem, "Imagen": r.imagen}}))
  |> sort(columns: ["Servicio"])
"""
    p = m.panel("table", "Detalle por contenedor", 0, y, 24, 8, q)
    p["fieldConfig"]["defaults"] = {"custom": {"align": "center", "cellOptions": {"type": "auto"}}}
    p["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byName", "options": "Servicio"}, "properties": [{"id": "custom.align", "value": "left"}]},
        {"matcher": {"id": "byName", "options": "Estado"},
         "properties": [{"id": "mappings", "value": m.mapeo(ESTADO)},
                        {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}]},
        {"matcher": {"id": "byName", "options": "En marcha"}, "properties": [{"id": "unit", "value": "s"},
                                                                             {"id": "decimals", "value": 0}]},
        {"matcher": {"id": "byName", "options": "Reinicios"},
         "properties": [{"id": "thresholds", "value": {"mode": "absolute", "steps": [
             {"color": m.GOOD, "value": None}, {"color": m.WARN, "value": 1}, {"color": m.CRIT, "value": 5}]}},
                        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
        {"matcher": {"id": "byName", "options": "CPU"},
         "properties": [{"id": "unit", "value": "percent"}, {"id": "decimals", "value": 1}, {"id": "max", "value": 100},
                        {"id": "color", "value": {"mode": "fixed", "fixedColor": m.AZUL}},
                        {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}}]},
        {"matcher": {"id": "byName", "options": "Memoria"},
         "properties": [{"id": "unit", "value": "decmbytes"}, {"id": "decimals", "value": 0},
                        {"id": "color", "value": {"mode": "fixed", "fixedColor": "#00a888"}},
                        {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}}]}]
    p["options"] = {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}
    p["transformations"] = [{"id": "organize", "options": {"indexByName": {
        "Servicio": 0, "Estado": 1, "En marcha": 2, "Reinicios": 3, "CPU": 4, "Memoria": 5, "Imagen": 6}}}]
    paneles.append(p)
    y += 8

    paneles.append(m.fila("Historial", y)); y += 1
    q = f"""from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "docker_container_status" and r._field == "uptime_ns")
  |> map(fn: (r) => ({{_time: r._time, _value: if r.container_status == "running" then 1 else 0, _field: {SRV}}}))
  |> group(columns: ["_field"])
  |> aggregateWindow(every: if int(v: v.windowPeriod) < 10000000000 then 10s else v.windowPeriod, fn: min, createEmpty: true)
  |> fill(value: -1)
"""
    mp = m.mapeo({1: ("En marcha", m.GOOD), 0: ("Parado", m.CRIT), -1: ("Sin datos", "#2c3036")})
    paneles.append(m.timeline("Contenedor en marcha", 0, y, 12, 9, q, mappings=mp, valores="never", fila_alto=0.8,
                              descripcion="Rojo: el contenedor estaba parado. Gris: Telegraf no lo veía (borrado o "
                                          "Telegraf apagado)."))
    q = f"""from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "docker_container_health" and r._field == "health_status")
  |> map(fn: (r) => ({{_time: r._time, _value: if r._value == "healthy" then 1 else if r._value == "starting" then 0 else -1, _field: {SRV}}}))
  |> group(columns: ["_field"])
  |> aggregateWindow(every: if int(v: v.windowPeriod) < 10000000000 then 10s else v.windowPeriod, fn: min, createEmpty: true)
  |> fill(value: -2)
"""
    mp = m.mapeo({1: ("Sano", m.GOOD), 0: ("Arrancando", m.WARN), -1: ("Con fallos", m.CRIT),
                  -2: ("Sin datos", "#2c3036")})
    paneles.append(m.timeline("Healthcheck", 12, y, 12, 9, q, mappings=mp, valores="never", fila_alto=0.8,
                              descripcion="Solo los servicios con healthcheck: pasarela, mosquitto, influxdb y grafana."))
    y += 9

    paneles.append(m.fila("Consumo", y)); y += 1
    paneles.append(serie("CPU por contenedor", 0, y, 12, 8,
                         por_servicio("docker_container_cpu", "usage_percent", ' and r.cpu == "cpu-total"'),
                         "percent", "% de un núcleo (100 % = un núcleo entero)."))
    paneles.append(serie("Memoria por contenedor", 12, y, 12, 8,
                         por_servicio("docker_container_mem", "usage", conversion="r._value") +
                         "  |> map(fn: (r) => ({r with _value: r._value / 1048576.0}))\n", "decmbytes"))
    y += 8
    red = """from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "docker_container_net" and r.network =~ /^eth/ and r._field == "{campo}")
  |> map(fn: (r) => ({_time: r._time, _value: float(v: r._value), srv: r["com.docker.compose.service"], network: r.network}))
  |> group(columns: ["srv", "network"])
  |> derivative(unit: 1s, nonNegative: true)
  |> aggregateWindow(every: v.windowPeriod, fn: mean, createEmpty: false)
  |> group(columns: ["srv", "_time"]) |> sum()
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: r.srv}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    paneles.append(serie("Red: recibido", 0, y, 12, 8, red.replace("{campo}", "rx_bytes"), "Bps"))
    paneles.append(serie("Red: enviado", 12, y, 12, 8, red.replace("{campo}", "tx_bytes"), "Bps"))
    y += 8

    return {
        "uid": "pbl2-contenedores", "title": "CP Lab · Contenedores", "tags": ["pbl2", "sistema"],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"}, "schemaVersion": 39, "version": 1,
        "description": "Estado, salud y consumo de los contenedores del despliegue (Telegraf, entrada docker). "
                       "Generado por despliegue/grafana/generar_contenedores.py.",
        "links": [{"title": "Maqueta en vivo", "type": "link", "url": "/d/pbl2-maqueta", "icon": "dashboard",
                   "keepTime": True},
                  {"title": "Seguimiento de la pieza", "type": "link", "url": "/d/pbl2-seguimiento",
                   "icon": "dashboard", "keepTime": True}],
        "panels": paneles,
    }


if __name__ == "__main__":
    tablero = construir()
    salida = m.AQUI / "contenedores.json"
    salida.write_text(json.dumps(tablero, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{salida}: {len(tablero['panels'])} paneles")
