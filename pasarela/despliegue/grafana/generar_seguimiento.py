#!/usr/bin/env python3
"""Genera seguimiento.json: historial de estados de las estaciones y seguimiento de cada palet (pieza).

Uso: python3 generar_seguimiento.py   -> escribe seguimiento.json junto a este script.
Reutiliza las piezas de generar_maqueta.py. Todo se calcula en Flux con las señales que ya llegan:
estado/* (estado de la estación) y palet/* (DB_Trazabilidad, imagen del tag RFID del palet).
"""
import json

import generar_maqueta as m

E_FILTRO = 'r.estacion == "${estacion}"'
SENALES_ESTADO = ["estado/seta_ok", "estado/emergencia", "estado/etapa_gestion", "estado/manual_activo",
                  "estado/app_rearme_requerido", "estado/ciclo_auto_activo", "estado/marcha_permitida"]
SENALES_PALET = ["estado/etapa_gestion", "palet/id", "palet/receta", "palet/calidad",
                 "palet/estaciones_completadas", "palet/codigo_rechazo", "palet/golpes_hechos",
                 "palet/almacen_depositado"]
# ids de 1 a 64; el color se repite cada 8 (dos palets seguidos nunca comparten color)
_COL = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
PALETS = {i: (f"Palet {i}", _COL[(i - 1) % 8]) for i in range(1, 65)}


def serie_rellena(senales, filtro_est="true"):
    """Tabla por estación con una columna por señal en cada instante de cambio, con el último valor conocido.

    Las señales solo se escriben al cambiar: se añade el último valor anterior al rango y se rellena hacia
    delante cada columna."""
    lista = " or ".join(f'r.senal == "{s}"' for s in senales)
    rellenos = "\n".join(f'  |> fill(column: "{s}", usePrevious: true)' for s in senales)
    return f"""import "date"
sel = (r) => r._measurement == "senal" and ({filtro_est}) and ({lista})
pre = from(bucket: "planta") |> range(start: date.sub(d: 30d, from: v.timeRangeStart), stop: v.timeRangeStart)
  |> filter(fn: sel) |> last() |> map(fn: (r) => ({{r with _time: v.timeRangeStart}}))
cur = from(bucket: "planta") |> range(start: v.timeRangeStart, stop: v.timeRangeStop) |> filter(fn: sel)
b = union(tables: [pre, cur]) |> filter(fn: (r) => r._field == "valor_b") |> toInt()
i = union(tables: [pre, cur]) |> filter(fn: (r) => r._field == "valor_i") |> toInt()
serie = union(tables: [b, i])
  |> group(columns: ["estacion"]) |> keep(columns: ["_time", "estacion", "senal", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["senal"], valueColumn: "_value")
  |> sort(columns: ["_time"])
{rellenos}
"""


def construir():
    m._id[0] = 0
    paneles = []
    y = 0
    paneles.append(m.fila("Historial de la línea", y)); y += 1

    # ---- estado de cada estación en el tiempo
    q = m.ULTIMOS + m.NOMBRES_FLUX + "\n" + serie_rellena(SENALES_ESTADO) + """import "dict"
serie
  |> map(fn: (r) => ({_time: r._time, _value: estado(r: r), _field: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["_field"])
"""
    paneles.append(m.timeline("Estado de cada estación", 0, y, 24, 7, q, mappings=m.mapeo(m.ESTADOS),
                              fila_alto=0.85, valores="auto",
                              descripcion="Historial del estado (regla de Estado_general de la HMI) de las 4 estaciones."))
    y += 7

    # ---- qué palet hay en cada estación
    q = m.NOMBRES_FLUX + "\n" + serie_rellena(["estado/etapa_gestion", "palet/id"]) + """import "dict"
import "internal/debug"
dentro = (r) => exists r["estado/etapa_gestion"] and r["estado/etapa_gestion"] > 0
pid = (r) => if exists r["palet/id"] then r["palet/id"] else 0
salidas_cam = serie |> filter(fn: (r) => r.estacion == "camara")
  |> map(fn: (r) => ({r with d: if dentro(r: r) then 1 else 0})) |> difference(columns: ["d"])
  |> filter(fn: (r) => r.d == -1)
  |> map(fn: (r) => ({_time: r._time, estacion: "__cam", et: 0, p: 0, pcam: pid(r: r)}))
todo = serie |> map(fn: (r) => ({_time: r._time, estacion: r.estacion, et: if dentro(r: r) then 1 else 0, p: pid(r: r), pcam: debug.null(type: "int")}))
union(tables: [todo, salidas_cam]) |> group() |> sort(columns: ["_time"])
  |> fill(column: "pcam", usePrevious: true)
  |> filter(fn: (r) => r.estacion != "__cam")
  |> map(fn: (r) => ({_time: r._time,
                      _value: if r.et == 0 then 0 else if r.p > 0 then r.p else if exists r.pcam then r.pcam else 0,
                      _field: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    mp = m.mapeo(PALETS)
    mp[0]["options"]["0"] = {"text": " ", "color": "transparent", "index": 99}
    p = m.timeline("Palet dentro de cada estación", 0, y, 24, 7, q, mappings=mp, fila_alto=0.85, valores="always",
                   descripcion="Id del palet (leído del tag RFID) mientras está en la estación. Sigue el color de un "
                               "palet de izquierda a derecha para ver su recorrido.")
    paneles.append(p)
    y += 7

    q = m.antes_y_rango('r._measurement == "senal" and r.senal == "estado/etapa_gestion"', "valor_i") + m.NOMBRES_FLUX + """
import "dict"
datos
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: nombres, key: r.estacion, default: r.estacion)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    paneles.append(m.timeline("Etapa de gestión de cada estación", 0, y, 24, 7, q,
                              mappings=m.mapeo(m.ETAPAS_GESTION), fila_alto=0.8))
    y += 7

    # ---- tabla de pasos de palet
    paneles.append(m.fila("Paso de cada palet por las estaciones (trazabilidad)", y)); y += 1
    q = m.NOMBRES_FLUX + "\n" + serie_rellena(SENALES_PALET) + """import "dict"
import "experimental/bitwise"
import "internal/debug"
hecho = (c, b, n) => if bitwise.sand(a: int(v: c), b: b) != 0 then n + " ✓" else n + " ·"
v = (r, c) => if exists r[c] then r[c] else 0
serie
  |> map(fn: (r) => ({r with d: if exists r["estado/etapa_gestion"] and r["estado/etapa_gestion"] > 0 then 1 else 0}))
  |> difference(columns: ["d"])
  |> filter(fn: (r) => r.d != 0)
  |> elapsed(unit: 1ms)
  |> filter(fn: (r) => r.d == -1)
  |> map(fn: (r) => {
      c = if exists r["palet/estaciones_completadas"] then r["palet/estaciones_completadas"] else 0
      q = if exists r["palet/calidad"] then r["palet/calidad"] else 0
      rz = if exists r["palet/codigo_rechazo"] then r["palet/codigo_rechazo"] else 0
      return {
        "Salida": r._time,
        "Entrada": time(v: int(v: r._time) - r.elapsed * 1000000),
        "Palet": if exists r["palet/id"] then r["palet/id"] else 0,
        "Estación": dict.get(dict: nombres, key: r.estacion, default: r.estacion),
        "Estancia": float(v: r.elapsed) / 1000.0,
        "Receta": if exists r["palet/receta"] then r["palet/receta"] else 0,
        "Calidad": q,
        "Completadas": hecho(c: c, b: 1, n: "Cám") + "  " + hecho(c: c, b: 2, n: "Back") + "  " + hecho(c: c, b: 4, n: "Prensa") + "  " + hecho(c: c, b: 8, n: "Out"),
        "Rechazo": if rz == 0 then "—" else "estación " + string(v: rz / 16) + " · motivo " + string(v: rz % 16),
        "Golpes": if exists r["palet/golpes_hechos"] then r["palet/golpes_hechos"] else 0}})
  |> group()
  |> map(fn: (r) => ({r with t: if r["Estación"] == "1 · Cámara" then r["Salida"] else r["Entrada"],
                             pc: if r["Estación"] == "1 · Cámara" and r["Palet"] > 0 then r["Palet"] else debug.null(type: "int")}))
  |> sort(columns: ["t"])
  |> fill(column: "pc", usePrevious: true)
  |> map(fn: (r) => ({r with "Id": if r["Palet"] > 0 then "tag" else if exists r.pc then "deducido" else "—",
                             "Palet": if r["Palet"] > 0 then r["Palet"] else if exists r.pc then r.pc else 0}))
  |> drop(columns: ["t", "pc"])
  |> sort(columns: ["Salida"], desc: true)
"""
    q = q.replace('v = (r, c) => if exists r[c] then r[c] else 0\n', "")
    p = m.panel("table", "Historial de paso de palets", 0, y, 24, 10, q,
                "Una fila por cada vez que un palet entra y sale de una estación (etapa de gestión > 0), con los "
                "datos del tag RFID. BackCover y Prensa no leen el byte del id en su máscara RFID: su palet se "
                "deduce (columna Id) como el último que salió de Cámara antes de entrar. Receta, calidad y "
                "completadas solo valen en las estaciones que leen esos bytes del tag.")
    p["fieldConfig"]["defaults"] = {"custom": {"align": "center", "filterable": True, "cellOptions": {"type": "auto"}}}
    p["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byName", "options": "Palet"},
         "properties": [{"id": "mappings", "value": m.mapeo(PALETS)},
                        {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
                        {"id": "custom.width", "value": 90}]},
        {"matcher": {"id": "byName", "options": "Calidad"},
         "properties": [{"id": "mappings", "value": m.mapeo({0: ("Sin evaluar", m.GRIS), 1: ("OK", m.GOOD),
                                                             2: ("NOK", m.CRIT)})},
                        {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "custom.width", "value": 110}]},
        {"matcher": {"id": "byName", "options": "Estancia"},
         "properties": [{"id": "unit", "value": "s"}, {"id": "decimals", "value": 1},
                        {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}},
                        {"id": "color", "value": {"mode": "fixed", "fixedColor": m.AZUL}}]},
        {"matcher": {"id": "byName", "options": "Estación"},
         "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}] +
                       [{"id": "mappings", "value": [{"type": "value", "options": {
                           n: {"color": c, "index": i} for i, (n, c) in enumerate(m.COLOR_EST.items())}}]}]},
        {"matcher": {"id": "byName", "options": "Completadas"},
         "properties": [{"id": "custom.width", "value": 260}]},
        {"matcher": {"id": "byName", "options": "Entrada"}, "properties": [{"id": "unit", "value": "time:HH:mm:ss"}]},
        {"matcher": {"id": "byName", "options": "Salida"}, "properties": [{"id": "unit", "value": "time:HH:mm:ss"}]}]
    p["options"] = {"showHeader": True, "cellHeight": "sm", "footer": {"show": True, "reducer": ["count"],
                                                                        "fields": ["Palet"], "countRows": True}}
    p["transformations"] = [{"id": "organize", "options": {"indexByName": {
        "Salida": 0, "Entrada": 1, "Palet": 2, "Estación": 3, "Estancia": 4, "Receta": 5, "Calidad": 6,
        "Completadas": 7, "Golpes": 8, "Rechazo": 9, "Id": 10}}}]
    paneles.append(p)
    y += 10

    # ---- estación elegida: variables del palet en el tiempo
    paneles.append(m.fila("Palet en ${estacion:text}: datos del tag RFID en el tiempo", y)); y += 1
    filtro = f'r._measurement == "senal" and {E_FILTRO} and (r.senal == "palet/id" or r.senal == "palet/receta" or r.senal == "palet/calidad" or r.senal == "palet/estaciones_completadas" or r.senal == "estado/etapa_gestion")'
    q = m.antes_y_rango(filtro, "valor_i") + """
import "dict"
nb = ["estado/etapa_gestion": "Etapa de gestión", "palet/id": "Palet", "palet/receta": "Receta", "palet/calidad": "Calidad", "palet/estaciones_completadas": "Completadas (máscara)"]
datos
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: nb, key: r.senal, default: r.senal)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    p = m.timeline("Etapa y datos del palet", 0, y, 16, 8, q, valores="always", fila_alto=0.8,
                   umbrales=[{"color": m.GRIS, "value": None}, {"color": m.AZUL, "value": 1}])
    p["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byName", "options": "Etapa de gestión"},
         "properties": [{"id": "mappings", "value": m.mapeo(m.ETAPAS_GESTION)}]},
        {"matcher": {"id": "byName", "options": "Palet"}, "properties": [{"id": "mappings", "value": m.mapeo(PALETS)}]},
        {"matcher": {"id": "byName", "options": "Calidad"},
         "properties": [{"id": "mappings", "value": m.mapeo({0: ("Sin evaluar", m.GRIS), 1: ("OK", m.GOOD),
                                                             2: ("NOK", m.CRIT)})}]}]
    paneles.append(p)

    q_sen = m.antes_y_rango(
        f'r._measurement == "senal" and {E_FILTRO} and (r.senal == "estado/palet_en_estacion" or r.senal == "palet/valido" or r.senal == "estado/emergencia" or r.senal == "estado/app_alarma" or r.senal == "estado/manual_activo")',
        "valor_b") + """
import "dict"
nb = ["estado/palet_en_estacion": "Palet en estación", "palet/valido": "Tag válido", "estado/emergencia": "Emergencia", "estado/app_alarma": "Alarma de aplicación", "estado/manual_activo": "Manual"]
datos
  |> map(fn: (r) => ({_time: r._time, _value: r._value, _field: dict.get(dict: nb, key: r.senal, default: r.senal)}))
  |> group(columns: ["_field"]) |> sort(columns: ["_time"])
"""
    on_off = [{"type": "value", "options": {"true": {"text": "Sí", "color": m.GOOD, "index": 0},
                                            "false": {"text": " ", "color": "#2c3036", "index": 1}}}]
    p = m.timeline("Señales clave", 16, y, 8, 8, q_sen, mappings=on_off, valores="never", fila_alto=0.8)
    p["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byRegexp", "options": "Emergencia|Alarma.*"},
         "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
             "true": {"text": "Sí", "color": m.CRIT, "index": 0}, "false": {"text": " ", "color": "#2c3036", "index": 1}}}]}]}]
    paneles.append(p)
    y += 8

    return {
        "uid": "pbl2-seguimiento", "title": "CP Lab · Seguimiento de la pieza", "tags": ["pbl2", "maqueta"],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"}, "schemaVersion": 39, "version": 1,
        "description": "Historial de estados de las estaciones y recorrido de cada palet. "
                       "Generado por despliegue/grafana/generar_seguimiento.py.",
        "links": [{"title": "Maqueta en vivo", "type": "link", "url": "/d/pbl2-maqueta", "icon": "dashboard",
                   "keepTime": True}],
        "templating": {"list": [
            {"name": "estacion", "label": "Estación", "type": "custom", "multi": False, "includeAll": False,
             "query": ", ".join(f"{n} : {k}" for k, n in m.ESTACIONES),
             "current": {"text": m.ESTACIONES[0][1], "value": m.ESTACIONES[0][0]},
             "options": [{"text": n, "value": k, "selected": i == 0} for i, (k, n) in enumerate(m.ESTACIONES)]}]},
        "panels": paneles,
    }


if __name__ == "__main__":
    tablero = construir()
    salida = m.AQUI / "seguimiento.json"
    salida.write_text(json.dumps(tablero, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{salida}: {len(tablero['panels'])} paneles")
