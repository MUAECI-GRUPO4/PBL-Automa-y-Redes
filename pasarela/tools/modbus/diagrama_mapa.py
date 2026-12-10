"""Dibuja el mapa de registros Modbus a partir de la tabla CSV, para que el diagrama nunca se separe de la tabla.

Desde pasarela/:
    python tools/modbus/diagrama_mapa.py                    (config/modbus_mapa.csv -> docs/diagramas/)
    python tools/modbus/diagrama_mapa.py otra_tabla.csv --salida carpeta

Genera dos SVG (solo biblioteca estándar):
  mapa_modbus.svg              una columna por estación: bits, registros y registros de estado
  orden_palabras_modbus.svg    cómo va un real (float32) en dos registros con cada orden de palabras
"""
import argparse
import os
import struct
import sys
from collections import OrderedDict
from xml.sax.saxutils import escape

AQUI = os.path.dirname(os.path.abspath(__file__))
PASARELA = os.path.join(AQUI, "..", "..")
sys.path.insert(0, os.path.join(PASARELA, "src"))

from outputs.modbus import TIPOS, cargar_mapa  # noqa: E402

FILA, LETRA = 18, 12
COLOR = {"bool": "#dbeafe", "int16": "#dcfce7", "int32": "#fef3c7", "float32": "#fde2e2", "estado": "#ede9fe",
         "titulo": "#1f2937", "borde": "#9ca3af", "texto": "#111827", "suave": "#6b7280"}
FC = {"bool": "FC01/FC02", "int16": "FC03/FC04", "int32": "FC03/FC04", "float32": "FC03/FC04"}


class Lienzo:
    def __init__(self):
        self.partes = []

    def rect(self, x, y, w, h, relleno, borde=COLOR["borde"]):
        self.partes.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{relleno}" stroke="{borde}"/>')

    def texto(self, x, y, t, tam=LETRA, color=COLOR["texto"], peso="normal", ancla="start", mono=True):
        familia = "Consolas, 'DejaVu Sans Mono', monospace" if mono else "Segoe UI, Arial, sans-serif"
        self.partes.append(f'<text x="{x}" y="{y}" font-family="{familia}" font-size="{tam}" fill="{color}" '
                           f'font-weight="{peso}" text-anchor="{ancla}">{escape(str(t))}</text>')

    def svg(self, ancho, alto):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{ancho}" height="{alto}" '
                f'viewBox="0 0 {ancho} {alto}">\n<rect width="100%" height="100%" fill="#ffffff"/>\n'
                + "\n".join(self.partes) + "\n</svg>\n")


def estacion_de(path):
    partes = path.split("/")
    return partes[1] if len(partes) > 2 else path


def senal_de(path):
    return path.split("/", 2)[-1]


def tabla(lz, x, y, titulo, filas, anchos):
    """filas: [(celdas, color)]. Devuelve la y siguiente."""
    lz.texto(x, y + 13, titulo, peso="bold", mono=False)
    y += FILA + 2
    cab = ("Dirección", "Señal", "Tipo", "Calidad")
    cx = x
    for c, w in zip(cab, anchos):
        lz.rect(cx, y, w, FILA, "#f3f4f6")
        lz.texto(cx + 4, y + 13, c, tam=11, peso="bold", mono=False)
        cx += w
    y += FILA
    for celdas, color in filas:
        cx = x
        for c, w in zip(celdas, anchos):
            lz.rect(cx, y, w, FILA, color)
            lz.texto(cx + 4, y + 13, c, tam=11)
            cx += w
        y += FILA
    return y + 10


def mapa(entradas):
    por_est = OrderedDict()
    for e in entradas:
        por_est.setdefault(estacion_de(e.path), []).append(e)
    anchos = (78, 360, 64, 74)
    ancho_col = sum(anchos) + 30
    lz = Lienzo()
    lz.texto(16, 26, "Mapa de registros Modbus TCP de la pasarela", tam=17, peso="bold", mono=False)
    lz.texto(16, 46, "Solo lectura: cualquier escritura -> excepción 01. Dirección fuera del mapa -> 02. "
                     "Direcciones tal como viajan en la trama (desde 0).", tam=11, color=COLOR["suave"], mono=False)
    x0, y0, alto = 16, 70, 0
    for i, (est, es) in enumerate(por_est.items()):
        x = x0 + i * ancho_col
        y = y0
        lz.rect(x, y, ancho_col - 14, 24, COLOR["titulo"], COLOR["titulo"])
        lz.texto(x + 8, y + 17, f"Estación {est}", tam=13, color="#ffffff", peso="bold", mono=False)
        y += 34
        bits = [e for e in es if e.tipo == "bool"]
        regs = sorted((e for e in es if e.tipo != "bool"), key=lambda e: e.direccion)
        if bits:
            y = tabla(lz, x, y, "Bits: coils / discrete inputs (FC01, FC02)",
                      [((e.direccion, senal_de(e.path), e.tipo, f"{e.estado}.{e.bit}"), COLOR["bool"])
                       for e in sorted(bits, key=lambda e: e.direccion)], anchos)
        if regs:
            filas = []
            for e in regs:
                if TIPOS[e.tipo] == 2:
                    filas.append(((f"{e.direccion}-{e.direccion + 1}", senal_de(e.path), e.tipo,
                                   f"{e.estado}.{e.bit}"), COLOR[e.tipo]))
                else:
                    filas.append(((e.direccion, senal_de(e.path), e.tipo, f"{e.estado}.{e.bit}"), COLOR[e.tipo]))
            y = tabla(lz, x, y, "Registros: holding / input registers (FC03, FC04)", filas, anchos)
        estados = OrderedDict()
        for e in es:
            estados.setdefault(e.estado, {})[e.bit] = e
        lz.texto(x, y + 13, "Registros de estado (FC03, FC04): bit a 1 = GOOD", peso="bold", mono=False)
        y += FILA + 4
        celda = (sum(anchos)) // 16
        for reg, bits_reg in estados.items():
            lz.texto(x, y + 13, f"{reg}", tam=11, peso="bold")
            for b in range(16):
                cx = x + 46 + (15 - b) * (celda - 3)
                usado = b in bits_reg
                lz.rect(cx, y, celda - 3, FILA, COLOR["estado"] if usado else "#f9fafb")
                lz.texto(cx + (celda - 3) / 2, y + 13, b, tam=10, ancla="middle",
                         color=COLOR["texto"] if usado else "#d1d5db")
            y += FILA + 4
        alto = max(alto, y)
    # Leyenda
    y = alto + 10
    for j, (t, c) in enumerate((("bool", COLOR["bool"]), ("int16", COLOR["int16"]), ("int32 (2 registros)", COLOR["int32"]),
                                ("float32 (2 registros)", COLOR["float32"]), ("estado", COLOR["estado"]))):
        lz.rect(16 + j * 150, y, 14, 14, c)
        lz.texto(36 + j * 150, y + 12, t, tam=11, mono=False)
    lz.texto(16, y + 34, "Calidad = registro.bit de su registro de estado. Valores de 32 bits: palabra alta primero "
                         "por defecto (ver orden_palabras_modbus.svg).", tam=11, color=COLOR["suave"], mono=False)
    return lz.svg(x0 + len(por_est) * ancho_col, y + 50)


def orden_palabras(valor=12.5):
    lz = Lienzo()
    alto_, bajo_ = struct.unpack(">HH", struct.pack(">f", valor))
    bytes_ = struct.pack(">f", valor)
    lz.texto(16, 26, "Real (float32 IEEE 754) en dos registros: orden de palabras", tam=17, peso="bold", mono=False)
    lz.texto(16, 48, f"Ejemplo: {valor} = 0x{alto_:04X}{bajo_:04X} (bytes A B C D = "
                     + " ".join(f"{b:02X}" for b in bytes_) + "). Dentro de cada registro, siempre big-endian.",
             tam=12, color=COLOR["suave"], mono=False)
    y = 76
    for nombre, regs, desc in (("alta_primero (por defecto, ABCD)", (alto_, bajo_), ("A B: palabra alta", "C D: palabra baja")),
                               ("baja_primero (CDAB)", (bajo_, alto_), ("C D: palabra baja", "A B: palabra alta"))):
        lz.texto(16, y + 14, f"orden_palabras = {nombre}", peso="bold")
        y += 24
        for k, (r, d) in enumerate(zip(regs, desc)):
            x = 16 + k * 260
            lz.rect(x, y, 250, 44, COLOR["float32"])
            lz.texto(x + 125, y + 19, f"registro n{'+1' if k else ''}   0x{r:04X}", ancla="middle", peso="bold")
            lz.texto(x + 125, y + 36, d, tam=11, ancla="middle", color=COLOR["suave"])
        y += 64
    lz.texto(16, y + 4, "int32 sigue la misma regla. El maestro tiene que estar configurado con el mismo orden.",
             tam=12, color=COLOR["suave"], mono=False)
    return lz.svg(720, y + 24)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tabla", nargs="?", default=os.path.join(PASARELA, "config", "modbus_mapa.csv"))
    ap.add_argument("--salida", default=os.path.join(PASARELA, "docs", "diagramas"))
    a = ap.parse_args()
    entradas = cargar_mapa(a.tabla)
    os.makedirs(a.salida, exist_ok=True)
    for nombre, contenido in (("mapa_modbus.svg", mapa(entradas)), ("orden_palabras_modbus.svg", orden_palabras())):
        ruta = os.path.join(a.salida, nombre)
        with open(ruta, "w", encoding="utf-8", newline="\n") as f:
            f.write(contenido)
        print(ruta)


if __name__ == "__main__":
    main()
