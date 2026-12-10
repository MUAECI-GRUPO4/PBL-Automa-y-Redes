"""Genera planta.json y estacion.json (Grafana 12, fuente InfluxDB uid 'influxdb', Flux).
Uso (desde esta carpeta): python generar_paneles.py .   Se importan desde la web (Dashboards > New > Import) o con POST /api/dashboards/db."""
import json
import os
import sys

DS = {"type": "influxdb", "uid": "influxdb"}
ESTACIONES = [("camara", "1 · Cámara"), ("backcover", "2 · BackCover"), ("prensa", "3 · Prensa"), ("out", "4 · Out")]
NOMBRES = "nombres = [" + ", ".join(f'"{e}": "{n}"' for e, n in ESTACIONES) + "]"
TIEMPO_MAX_MS = 1000
UID_PLANTA, UID_ESTACION = "pbl2-planta", "pbl2-estacion"
_id = [0]


def pid():
    _id[0] += 1
    return _id[0]


def panel(tipo, titulo, pos, consultas, descripcion="", defaults=None, overrides=None, opciones=None,
          transformaciones=None):
    x, y, w, h = pos
    return {"id": pid(), "type": tipo, "title": titulo, "description": descripcion, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [{"refId": chr(65 + i), "datasource": DS, "query": q.strip()} for i, q in enumerate(consultas)],
            "fieldConfig": {"defaults": defaults or {}, "overrides": overrides or []},
            "options": opciones or {}, "transformations": transformaciones or []}


def fila(titulo, y):
    return {"id": pid(), "type": "row", "title": titulo, "collapsed": False, "panels": [],
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}}


def con_previo(filtro, columnas='["_time", "_value", "senal"]', grupo='["senal"]', extra="", cabecera=""):
    """Valores en el rango + el último anterior al rango (solo hay puntos cuando cambian)."""
    return f"""{cabecera}
f = (r) => {filtro}
antes = from(bucket: "planta")
  |> range(start: -30d, stop: v.timeRangeStart)
  |> filter(fn: f)
  |> last()
  |> map(fn: (r) => ({{r with _time: v.timeRangeStart}}))
dentro = from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: f)
union(tables: [antes, dentro])
  |> keep(columns: {columnas})
  |> group(columns: {grupo})
  |> sort(columns: ["_time"]){extra}
"""


def col(campo, nombre, unit=None, align=None, rojo_desde=None, decimales=None, barra=False):
    """Override de una COLUMNA de tabla (byName funciona con columnas, no con series con etiquetas)."""
    props = [{"id": "displayName", "value": nombre}]
    if unit:
        props.append({"id": "unit", "value": unit})
    if align:
        props.append({"id": "custom.align", "value": align})
    if decimales is not None:
        props.append({"id": "decimals", "value": decimales})
    if rojo_desde is not None:
        props.append({"id": "thresholds", "value": {"mode": "absolute", "steps": [
            {"color": "green", "value": None}, {"color": "red", "value": rojo_desde}]}})
        props.append({"id": "custom.cellOptions",
                      "value": {"type": "gauge", "mode": "basic"} if barra else {"type": "color-text"}})
    return {"matcher": {"id": "byName", "options": campo}, "properties": props}


def por_ref(ref, props):
    return {"matcher": {"id": "byFrameRefID", "options": ref}, "properties": props}


STAT_SIMPLE = {"reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": ""},
               "colorMode": "value", "graphMode": "none", "textMode": "value"}

# ----------------------------------------------------------------------------- consultas comunes
Q_ESTADO = """
import "array"
import "dict"
""" + NOMBRES + """
hace = (t) => {
  s = (int(v: now()) - t) / 1000000000
  return if s < 60 then string(v: s) + " s" else if s < 3600 then string(v: s / 60) + " min" else string(v: s / 3600) + " h"
}
base = array.from(rows: [""" + ", ".join(f'{{estacion: "{e}", k: "base", t: 0}}' for e, _ in ESTACIONES) + """])
on = from(bucket: "planta")
  |> range(start: -15s)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea")
  |> last()
  |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({estacion: r.estacion, k: "on", t: 0}))
al = from(bucket: "planta")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_b" and (r.senal == "estado/app_alarma" or r.senal == "estado/emergencia" or r.senal == "estado/hay_alarma"))
  |> last()
  |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({estacion: r.estacion, k: "alarma", t: 0}))
ult = from(bucket: "planta")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea" and r._value == true)
  |> last()
  |> map(fn: (r) => ({estacion: r.estacion, k: "ultimo", t: int(v: r._time)}))
union(tables: [base, on, al, ult])
  |> group(columns: ["estacion"])
  |> reduce(identity: {on: false, al: false, t: 0}, fn: (r, accumulator) => ({on: accumulator.on or r.k == "on", al: accumulator.al or r.k == "alarma", t: if r.k == "ultimo" then r.t else accumulator.t}))
  |> map(fn: (r) => ({estacion: r.estacion, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion), _value: if not r.on then (if r.t > 0 then "sin datos hace " + hace(t: r.t) else "sin datos") else if r.al then "alarma de proceso" else "llegan datos"}))
  |> group(columns: ["nombre", "estacion"])
"""

MAPEO_ESTADO = [{"type": "regex", "options": {"pattern": "^llegan datos", "result": {"color": "green", "index": 0}}},
                {"type": "regex", "options": {"pattern": "^alarma", "result": {"color": "orange", "index": 1}}},
                {"type": "regex", "options": {"pattern": "^sin datos", "result": {"color": "red", "index": 2}}}]
MAPEO_ONOFF = [{"type": "value", "options": {"1": {"text": "llegan datos", "color": "green", "index": 0},
                                             "0": {"text": "no llegan datos", "color": "red", "index": 1}}},
               {"type": "special", "options": {"match": "null", "result": {"text": "pasarela parada", "color": "#80808033", "index": 2}}}]
# Igual, con la fila base de cada estación (-1): la estación sale aunque su pasarela no haya enviado nada.
MAPEO_ONOFF_4 = [{"type": "value", "options": {"1": {"text": "llegan datos", "color": "green", "index": 0},
                                               "0": {"text": "no llegan datos", "color": "red", "index": 1},
                                               "-1": {"text": "sin datos", "color": "#80808033", "index": 2}}},
                 {"type": "special", "options": {"match": "null", "result": {"text": "sin datos", "color": "#80808033", "index": 3}}}]
MAPEO_SINO = [{"type": "value", "options": {"1": {"text": "sí", "color": "green", "index": 0},
                                            "0": {"text": "no", "color": "#8080801A", "index": 1}}}]
MAPEO_ALARMA = [{"type": "value", "options": {"1": {"text": "ALARMA", "color": "red", "index": 0},
                                              "0": {"text": "no", "color": "#8080801A", "index": 1}}}]
ES_ALARMA = '(r.senal =~ /^alarmas\\// or r.senal == "estado/app_alarma" or r.senal == "estado/emergencia" or r.senal == "estado/app_rearme_requerido")'


def q_alarmas(estacion=None):
    f_est = f' and r.estacion == "{estacion}"' if estacion else ""
    return f"""
proc = from(bucket: "planta")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_b"{f_est} and (r.senal =~ /^alarmas\\// or r.senal == "estado/app_alarma" or r.senal == "estado/emergencia"))
  |> last()
  |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({{_time: r._time, origen: "Proceso", estacion: r.estacion, alarma: r.senal}}))
com = from(bucket: "planta")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "alarma" and r._field == "activa"{f_est})
  |> last()
  |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({{_time: r._time, origen: "Comunicación", estacion: r.estacion, alarma: r.tipo + " · " + r.senal}}))
union(tables: [proc, com])
  |> group()
  |> sort(columns: ["_time"], desc: true)
"""


def panel_alarmas(titulo, pos, estacion=None, desc=""):
    return panel("table", titulo, pos, [q_alarmas(estacion)], desc,
                 defaults={"custom": {"align": "left", "cellOptions": {"type": "auto"}}, "noValue": "Sin alarmas activas"},
                 overrides=[
                     {"matcher": {"id": "byName", "options": "origen"}, "properties": [
                         {"id": "displayName", "value": "Origen"},
                         {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
                         {"id": "mappings", "value": [{"type": "value", "options": {
                             "Proceso": {"color": "orange", "index": 0},
                             "Comunicación": {"color": "red", "index": 1}}}]},
                         {"id": "custom.width", "value": 140}]},
                     {"matcher": {"id": "byName", "options": "_time"}, "properties": [
                         {"id": "displayName", "value": "Desde"}, {"id": "custom.width", "value": 190}]},
                     {"matcher": {"id": "byName", "options": "estacion"}, "properties": [
                         {"id": "displayName", "value": "Estación"}, {"id": "custom.width", "value": 140}]},
                     {"matcher": {"id": "byName", "options": "alarma"}, "properties": [
                         {"id": "displayName", "value": "Alarma"}]}],
                 opciones={"showHeader": True, "cellHeight": "sm"})


def timeline(titulo, pos, consultas, desc, alarma_ref=None, fila_alto=0.8):
    return panel("state-timeline", titulo, pos, consultas, desc,
                 defaults={"mappings": MAPEO_SINO, "displayName": "${__field.labels.senal}",
                           "custom": {"fillOpacity": 80, "lineWidth": 0},
                           "color": {"mode": "fixed", "fixedColor": "green"}},
                 overrides=[por_ref(alarma_ref, [{"id": "mappings", "value": MAPEO_ALARMA}])] if alarma_ref else [],
                 opciones={"mergeValues": True, "showValue": "never", "rowHeight": fila_alto,
                           "legend": {"showLegend": False}})


NOMBRES_SENAL = {
    "es/cilindro_arriba": "I0.0 · Cilindro arriba", "es/cilindro_abajo": "I0.1 · Cilindro abajo",
    "es/separador_cerrado": "I0.2 · Separador cerrado", "es/separador_abierto": "I0.3 · Separador abierto",
    "es/hay_tapas": "I0.4 · Almacén con tapas", "es/hay_cubierta_front": "I0.6 · Hay cubierta front",
    "es/hay_cubierta_back": "I0.7 · Hay cubierta back",
    "es/subir_cilindro": "Q0.0 · Subir cilindro", "es/bajar_cilindro": "Q0.1 · Bajar cilindro",
    "es/cerrar_separador": "Q0.2 · Cerrar separador", "es/abrir_separador": "Q0.3 · Abrir separador",
    "es/freno_abierto": "Q0.4 · Abrir freno",
    "alarmas/atasco": "Atasco", "alarmas/almacen_vacio": "Almacén de tapas vacío",
    "alarmas/tapa_no_cayo": "La tapa no cayó", "estado/app_alarma": "Alarma de la aplicación",
    "estado/emergencia": "Emergencia", "estado/app_rearme_requerido": "Rearme requerido",
}

# DB8 «DB_no_optimizado» de PLC_BackCover: el puente pide los bytes enteros (DB8.DBB0 y DB8.DBB2, valor_i) y
# aquí se separan los bits. Offsets de TIA: Entradas_BACKCOVER en el byte 0, Salidas_BACKCOVER en el byte 2.
DB8_BITS = [
    ("db8/dbb0", 0, "I0.0 · Cilindro arriba"), ("db8/dbb0", 1, "I0.1 · Cilindro abajo"),
    ("db8/dbb0", 2, "I0.2 · Separador cerrado"), ("db8/dbb0", 3, "I0.3 · Separador abierto"),
    ("db8/dbb0", 4, "I0.4 · Almacén con tapas"),   # iAlmacen_vacio en el UDT, pero 1 = hay tapas
("db8/dbb0", 6, "I0.6 · Hay cubierta front"),
    ("db8/dbb0", 7, "I0.7 · Hay cubierta back"),
    ("db8/dbb2", 0, "Q0.0 · Subir cilindro"), ("db8/dbb2", 1, "Q0.1 · Bajar cilindro"),
    ("db8/dbb2", 2, "Q0.2 · Cerrar separador"), ("db8/dbb2", 3, "Q0.3 · Abrir separador"),
    ("db8/dbb2", 4, "Q0.4 · Abrir freno cilindro"),
]
DB8_ARRASTRE = "10m"   # el último valor anterior al rango solo se arrastra si es de los 10 min previos


def q_db8(estacion='"backcover"'):
    """Bits del DB8 a partir de los bytes. Solo hay puntos cuando el byte cambia: se añade el último valor de
    los DB8_ARRASTRE anteriores al rango (no 30 días, para no pintar datos viejos como si fueran de ahora)."""
    bits = ",\n    ".join(f'bit(s: "{s}", m: {1 << b}, n: "{n}")' for s, b, n in DB8_BITS)
    return f"""
import "date"
f = (r) => r._measurement == "senal" and r._field == "valor_i" and r.estacion == {estacion} and (r.senal == "db8/dbb0" or r.senal == "db8/dbb2")
antes = from(bucket: "planta")
  |> range(start: date.sub(d: {DB8_ARRASTRE}, from: v.timeRangeStart), stop: v.timeRangeStart)
  |> filter(fn: f)
  |> last()
  |> map(fn: (r) => ({{r with _time: v.timeRangeStart}}))
dentro = from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: f)
bytes = union(tables: [antes, dentro])
  |> keep(columns: ["_time", "_value", "senal"])
bit = (s, m, n) => bytes
  |> filter(fn: (r) => r.senal == s)
  |> map(fn: (r) => ({{_time: r._time, senal: n, _value: r._value / m % 2}}))
union(tables: [
    {bits}])
  |> group(columns: ["senal"])
  |> sort(columns: ["_time"])
"""


def panel_db8(titulo, pos, estacion='"backcover"', desc=""):
    return timeline(titulo, pos, [q_db8(estacion)], desc or
                    "Entradas (I) y salidas (Q) de BackCover leídas del DB8 no optimizado (bytes DB8.DBB0 y "
                    "DB8.DBB2, separados en bits). Verde = 1; el color se mantiene hasta el siguiente cambio. "
                    "Sin datos: el puente no está pidiendo DB8.DBB0/DBB2 (variables_backcover_db8.txt).",
                    fila_alto=0.85)


ESTADOS = {"0": ("Seta pulsada", "red"), "1": ("Emergencia / rearme", "red"), "2": ("Fallo RFID", "red"),
           "3": ("Manual", "blue"), "4": ("Parada", "text"), "5": ("Lista", "text"),
           "6": ("Ciclo en marcha", "green"), "7": ("Palet en estación", "green"), "8": ("Aplicando", "green")}


# ============================================================================= PANEL PLANTA
def planta():
    p, y = [], 0
    p.append(fila("Vista general de planta", y)); y += 1
    p.append(panel("stat", "Estado de cada estación", (0, y, 24, 4), [Q_ESTADO],
                   "Verde: llegan datos y no hay alarma. Naranja: alarma de proceso (app_alarma, emergencia). "
                   "Rojo: no llegan datos del PLC (comunicaciones; el PLC puede estar encendido). Pulsa una estación para ver su detalle.",
                   defaults={"displayName": "${__field.labels.nombre}", "mappings": MAPEO_ESTADO,
                             "color": {"mode": "fixed", "fixedColor": "text"},
                             "links": [{"title": "Ver la estación",
                                        "url": f"/d/{UID_ESTACION}/estacion?var-estacion=${{__field.labels.estacion}}&${{__url_time_range}}"}]},
                   opciones={"reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": "/.*/"},
                             "colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                             "justifyMode": "center", "orientation": "vertical", "wideLayout": True,
                             "showPercentChange": False, "text": {"titleSize": 16, "valueSize": 18}}))
    y += 4
    p.append(panel_alarmas("Alarmas activas", (0, y, 24, 5), desc=
                           "Proceso: alarmas que da el PLC (atasco, almacén vacío, emergencia). Comunicación: la "
                           "pasarela no recibe una señal a tiempo o ha perdido el PLC."))
    y += 5

    p.append(fila("Comunicación con los 4 PLC", y)); y += 1
    p.append(panel("bargauge", "Comunicación con cada PLC: % del tiempo recibiendo datos", (0, y, 8, 7), [f"""
import "array"
import "dict"
{NOMBRES}
base = array.from(rows: [{", ".join(f'{{estacion: "{e}", _value: 0.0}}' for e, _ in ESTACIONES)}])
datos = from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea")
  |> toInt()
  |> group(columns: ["estacion"])
  |> mean()
  |> map(fn: (r) => ({{estacion: r.estacion, _value: r._value * 100.0}}))
union(tables: [base, datos])
  |> group(columns: ["estacion"])
  |> sum()
  |> map(fn: (r) => ({{nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion), _value: r._value}}))
  |> group(columns: ["nombre"])
"""], "No mide si el PLC está encendido, sino si a la pasarela le llegan sus datos. La pasarela lo comprueba cada 5 s: es el % de esas comprobaciones, en el rango de tiempo elegido arriba, en las que llegaban datos. 100 % = ningún corte en ese rango; si un PLC deja de enviar 3 min en una hora, baja al 95 %. Las 4 estaciones salen siempre: 0 % = no ha llegado nada suyo en el rango.",
        defaults={"unit": "percent", "min": 0, "max": 100, "decimals": 1, "displayName": "${__field.labels.nombre}",
                  "color": {"mode": "thresholds"},
                  "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                               {"color": "orange", "value": 95},
                                                               {"color": "green", "value": 99.9}]}},
        opciones={"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True, "valueMode": "color",
                  "reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": ""},
                  "namePlacement": "left", "sizing": "auto"}))
    p.append(panel("state-timeline", "Comunicación con cada PLC en el tiempo", (8, y, 16, 7), [f"""
import "array"
import "dict"
{NOMBRES}
base = array.from(rows: [{", ".join(f'{{estacion: "{e}"}}' for e, _ in ESTACIONES)}])
  |> map(fn: (r) => ({{_time: v.timeRangeStart, _value: -1, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}}))
datos = from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea")
  |> toInt()
  |> map(fn: (r) => ({{_time: r._time, _value: r._value, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}}))
union(tables: [base, datos])
  |> group(columns: ["nombre"])
  |> aggregateWindow(every: if int(v: v.windowPeriod) < 15000000000 then 15s else v.windowPeriod, fn: max, createEmpty: true, timeSrc: "_start")
"""], "Una fila fija por estación. Verde: llegan datos del PLC. Rojo: la pasarela está en marcha pero el PLC no "
        "envía (cable, STOP, red). Gris: la pasarela de ese PLC no estaba en marcha, así que no se sabe. El PLC "
        "puede estar encendido y salir en rojo: lo que se mide es la comunicación.",
        defaults={"displayName": "${__field.labels.nombre}", "mappings": MAPEO_ONOFF_4,
                  "color": {"mode": "thresholds"},
                  "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                               {"color": "green", "value": 1}]},
                  "custom": {"fillOpacity": 80, "lineWidth": 0}},
        opciones={"mergeValues": True, "showValue": "never", "alignValue": "left", "rowHeight": 0.8,
                  "legend": {"showLegend": False}}))
    y += 7

    p.append(fila("BackCover · entradas y salidas (DB8)", y)); y += 1
    p.append(panel_db8("BackCover: entradas (I) y salidas (Q) del DB8", (0, y, 24, 10)))
    y += 10

    p.append(fila("Proceso discreto", y)); y += 1
    p.append(panel("table", "Estado del proceso por estación", (0, y, 12, 7), [f"""
import "dict"
{NOMBRES}
estados = ["0": "Alarma", "1": "Alarma", "2": "Alarma", "3": "Manual", "4": "Reposo", "5": "Reposo", "6": "Reposo", "7": "Ciclo en marcha", "8": "Ciclo en marcha"]
vals = from(bucket: "planta")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and (r.senal == "proceso/t_ciclo_ms" or r.senal == "proceso/cnt_total" or r.senal == "estado/estado_general"))
  |> last()
  |> map(fn: (r) => ({{estacion: r.estacion, k: r.senal, _value: r._value}}))
al = from(bucket: "planta")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_b" and (r.senal == "estado/app_alarma" or r.senal == "estado/hay_alarma" or r.senal == "estado/emergencia"))
  |> last()
  |> group(columns: ["estacion"])
  |> reduce(identity: {{_value: 0}}, fn: (r, accumulator) => ({{_value: if r._value then 1 else accumulator._value}}))
  |> map(fn: (r) => ({{estacion: r.estacion, k: "alarma", _value: r._value}}))
com = from(bucket: "planta")
  |> range(start: -15s)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea")
  |> last()
  |> map(fn: (r) => ({{estacion: r.estacion, k: "en_linea", _value: if r._value then 1 else 0}}))
union(tables: [vals, al, com])
  |> group()
  |> pivot(rowKey: ["estacion"], columnKey: ["k"], valueColumn: "_value")
  |> map(fn: (r) => ({{
      estacion: dict.get(dict: nombres, key: r.estacion, default: r.estacion),
      ciclo_ms: r["proceso/t_ciclo_ms"],
      piezas: r["proceso/cnt_total"],
      estado: if not exists r.en_linea or r.en_linea == 0 then "Sin comunicación"
              else if exists r.alarma and r.alarma == 1 then "Alarma"
              else if not exists r["estado/estado_general"] then "Reposo"
              else dict.get(dict: estados, key: string(v: r["estado/estado_general"]), default: "Reposo")}}))
  |> sort(columns: ["estacion"])
"""], "Último tiempo de ciclo (de la etapa 5 a la 20 de la aplicación), piezas que han pasado por la estación "
        "desde la última puesta a cero, y estado del PLC en 4 estados (a partir de Estado_general de la HMI): "
        "Ciclo en marcha (verde: hay un palet y la estación trabaja), Reposo (gris: esperando palet o parada), Alarma (rojo: alarma activa, emergencia o fallo RFID) y Manual "
        "(azul). «Sin comunicación»: no llegan datos del PLC, así que su estado no se conoce.",
        defaults={"custom": {"align": "center"}},
        overrides=[col("estacion", "Estación", align="left"), col("ciclo_ms", "Último ciclo", unit="ms"),
                   col("piezas", "Piezas totales"),
                   {"matcher": {"id": "byName", "options": "estado"}, "properties": [
                       {"id": "displayName", "value": "Estado del PLC"},
                       {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
                       {"id": "mappings", "value": [{"type": "value", "options": {
                           "Ciclo en marcha": {"color": "green", "index": 0},
                           "Reposo": {"color": "#808080", "index": 1},
                           "Alarma": {"color": "red", "index": 2},
                           "Manual": {"color": "blue", "index": 3},
                           "Sin comunicación": {"color": "#3a3a3a", "index": 4}}}]}]}],
        transformaciones=[{"id": "organize", "options": {"indexByName": {
            "estacion": 0, "ciclo_ms": 1, "piezas": 2, "estado": 3}}}],
        opciones={"showHeader": True, "cellHeight": "md"}))
    p.append(panel("timeseries", "Piezas por minuto", (12, y, 12, 7), [f"""
import "dict"
{NOMBRES}
from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and r.senal == "proceso/cnt_total")
  |> map(fn: (r) => ({{_time: r._time, _value: r._value, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}}))
  |> group(columns: ["nombre"])
  |> aggregateWindow(every: 1m, fn: count, createEmpty: true)
"""], "Piezas terminadas en cada minuto (cada cambio del contador es una pieza). Si una estación cae a 0, está parada.",
        defaults={"displayName": "${__field.labels.nombre}", "unit": "none", "decimals": 0, "min": 0,
                  "custom": {"drawStyle": "bars", "fillOpacity": 70, "lineWidth": 1, "barAlignment": -1}},
        opciones={"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                  "tooltip": {"mode": "multi"}}))
    y += 7

    p.append(fila("Tendencias de proceso: recorrido del palet y tiempos de ciclo", y)); y += 1
    p.append(dict(panel("timeseries", "Actividad de cada estación (palet dentro = 1)", (0, y, 24, 7), [con_previo(
        'r._measurement == "senal" and r._field == "valor_i" and r.senal == "palet/id"',
        columnas='["_time", "_value", "estacion"]', grupo='["estacion"]',
        cabecera=f'import "dict"\n{NOMBRES}',
        extra="""
  |> map(fn: (r) => ({_time: r._time, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion), _value: if r._value > 0 then 1 else 0}))
  |> group(columns: ["nombre"])""")],
        "Una línea por estación: sube a 1 cuando entra un palet en la estación y baja a 0 cuando sale. El palet "
        "pasa de una estación a la siguiente, así que cuando baja la cámara sube después BackCover, luego Prensa y "
        "luego Out. Un 1 que dura mucho más que en las otras estaciones es una estación lenta o parada.",
        defaults={"displayName": "${__field.labels.nombre}", "min": 0, "max": 1.1, "decimals": 0,
                  "color": {"mode": "palette-classic"},
                  "mappings": [{"type": "value", "options": {"0": {"text": "libre", "index": 0},
                                                             "1": {"text": "palet dentro", "index": 1}}}],
                  "custom": {"drawStyle": "line", "lineInterpolation": "stepAfter", "lineWidth": 2,
                             "fillOpacity": 10, "showPoints": "never", "spanNulls": True,
                             "axisSoftMax": 1.1, "axisLabel": "palet dentro"}},
        opciones={"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                  "tooltip": {"mode": "multi", "sort": "none"}}), timeFrom="1m", hideTimeOverride=False))
    y += 7
    p.append(panel("timeseries", "Ciclo global de la línea (suma de las 4 estaciones)", (0, y, 24, 8), [f"""
import "dict"
{NOMBRES}
from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and r.senal == "proceso/t_ciclo_ms" and r._value > 0)
  |> map(fn: (r) => ({{_time: r._time, _value: r._value, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}}))
  |> group(columns: ["nombre"])
  |> aggregateWindow(every: 1m, fn: mean, createEmpty: false)
"""], "Media por minuto del tiempo de ciclo de cada estación, apiladas: la altura total es el tiempo de trabajo "
        "que necesita una pieza en toda la línea (sin contar la cinta). El tramo más alto es el cuello de botella.",
        defaults={"displayName": "${__field.labels.nombre}", "unit": "ms", "min": 0,
                  "custom": {"drawStyle": "bars", "fillOpacity": 80, "lineWidth": 1,
                             "stacking": {"mode": "normal", "group": "A"}, "barAlignment": 0}},
        opciones={"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                  "tooltip": {"mode": "multi"}}))
    y += 8
    q_ultimos = """
from(bucket: "planta")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and r.senal == "proceso/t_ciclo_ms" and r._value > 0)
  |> last()
  |> group()
"""
    p.append(panel("stat", "Ciclo global (suma de los últimos ciclos)", (0, y, 8, 4), [q_ultimos + "  |> sum()\n"],
                   "Suma del último tiempo de ciclo de cada estación.",
                   defaults={"unit": "ms", "decimals": 0, "color": {"mode": "fixed", "fixedColor": "blue"}},
                   opciones=STAT_SIMPLE))
    p.append(panel("stat", "Cuello de botella (estación más lenta)", (8, y, 8, 4), [f"""
import "dict"
{NOMBRES}""" + q_ultimos + """  |> sort(columns: ["_value"], desc: true)
  |> limit(n: 1)
  |> map(fn: (r) => ({_value: r._value, nombre: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["nombre"])
"""], "La estación con el último tiempo de ciclo más alto marca el ritmo máximo de la línea.",
        defaults={"unit": "ms", "decimals": 0, "displayName": "${__field.labels.nombre}",
                  "color": {"mode": "fixed", "fixedColor": "orange"}},
        opciones=dict(STAT_SIMPLE, textMode="value_and_name")))
    p.append(panel("stat", "Ritmo máximo de la línea", (16, y, 8, 4), [q_ultimos + """  |> max()
  |> map(fn: (r) => ({_value: 60000.0 / float(v: r._value)}))
"""], "Piezas por minuto que puede sacar la línea con su estación más lenta (60 s / ciclo más largo).",
        defaults={"unit": "none", "decimals": 1, "displayName": "piezas/min",
                  "color": {"mode": "fixed", "fixedColor": "green"}},
        opciones=dict(STAT_SIMPLE, textMode="value_and_name")))
    y += 4

    p.append(fila("Salud de las comunicaciones", y)); y += 1
    p.append(panel("table", "Por PLC: datagramas y latencia", (0, y, 10, 7), ["""
from(bucket: "planta")
  |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "plc" and (r._field == "recibidos" or r._field == "perdidos" or r._field == "duplicados" or r._field == "desordenados"))
  |> last()
  |> group(columns: ["estacion"])
  |> pivot(rowKey: ["estacion"], columnKey: ["_field"], valueColumn: "_value")
  |> group()
  |> sort(columns: ["estacion"])
""", """
from(bucket: "planta")
  |> range(start: -5m)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "ts_rx")
  |> map(fn: (r) => ({estacion: r.estacion, _value: float(v: r._value - int(v: r._time) / 1000000)}))
  |> group(columns: ["estacion"])
  |> mean()
  |> group()
  |> map(fn: (r) => ({estacion: r.estacion, latencia_ms: r._value}))
"""], "Contadores del conector UDP por número de secuencia (D2). Latencia: de la marca de tiempo del PLC a la "
        "llegada a la pasarela, media de 5 min.",
        defaults={"custom": {"align": "center"}},
        overrides=[col("estacion", "Estación", align="left"), col("recibidos", "Recibidos"),
                   col("perdidos", "Perdidos", rojo_desde=1), col("duplicados", "Duplicados"),
                   col("desordenados", "Desordenados"),
                   col("latencia_ms", "Latencia PLC→pasarela", unit="ms", decimales=1)],
        transformaciones=[{"id": "joinByField", "options": {"byField": "estacion", "mode": "outer"}}],
        opciones={"showHeader": True, "cellHeight": "sm"}))
    p.append(panel("stat", "Latencia PLC → InfluxDB", (10, y, 4, 7), ["""
from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "alimentador" and r._field == "latencia_ms")
  |> keep(columns: ["_time", "_value"])
"""], "Medida por el alimentador: hora de escritura menos la marca de tiempo del PLC.",
        defaults={"unit": "ms", "decimals": 0, "color": {"mode": "thresholds"},
                  "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                                               {"color": "orange", "value": 500},
                                                               {"color": "red", "value": 2000}]}},
        opciones=dict(STAT_SIMPLE, graphMode="area")))
    p.append(panel("table", "Salidas: estado por protocolo", (14, y, 10, 7), ["""
from(bucket: "planta")
  |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "salida")
  |> last()
  |> map(fn: (r) => ({protocolo: r.protocolo, _field: r._field, _value: float(v: r._value)}))
  |> group(columns: ["protocolo"])
  |> pivot(rowKey: ["protocolo"], columnKey: ["_field"], valueColumn: "_value")
  |> group()
"""], "Lo que publica cada salida en pasarela/salud/salida/<protocolo>. Hoy solo MQTT; OPC UA, Modbus y TCP "
        "aparecerán aquí cuando publiquen su salud.",
        defaults={"custom": {"align": "center"}, "decimals": 0},
        overrides=[col("protocolo", "Protocolo", align="left")],
        opciones={"showHeader": True, "cellHeight": "sm"}))
    y += 7
    p.append(panel("table", f"Tiempo de recepción de cada señal (máximo permitido {TIEMPO_MAX_MS} ms)", (0, y, 24, 8),
                   [f"""
from(bucket: "planta")
  |> range(start: -1m)
  |> filter(fn: (r) => r._measurement == "recepcion")
  |> last()
  |> pivot(rowKey: ["estacion", "senal"], columnKey: ["_field"], valueColumn: "_value")
  |> group()
  |> map(fn: (r) => ({{estacion: r.estacion, senal: r.senal, intervalo_ms: r.intervalo_ms, maximo_ms: r.maximo_ms, limite_ms: {TIEMPO_MAX_MS}}}))
  |> sort(columns: ["maximo_ms"], desc: true)
"""], "Una fila por señal: tiempo desde el dato anterior y el peor de la ventana. En rojo si supera el máximo "
        "configurado (--tiempo-max): entonces la señal pasa a calidad BAD y salta la alarma de comunicación (D3).",
        defaults={"custom": {"align": "center"}},
        overrides=[col("estacion", "Estación", align="left"), col("senal", "Señal", align="left"),
                   col("intervalo_ms", "Último intervalo", unit="ms", rojo_desde=TIEMPO_MAX_MS + 1, barra=True),
                   col("maximo_ms", "Máximo en la ventana", unit="ms", rojo_desde=TIEMPO_MAX_MS + 1),
                   col("limite_ms", "Máximo permitido", unit="ms")],
        opciones={"showHeader": True, "cellHeight": "sm"}))
    y += 8
    return tablero(UID_PLANTA, "Planta · Monitorización", p, variables=[],
                   enlaces=[{"title": "Detalle de una estación", "type": "link", "icon": "dashboard",
                             "url": f"/d/{UID_ESTACION}/estacion", "keepTime": True}])


# ============================================================================= PANEL ESTACION
def estacion():
    p, y = [], 0
    est = "${estacion}"
    f_est = f'r.estacion == "{est}"'

    def stat_senal(titulo, senal, pos, unit="none", mapeo=None, color="text", desc=""):
        return panel("stat", titulo, pos, [f"""
from(bucket: "planta")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and {f_est} and r.senal == "{senal}" and r._field == "valor_i")
  |> last()
  |> keep(columns: ["_time", "_value"])
"""], desc, defaults={"unit": unit, "mappings": mapeo or [], "noValue": "—",
                      "color": {"mode": "fixed", "fixedColor": color}}, opciones=STAT_SIMPLE)

    p.append(fila("Estado actual de la estación", y)); y += 1
    p.append(panel("stat", "Comunicación con el PLC", (0, y, 4, 4), [f"""
from(bucket: "planta")
  |> range(start: -15s)
  |> filter(fn: (r) => r._measurement == "plc" and {f_est} and r._field == "en_linea")
  |> last()
  |> toInt()
  |> keep(columns: ["_time", "_value"])
"""], "Llegan datos si la pasarela ha recibido algo del PLC dentro del tiempo máximo (1 s). No dice si el PLC está encendido.",
        defaults={"mappings": MAPEO_ONOFF, "noValue": "sin datos", "color": {"mode": "thresholds"},
                  "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                               {"color": "green", "value": 1}]}},
        opciones=dict(STAT_SIMPLE, colorMode="background")))
    estados = ESTADOS
    p.append(stat_senal("Estado", "estado/estado_general", (4, y, 5, 4),
                        mapeo=[{"type": "value", "options": {k: {"text": t, "color": c, "index": i}
                                                             for i, (k, (t, c)) in enumerate(estados.items())}}],
                        desc="Códigos de FB_HMI_Back (TL_Estado)."))
    p.append(stat_senal("Palet", "palet/id", (9, y, 4, 4),
                        mapeo=[{"type": "value", "options": {"0": {"text": "ninguno", "index": 0}}}]))
    p.append(stat_senal("Piezas", "proceso/cnt_total", (13, y, 3, 4), color="blue"))
    p.append(stat_senal("Último ciclo", "proceso/t_ciclo_ms", (16, y, 4, 4), unit="ms"))
    p.append(stat_senal("Última estancia", "proceso/t_estancia_ms", (20, y, 4, 4), unit="ms"))
    y += 4

    base_b = f'r._measurement == "senal" and {f_est} and r._field == "valor_b"'
    elegidas = 'contains(value: r.senal, set: ${senal:json})'
    bonitos = "nb = [" + ", ".join(f'"{k}": "{v}"' for k, v in NOMBRES_SENAL.items()) + "]"
    a_bonito = """
  |> toInt()
  |> map(fn: (r) => ({r with senal: dict.get(dict: nb, key: r.senal, default: r.senal)}))
  |> group(columns: ["senal"])"""
    cab = 'import "dict"\n' + bonitos
    p.append(fila("Entradas y salidas de la estación", y)); y += 1
    p.append(panel_db8("Entradas (I) y salidas (Q) desde el DB8 (BackCover)", (0, y, 24, 10), estacion=f'"{est}"'))
    y += 10
    p.append(timeline("Entradas (I) y salidas (Q) desde el DB910 (cuando esté cargado)", (0, y, 24, 11), [
        con_previo(f'{base_b} and r.senal =~ /^es\// and {elegidas}', extra=a_bonito, cabecera=cab)],
        "Cada fila es una entrada o salida del UDT de la estación, con su dirección. Verde = 1; el color se "
        "mantiene hasta el siguiente cambio. Con el desplegable «Señales» de arriba se pueden quitar filas.",
        fila_alto=0.85))
    y += 11
    p.append(fila("Alarmas", y)); y += 1
    p.append(timeline("Alarmas en el tiempo", (0, y, 24, 6), [
        con_previo(f'{base_b} and {ES_ALARMA} and {elegidas}', extra=a_bonito, cabecera=cab)],
        "Rojo mientras la alarma está activa.", alarma_ref="A", fila_alto=0.85))
    y += 6

    p.append(fila("Tiempos y producción", y)); y += 1
    p.append(panel("timeseries", "Tiempo de ciclo y de estancia", (0, y, 16, 8), [con_previo(
        f'r._measurement == "senal" and {f_est} and r._field == "valor_i" and (r.senal == "proceso/t_ciclo_ms" or r.senal == "proceso/t_estancia_ms") and r._value > 0',
        extra="""
  |> map(fn: (r) => ({r with serie: if r.senal == "proceso/t_ciclo_ms" then "Tiempo de ciclo" else "Estancia del palet"}))
  |> drop(columns: ["senal"])
  |> group(columns: ["serie"])""")],
        "Un punto por palet. La diferencia entre estancia y ciclo es lo que el palet está en la estación sin que la "
        "aplicación trabaje (posicionar, leer RFID, evacuar).",
        defaults={"unit": "ms", "displayName": "${__field.labels.serie}",
                  "custom": {"drawStyle": "line", "lineInterpolation": "stepAfter", "showPoints": "always",
                             "pointSize": 5, "lineWidth": 1, "spanNulls": True}},
        opciones={"legend": {"showLegend": True, "displayMode": "table", "placement": "bottom",
                             "calcs": ["mean", "min", "max", "lastNotNull"]}, "tooltip": {"mode": "multi"}}))
    p.append(panel("piechart", "Piezas OK / NOK", (16, y, 8, 8), [f"""
from(bucket: "planta")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and {f_est} and r._field == "valor_i" and (r.senal == "proceso/cnt_ok" or r.senal == "proceso/cnt_nok"))
  |> last()
  |> map(fn: (r) => ({{fila: "x", k: if r.senal == "proceso/cnt_ok" then "OK" else "NOK", _value: r._value}}))
  |> group()
  |> pivot(rowKey: ["fila"], columnKey: ["k"], valueColumn: "_value")
  |> drop(columns: ["fila"])
"""], "Contadores de la estación desde la última puesta a cero en la HMI.",
        overrides=[{"matcher": {"id": "byName", "options": "OK"}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "green"}}]},
                   {"matcher": {"id": "byName", "options": "NOK"}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}],
        opciones={"pieType": "donut", "reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": ""},
                  "legend": {"showLegend": True, "displayMode": "table", "placement": "right",
                             "values": ["value", "percent"]}, "displayLabels": []}))
    y += 8

    p.append(fila("Comunicaciones y alarmas de esta estación", y)); y += 1
    q_cnt = lambda campo: f"""
from(bucket: "planta")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "plc" and {f_est} and r._field == "{campo}")
  |> aggregateWindow(every: 1m, fn: last, createEmpty: false)
  |> difference(nonNegative: true)
  |> keep(columns: ["_time", "_value"])
"""
    p.append(panel("timeseries", "Datagramas por minuto: recibidos (A) y perdidos (B)", (0, y, 12, 7),
                   [q_cnt("recibidos"), q_cnt("perdidos")], "Incremento por minuto de los contadores del conector UDP.",
                   defaults={"custom": {"drawStyle": "bars", "fillOpacity": 60}, "min": 0, "decimals": 0},
                   overrides=[por_ref("A", [{"id": "displayName", "value": "recibidos"},
                                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "green"}}]),
                              por_ref("B", [{"id": "displayName", "value": "perdidos"},
                                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}])],
                   opciones={"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}}))
    p.append(panel_alarmas("Alarmas activas de la estación", (12, y, 12, 7), estacion=est))

    variables = [
        {"name": "estacion", "label": "Estación", "type": "query", "datasource": DS, "refresh": 2,
         "query": {"query": 'import "influxdata/influxdb/schema"\nschema.tagValues(bucket: "planta", tag: "estacion", '
                            'predicate: (r) => r._measurement == "senal", start: -30d)'},
         "definition": "estaciones con señales en los últimos 30 días",
         "current": {"text": "backcover", "value": "backcover"}, "includeAll": False, "multi": False, "sort": 1},
        {"name": "senal", "label": "Señales", "type": "query", "datasource": DS, "refresh": 2,
         "query": {"query": 'import "influxdata/influxdb/schema"\nschema.tagValues(bucket: "planta", tag: "senal", '
                            'predicate: (r) => r._measurement == "senal" and r.estacion == "${estacion}" and r._field == "valor_b" and (r.senal =~ /^(es|alarmas)\// or r.senal == "estado/app_alarma" or r.senal == "estado/emergencia" or r.senal == "estado/app_rearme_requerido"), start: -30d)'},
         "definition": "entradas, salidas y alarmas de la estación elegida",
         "current": {"text": ["All"], "value": ["$__all"]}, "includeAll": True, "multi": True, "sort": 1},
    ]
    return tablero(UID_ESTACION, "Estación · Detalle", p, variables=variables,
                   enlaces=[{"title": "Volver a la planta", "type": "link", "icon": "dashboard",
                             "url": f"/d/{UID_PLANTA}/planta", "keepTime": True}])


def tablero(uid, titulo, paneles, variables, enlaces):
    return {"uid": uid, "title": titulo, "tags": ["pbl2", "pasarela"], "timezone": "Europe/Madrid",
            "editable": True, "graphTooltip": 1, "refresh": "5s", "schemaVersion": 41, "version": 1,
            "time": {"from": "now-30m", "to": "now"},
            "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m", "5m"]},
            "templating": {"list": variables}, "annotations": {"list": []}, "links": enlaces,
            "panels": paneles}


if __name__ == "__main__":
    destino = sys.argv[1]
    for nombre, tab in (("planta.json", planta()), ("estacion.json", estacion())):
        with open(os.path.join(destino, nombre), "w", encoding="utf-8") as f:
            json.dump(tab, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(nombre, len(tab["panels"]), "paneles")
