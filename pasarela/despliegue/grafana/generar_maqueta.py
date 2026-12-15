#!/usr/bin/env python3
"""Genera maqueta.json: panel de Grafana para ver la maqueta CP Lab en vivo (4 estaciones).

Uso: python3 generar_maqueta.py [catalogos.tsv]   -> escribe maqueta.json junto a este script.
El estado, la estancia y el tiempo entre palets se calculan en Flux a partir de las señales que ya llegan
(estado/*, es/*), con la misma regla que Estado_general de FB_HMI_Press.scl.
"""
import json
import re
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
VARIABLES = AQUI.parent / "config" / "variables"
DS = {"type": "influxdb", "uid": "influxdb"}
ESTACIONES = [("camara", "1 · Cámara"), ("backcover", "2 · BackCover"), ("prensa", "3 · Prensa"), ("out", "4 · Out")]
FICHEROS = {"camara": "variables_camara.txt", "backcover": "variables_backcover.txt",
            "prensa": "variables_prensa.txt", "out": "variables_out.txt"}
# categóricos (dark) en orden fijo: una estación = un color siempre
COLOR_EST = {"1 · Cámara": "#338ced", "2 · BackCover": "#e76624", "3 · Prensa": "#00a888", "4 · Out": "#d28e05"}
GOOD, WARN, SERIOUS, CRIT, GRIS, AZUL = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d", "#5a5f66", "#338ced"

ESTADOS = {0: ("Seta pulsada", CRIT), 1: ("Emergencia / rearme", CRIT), 2: ("Fallo RFID", SERIOUS),
           3: ("Manual", WARN), 4: ("Parada", GRIS), 5: ("Lista", AZUL), 6: ("Esperando palet", AZUL),
           7: ("Palet en proceso", GOOD), 8: ("Evacuando palet", GOOD)}
ETAPAS_GESTION = {0: ("Espera palet", GRIS), 1: ("Leer RFID", AZUL), 2: ("Aplicación", GOOD),
                  3: ("Escribir RFID", AZUL), 4: ("Evacuar", "#00a888"), 5: ("Fin palet", "#00a888"),
                  6: ("Fallo RFID", CRIT)}

NOMBRES_FLUX = "nombres = [" + ", ".join(f'"{k}": "{v}"' for k, v in ESTACIONES) + "]"


def mapeo(tabla):
    return [{"type": "value", "options": {str(k): {"text": t, "color": c, "index": i}
                                          for i, (k, (t, c)) in enumerate(tabla.items())}}]


def humano(campo):
    campo = re.sub(r"^[io](?=[A-Z])", "", campo)
    campo = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", campo).replace("_", " ")
    return campo[:1].upper() + campo[1:].lower()


def etiquetas_es(catalogo):
    """{alias es/*: 'I1.0 · Boton marcha'} a partir de los ficheros de variables y del catálogo del PLC."""
    direcciones = {}
    if catalogo and Path(catalogo).exists():
        for linea in open(catalogo, encoding="utf-8"):
            est, nombre, _tipo, dir_ = linea.rstrip("\n").split("\t")
            direcciones[(est, nombre)] = dir_.lstrip("%")
    entradas, salidas = {}, {}
    for est, fichero in FICHEROS.items():
        for linea in open(VARIABLES / fichero, encoding="utf-8"):
            m = re.match(r"^\s*(es/\S+)\s*=\s*(\S+)\s*=", linea)
            if not m:
                continue
            alias, nombre = m.groups()
            dir_ = direcciones.get((est, nombre)) or (re.search(r"#\s*%?(\S+)", linea) or [None, "?"])[1]
            texto = f"{dir_} · {humano(nombre.split('.')[-1])}"
            (salidas if dir_.startswith("Q") else entradas)[alias] = texto
    return entradas, salidas


# ------------------------------------------------------------------ Flux reutilizable
ULTIMOS = """ultimos = (est) => {
  b = from(bucket: "planta") |> range(start: -30d)
    |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_b" and est(r: r) and r.senal =~ /^estado\\//)
    |> last() |> toInt()
  i = from(bucket: "planta") |> range(start: -30d)
    |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and est(r: r) and r.senal =~ /^estado\\//)
    |> last() |> toInt()
  return union(tables: [b, i])
    |> group(columns: ["estacion"]) |> keep(columns: ["estacion", "senal", "_value"])
    |> pivot(rowKey: ["estacion"], columnKey: ["senal"], valueColumn: "_value")
}
etapa = (r) => if exists r["estado/etapa_gestion"] then r["estado/etapa_gestion"] else 0
estado = (r) =>
  if exists r["estado/seta_ok"] and r["estado/seta_ok"] == 0 then 0
  else if (exists r["estado/emergencia"] and r["estado/emergencia"] == 1) then 1
  else if etapa(r: r) == 6 then 2
  else if (exists r["estado/manual_activo"] and r["estado/manual_activo"] == 1) then 3
  else if (exists r["estado/app_rearme_requerido"] and r["estado/app_rearme_requerido"] == 1) or (exists r["estado/etapa_app"] and r["estado/etapa_app"] == 900) then 1
  else if etapa(r: r) >= 4 then 8
  else if etapa(r: r) >= 1 then 7
  else if (exists r["estado/ciclo_auto_activo"] and r["estado/ciclo_auto_activo"] == 1) then 6
  else if (exists r["estado/marcha_permitida"] and r["estado/marcha_permitida"] == 1) then 5
  else 4
"""

# flancos de "palet dentro" (etapa_gestion > 0): +1 llega, -1 sale
FLANCOS = """flancos = (est, inicio) => from(bucket: "planta")
  |> range(start: inicio, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and r.senal == "estado/etapa_gestion" and est(r: r))
  |> map(fn: (r) => ({r with _value: if r._value > 0 then 1 else 0}))
  |> difference()
  |> filter(fn: (r) => r._value != 0)
"""


def antes_y_rango(filtro, campo):
    """Valores en el rango más el último anterior al inicio (las señales solo se escriben al cambiar)."""
    return f"""import "date"
f = (r) => {filtro}
antes = from(bucket: "planta") |> range(start: date.sub(d: 30d, from: v.timeRangeStart), stop: v.timeRangeStart)
  |> filter(fn: f) |> last() |> map(fn: (r) => ({{r with _time: v.timeRangeStart}}))
dentro = from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop) |> filter(fn: f)
datos = union(tables: [antes, dentro]) |> filter(fn: (r) => r._field == "{campo}")
"""


# ------------------------------------------------------------------ paneles
_id = [0]


def subir_imports(query):
    lineas = query.split("\n")
    imports = sorted({l.strip() for l in lineas if l.strip().startswith("import ")})
    resto = [l for l in lineas if not l.strip().startswith("import ")]
    return "\n".join(imports + resto)


def panel(tipo, titulo, x, y, w, h, query, descripcion="", **extra):
    query = subir_imports(query)
    _id[0] += 1
    p = {"id": _id[0], "type": tipo, "title": titulo, "description": descripcion, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "targets": [{"refId": "A", "datasource": DS, "query": query}],
         "fieldConfig": {"defaults": {}, "overrides": []}, "options": {}}
    for k, v in extra.items():
        p[k] = v
    return p


def fila(titulo, y):
    _id[0] += 1
    return {"id": _id[0], "type": "row", "title": titulo, "collapsed": False, "panels": [],
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}}


def stat(titulo, x, y, w, h, query, mappings=None, unidad=None, color=None, descripcion="", texto="value",
         decimales=None, umbrales=None):
    defaults = {"color": {"mode": "fixed", "fixedColor": color or "#8e9196"} if not (mappings or umbrales)
                else {"mode": "thresholds"}}
    if mappings:
        defaults["mappings"] = mappings
        defaults["thresholds"] = {"mode": "absolute", "steps": [{"color": GRIS, "value": None}]}
    if umbrales:
        defaults["thresholds"] = {"mode": "absolute", "steps": umbrales}
    if unidad:
        defaults["unit"] = unidad
    if decimales is not None:
        defaults["decimals"] = decimales
    p = panel("stat", titulo, x, y, w, h, query, descripcion)
    p["fieldConfig"]["defaults"] = defaults
    p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background" if (mappings or umbrales) else "value", "graphMode": "none",
                    "textMode": texto, "justifyMode": "center", "orientation": "auto", "wideLayout": True,
                    "showPercentChange": False}
    return p


def colores_estacion():
    return [{"matcher": {"id": "byName", "options": n},
             "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
            for n, c in COLOR_EST.items()]


def timeline(titulo, x, y, w, h, query, mappings=None, descripcion="", fila_alto=0.85, valores="auto",
             umbrales=None):
    p = panel("state-timeline", titulo, x, y, w, h, query, descripcion)
    p["fieldConfig"]["defaults"] = {
        "custom": {"fillOpacity": 85, "lineWidth": 0, "hideFrom": {"legend": False, "tooltip": False, "viz": False}},
        # color fijo: en modo umbrales Grafana 12 ignora los mapeos de valor y pinta el rango ("-∞+")
        "color": {"mode": "fixed", "fixedColor": GRIS},
        "mappings": mappings or []}
    p["options"] = {"showValue": valores, "rowHeight": fila_alto, "mergeValues": True, "alignValue": "left",
                    "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "single", "sort": "none"}}
    return p


def construir(catalogo):
    entradas, salidas = etiquetas_es(catalogo)
    paneles = []
    y = 0

    # ================================================================ LÍNEA
    paneles.append(fila("Línea completa", y)); y += 1

    q_estado_linea = ULTIMOS + NOMBRES_FLUX + """
import "dict"
ultimos(est: (r) => true)
  |> map(fn: (r) => ({k: 1, est: dict.get(dict: nombres, key: r.estacion, default: r.estacion), _value: estado(r: r)}))
  |> group() |> pivot(rowKey: ["k"], columnKey: ["est"], valueColumn: "_value") |> drop(columns: ["k"])
"""
    paneles.append(stat("Estado de cada estación", 0, y, 24, 4, q_estado_linea, mappings=mapeo(ESTADOS),
                        texto="value_and_name",
                        descripcion="Calculado como Estado_general de la HMI: seta, emergencia, etapa de gestión, "
                                    "manual, rearme, ciclo y marcha."))
    y += 4

    q_etapas_linea = antes_y_rango(
        'r._measurement == "senal" and r.senal == "estado/etapa_gestion"', "valor_i") + NOMBRES_FLUX + """
import "dict"
datos
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    paneles.append(timeline("Recorrido del palet por la línea (etapa de gestión)", 0, y, 16, 8, q_etapas_linea,
                            mappings=mapeo(ETAPAS_GESTION), fila_alto=0.8,
                            descripcion="Est_DB_Gestor.Etapa_gestion de cada estación: espera, leer RFID, "
                                        "aplicación, escribir RFID, evacuar."))

    q_palets = NOMBRES_FLUX + """
import "dict"
from(bucket: "planta") |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_i" and r.senal == "proceso/cnt_total")
  |> last()
  |> map(fn: (r) => ({k: 1, est: dict.get(dict: nombres, key: r.estacion, default: r.estacion), _value: r._value}))
  |> group() |> pivot(rowKey: ["k"], columnKey: ["est"], valueColumn: "_value") |> drop(columns: ["k"])
"""
    p = panel("bargauge", "Palets procesados por estación", 16, y, 8, 8, q_palets,
              "DB_Trazabilidad.Contador_registros: suma 1 por cada palet que procesa la estación.")
    p["fieldConfig"]["defaults"] = {"color": {"mode": "fixed", "fixedColor": AZUL}, "min": 0, "decimals": 0}
    p["fieldConfig"]["overrides"] = colores_estacion()
    p["options"] = {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True, "valueMode": "text",
                    "namePlacement": "left", "sizing": "auto", "minVizHeight": 16, "maxVizHeight": 34,
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
    paneles.append(p)
    y += 8

    q_dgs = NOMBRES_FLUX + """
import "dict"
from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "recibidos")
  |> derivative(unit: 1s, nonNegative: true)
  |> aggregateWindow(every: v.windowPeriod, fn: mean, createEmpty: false)
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["_field"])
"""
    p = panel("timeseries", "Datagramas recibidos por segundo", 0, y, 12, 7, q_dgs,
              "Ritmo de telemetría UDP que llega de cada PLC.")
    p["fieldConfig"]["defaults"] = {"unit": "short", "decimals": 1, "min": 0,
                                    "custom": {"lineWidth": 2, "fillOpacity": 8, "showPoints": "never",
                                               "drawStyle": "line", "lineInterpolation": "smooth",
                                               "axisSoftMin": 0, "gradientMode": "opacity"}}
    p["fieldConfig"]["overrides"] = colores_estacion()
    p["options"] = {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"}}
    paneles.append(p)

    q_com = NOMBRES_FLUX + """
import "dict"
en = from(bucket: "planta") |> range(start: -5m)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "en_linea") |> last()
  |> map(fn: (r) => ({est: r.estacion, en_linea: if r._value then 1 else 0}))
pe = from(bucket: "planta") |> range(start: -5m)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "perdidos") |> last()
  |> map(fn: (r) => ({est: r.estacion, perdidos: r._value}))
rc = from(bucket: "planta") |> range(start: -5m)
  |> filter(fn: (r) => r._measurement == "plc" and r._field == "recibidos") |> last()
  |> map(fn: (r) => ({est: r.estacion, recibidos: r._value}))
join(tables: {a: join(tables: {a: en, b: pe}, on: ["est"]), b: rc}, on: ["est"])
  |> map(fn: (r) => ({"Estación": dict.get(dict: nombres, key: r.est, default: r.est), "PLC": r.en_linea,
                      "Recibidos": r.recibidos, "Perdidos": r.perdidos,
                      "Pérdidas %": if r.recibidos > 0 then float(v: r.perdidos) * 100.0 / float(v: r.recibidos + r.perdidos) else 0.0}))
  |> group() |> sort(columns: ["Estación"])
"""
    p = panel("table", "Comunicación con los PLC", 12, y, 12, 7, q_com)
    p["fieldConfig"]["defaults"] = {"custom": {"align": "center", "cellOptions": {"type": "auto"}}}
    p["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byName", "options": "PLC"},
         "properties": [{"id": "mappings", "value": mapeo({1: ("En línea", GOOD), 0: ("Sin conexión", CRIT)})},
                        {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}]},
        {"matcher": {"id": "byName", "options": "Pérdidas %"},
         "properties": [{"id": "decimals", "value": 2}, {"id": "unit", "value": "percent"},
                        {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                            {"color": GOOD, "value": None}, {"color": WARN, "value": 0.5}, {"color": CRIT, "value": 2}]}},
                        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
        {"matcher": {"id": "byName", "options": "Estación"},
         "properties": [{"id": "custom.align", "value": "left"}]}]
    p["options"] = {"showHeader": True, "cellHeight": "md", "footer": {"show": False}}
    paneles.append(p)
    y += 7

    # ================================================================ ESTACIÓN
    paneles.append(fila("Estación: ${estacion:text}", y)); y += 1
    E = '(r) => r.estacion == "${estacion}"'
    q_estado = ULTIMOS + f"ultimos(est: {E}) |> map(fn: (r) => ({{_value: estado(r: r)}}))"
    paneles.append(stat("Estado", 0, y, 6, 5, q_estado, mappings=mapeo(ESTADOS)))

    def ultimo(senal, campo="valor_i", rango="-30d"):
        return (f'from(bucket: "planta") |> range(start: {rango})\n'
                f'  |> filter(fn: (r) => r._measurement == "senal" and r.estacion == "${{estacion}}" '
                f'and r.senal == "{senal}" and r._field == "{campo}")\n  |> last() |> keep(columns: ["_time", "_value"])')

    paneles.append(stat("Modo", 6, y, 3, 5, ultimo("estado/modo_auto", "valor_b") + " |> toInt()",
                        mappings=mapeo({1: ("Auto", AZUL), 0: ("Manual", WARN)})))
    paneles.append(stat("Palet en estación", 9, y, 3, 5, ultimo("palet/id"), color=AZUL,
                        descripcion="Id del palet leído por RFID (DB_Trazabilidad.Id_palet)."))
    paneles.append(stat("Palets procesados", 12, y, 3, 5, ultimo("proceso/cnt_total"), color="#00a888"))

    q_estancia = FLANCOS + f"""flancos(est: {E}, inicio: -7d)
  |> elapsed(unit: 1ms) |> filter(fn: (r) => r._value == -1)
  |> last() |> map(fn: (r) => ({{_time: r._time, _value: float(v: r.elapsed) / 1000.0}}))"""
    paneles.append(stat("Última estancia", 15, y, 3, 5, q_estancia, unidad="s", decimales=1, color=AZUL,
                        descripcion="Tiempo que estuvo el último palet en la estación (etapa de gestión > 0)."))
    q_ciclo = FLANCOS + f"""flancos(est: {E}, inicio: -7d)
  |> filter(fn: (r) => r._value == 1) |> elapsed(unit: 1ms)
  |> last() |> map(fn: (r) => ({{_time: r._time, _value: float(v: r.elapsed) / 1000.0}}))"""
    paneles.append(stat("Tiempo entre palets", 18, y, 3, 5, q_ciclo, unidad="s", decimales=1, color=AZUL,
                        descripcion="Tiempo entre la llegada de los dos últimos palets."))
    q_en = ('from(bucket: "planta") |> range(start: -5m)\n'
            '  |> filter(fn: (r) => r._measurement == "plc" and r.estacion == "${estacion}" and r._field == "en_linea")\n'
            '  |> last() |> toInt() |> keep(columns: ["_time", "_value"])')
    paneles.append(stat("PLC", 21, y, 3, 5, q_en, mappings=mapeo({1: ("En línea", GOOD), 0: ("Sin conexión", CRIT)})))
    y += 5

    q_etapas = antes_y_rango(
        'r._measurement == "senal" and r.estacion == "${estacion}" and r.senal =~ /^estado\\/etapa_/', "valor_i") + """
etiquetas = ["estado/etapa_gestion": "Gestión", "estado/etapa_cinta": "Cinta", "estado/etapa_rfid": "RFID", "estado/etapa_app": "Aplicación"]
import "dict"
datos
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: etiquetas, key: r.senal, default: r.senal)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    p = timeline("Etapas de la secuencia", 0, y, 16, 7, q_etapas, valores="always",
                 descripcion="Etapas de gestión, cinta, RFID y aplicación (número de etapa del SCL).",
                 umbrales=[{"color": GRIS, "value": None}, {"color": AZUL, "value": 1}, {"color": GOOD, "value": 10},
                           {"color": "#00a888", "value": 100}, {"color": CRIT, "value": 900}])
    p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": "Gestión"},
                                      "properties": [{"id": "mappings", "value": mapeo(ETAPAS_GESTION)}]}]
    paneles.append(p)

    q_estancias = FLANCOS + f"""flancos(est: {E}, inicio: v.timeRangeStart)
  |> elapsed(unit: 1ms) |> filter(fn: (r) => r._value == -1)
  |> map(fn: (r) => ({{_time: r._time, _value: float(v: r.elapsed) / 1000.0, _field: "Estancia"}}))"""
    p = panel("timeseries", "Estancia de cada palet", 16, y, 8, 7, q_estancias,
              "Una barra por palet: segundos desde que llega hasta que se evacua.")
    p["fieldConfig"]["defaults"] = {"unit": "s", "decimals": 1, "min": 0, "color": {"mode": "fixed", "fixedColor": AZUL},
                                    "custom": {"drawStyle": "bars", "barAlignment": 0, "lineWidth": 1,
                                               "fillOpacity": 70, "showPoints": "never", "barWidthFactor": 0.6}}
    p["options"] = {"legend": {"showLegend": False}, "tooltip": {"mode": "single"}}
    paneles.append(p)
    y += 7

    def q_es(tabla):
        dic = "[" + ", ".join(f'"{k}": "{v}"' for k, v in sorted(tabla.items(), key=lambda kv: kv[1])) + "]"
        return antes_y_rango(
            'r._measurement == "senal" and r.estacion == "${estacion}" and r.senal =~ /^es\\//', "valor_b") + f"""
import "dict"
etiquetas = {dic}
datos
  |> filter(fn: (r) => dict.get(dict: etiquetas, key: r.senal, default: "") != "")
  |> map(fn: (r) => ({{_time: r._time, _value: r._value, _field: dict.get(dict: etiquetas, key: r.senal, default: r.senal)}}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""

    on_off = [{"type": "value", "options": {"true": {"text": "ON", "color": GOOD, "index": 0},
                                            "false": {"text": "off", "color": "#2c3036", "index": 1}}}]
    p = timeline("Entradas (I)", 0, y, 12, 19, q_es(entradas), mappings=on_off, fila_alto=0.75, valores="never",
                 descripcion="Entradas digitales del PLC, bit a bit, con su dirección.")
    p["options"]["sortBy"] = "name"
    paneles.append(p)
    p = timeline("Salidas (Q)", 12, y, 12, 19, q_es(salidas), mappings=on_off, fila_alto=0.75, valores="never",
                 descripcion="Salidas digitales del PLC, bit a bit, con su dirección.")
    paneles.append(p)
    y += 19

    q_alarmas = """proc = from(bucket: "planta") |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "senal" and r._field == "valor_b" and r.estacion == "${estacion}" and (r.senal =~ /^alarmas\\// or r.senal == "estado/app_alarma" or r.senal == "estado/emergencia" or r.senal == "estado/hay_alarma"))
  |> last() |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({_time: r._time, Origen: "Proceso", Alarma: r.senal}))
com = from(bucket: "planta") |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "alarma" and r._field == "activa" and r.estacion == "${estacion}")
  |> last() |> filter(fn: (r) => r._value == true)
  |> map(fn: (r) => ({_time: r._time, Origen: "Comunicación", Alarma: r.tipo + " · " + r.senal}))
union(tables: [proc, com]) |> group() |> sort(columns: ["_time"], desc: true) |> rename(columns: {_time: "Desde"})
"""
    p = panel("table", "Alarmas activas", 0, y, 8, 9, q_alarmas)
    p["fieldConfig"]["defaults"] = {"custom": {"align": "left", "cellOptions": {"type": "auto"}}}
    p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": "Origen"},
                                      "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                                     {"id": "color", "value": {"mode": "fixed", "fixedColor": CRIT}}]}]
    p["options"] = {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}
    paneles.append(p)

    q_todas = """import "strings"
b = from(bucket: "planta") |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r.estacion == "${estacion}" and r._field == "valor_b" and not (r.senal =~ /^es\\//))
  |> last() |> map(fn: (r) => ({_time: r._time, senal: r.senal, valor: if r._value then "ON" else "off"}))
n = from(bucket: "planta") |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "senal" and r.estacion == "${estacion}" and (r._field == "valor_i" or r._field == "valor_f"))
  |> last() |> map(fn: (r) => ({_time: r._time, senal: r.senal, valor: string(v: r._value)}))
union(tables: [b, n]) |> group()
  |> map(fn: (r) => ({"Señal": r.senal, "Valor": r.valor, "Último cambio": r._time}))
  |> sort(columns: ["Señal"])
"""
    p = panel("table", "Todas las señales de la estación (último valor)", 8, y, 16, 9, q_todas,
              "Lo que se pide en config/variables/variables_<estación>.txt, menos las E/S bit a bit.")
    p["fieldConfig"]["defaults"] = {"custom": {"align": "left", "filterable": True, "cellOptions": {"type": "auto"}}}
    p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": "Valor"},
                                      "properties": [{"id": "custom.align", "value": "center"},
                                                     {"id": "custom.width", "value": 110}]}]
    p["options"] = {"showHeader": True, "cellHeight": "sm", "footer": {"show": False},
                    "sortBy": [{"displayName": "Señal", "desc": False}]}
    paneles.append(p)

    return {
        "uid": "pbl2-maqueta", "title": "CP Lab · Maqueta en vivo", "tags": ["pbl2", "maqueta"],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "5s",
        "time": {"from": "now-30m", "to": "now"}, "schemaVersion": 39, "version": 1,
        "description": "Las 4 estaciones de la maqueta: estado, recorrido del palet, E/S y comunicaciones. "
                       "Generado por despliegue/grafana/generar_maqueta.py.",
        "links": [{"title": "Seguimiento de la pieza", "type": "link", "url": "/d/pbl2-seguimiento", "icon": "dashboard",
                   "keepTime": True}],
        "templating": {"list": [
            {"name": "estacion", "label": "Estación", "type": "custom", "multi": False, "includeAll": False,
             "query": ", ".join(f"{n} : {k}" for k, n in ESTACIONES),
             "current": {"text": ESTACIONES[0][1], "value": ESTACIONES[0][0]},
             "options": [{"text": n, "value": k, "selected": i == 0} for i, (k, n) in enumerate(ESTACIONES)]}]},
        "panels": paneles,
    }


if __name__ == "__main__":
    tablero = construir(sys.argv[1] if len(sys.argv) > 1 else None)
    salida = AQUI / "maqueta.json"
    salida.write_text(json.dumps(tablero, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{salida}: {len(tablero['panels'])} paneles")
