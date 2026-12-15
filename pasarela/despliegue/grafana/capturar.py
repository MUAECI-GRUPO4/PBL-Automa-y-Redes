#!/usr/bin/env python3
"""Capturas PNG de los paneles de Grafana para la memoria (usa el servicio renderer de compose.monitor.yml).

Uso: python3 capturar.py <carpeta_salida> [desde] [hasta]     (por defecto: now-40m .. now)
Genera, por panel de Grafana, una imagen de página completa y una por cada gráfica, numeradas en orden.
"""
import base64
import json
import sys
import urllib.parse
import urllib.error
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
ENV = dict(l.strip().split("=", 1) for l in open(AQUI.parent / ".env", encoding="utf-8")
           if "=" in l and not l.startswith("#"))
AUTH = "Basic " + base64.b64encode(f"{ENV['GRAFANA_USUARIO']}:{ENV['GRAFANA_CLAVE']}".encode()).decode()
GRAFANA = "http://127.0.0.1:3000"
ANCHO_COL = 80          # píxeles por columna de la rejilla (24 columnas -> 1920 px)
ALTO_FILA = 36          # píxeles por fila de la rejilla
ESTACIONES = ["camara", "backcover", "prensa", "out"]


def get(ruta):
    req = urllib.request.Request(GRAFANA + ruta, headers={"Authorization": AUTH})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def nombre(texto):
    t = texto.lower()
    for a, b in {"á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ñ": "n", "·": "", "(": "", ")": "", ":": ""}.items():
        t = t.replace(a, b)
    return "_".join(p for p in "".join(c if c.isalnum() else " " for c in t).split())[:60]


def guardar(ruta_render, fichero):
    try:
        datos = get(ruta_render)
    except urllib.error.HTTPError as e:
        print(f"  ERROR {fichero.name}: HTTP {e.code}")
        return
    if not datos.startswith(b"\x89PNG"):
        raise RuntimeError(f"{fichero.name}: no es PNG ({datos[:80]!r})")
    fichero.write_bytes(datos)
    print(f"  {fichero.name} ({len(datos) // 1024} KB)")


def capturar(uid, prefijo, salida, desde, hasta, variables=None, paneles_de=None):
    tablero = json.loads(get(f"/api/dashboards/uid/{uid}"))["dashboard"]
    slug = nombre(tablero["title"])
    q = {"orgId": 1, "from": desde, "to": hasta, "tz": "Europe/Madrid", "theme": "dark"}
    q.update(variables or {})
    sufijo = "_" + "_".join(v for v in (variables or {}).values()) if variables else ""
    alto = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in tablero["panels"]) * ALTO_FILA + 120
    guardar(f"/render/d/{uid}?" + urllib.parse.urlencode({**q, "width": 1920, "height": alto, "kiosk": "true"}),
            salida / f"{prefijo}_00_{slug}{sufijo}_completo.png")
    n = 0
    for p in tablero["panels"]:
        if p["type"] == "row" or (paneles_de and not paneles_de(p)):
            continue
        n += 1
        w, h = p["gridPos"]["w"], p["gridPos"]["h"]
        ancho = max(w * ANCHO_COL, 640)
        guardar(f"/render/d-solo/{uid}?" + urllib.parse.urlencode(
            {**q, "panelId": p["id"], "width": ancho, "height": max(h * ALTO_FILA, 200), "scale": 1}),
                salida / f"{prefijo}_{n:02d}_{nombre(p['title'])}{sufijo}.png")


if __name__ == "__main__":
    if len(sys.argv) > 4:  # solo un panel de Grafana: capturar.py salida desde hasta uid prefijo [var=valor]
        v = dict(a.split("=", 1) for a in sys.argv[6:])
        capturar(sys.argv[4], sys.argv[5], Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], v or None)
        sys.exit()
    salida = Path(sys.argv[1]).resolve()
    desde = sys.argv[2] if len(sys.argv) > 2 else "now-40m"
    hasta = sys.argv[3] if len(sys.argv) > 3 else "now"
    salida.mkdir(parents=True, exist_ok=True)
    print("Maqueta en vivo")
    capturar("pbl2-maqueta", "01_maqueta", salida, desde, hasta, {"var-estacion": "camara"})
    # parte de estación para las otras 3 (y > 27: debajo de la fila "Estación")
    for i, est in enumerate(ESTACIONES[1:], 2):
        capturar("pbl2-maqueta", f"0{i}_maqueta", salida, desde, hasta, {"var-estacion": est},
                 paneles_de=lambda p: p["gridPos"]["y"] > 27)
    print("Seguimiento de la pieza")
    capturar("pbl2-seguimiento", "05_seguimiento", salida, desde, hasta, {"var-estacion": "out"})
    print("Contenedores")
    capturar("pbl2-contenedores", "06_contenedores", salida, desde, hasta)
    print("Paneles del grupo (deploy/grafana)")
    capturar("pbl2-planta", "07_planta", salida, desde, hasta)
    capturar("pbl2-estacion", "08_estacion", salida, desde, hasta, {"var-estacion": "backcover"})
