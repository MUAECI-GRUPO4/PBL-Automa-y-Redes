#!/usr/bin/env python3
"""Simulador de un PLC con FB_Telemetria, para probar la pasarela sin la maqueta (A2).

Hace lo mismo que el FB del PLC (plc/telemetria/README.md), con el mismo protocolo:

    pasarela ──'PS' (suscripciones, cada 2 s)──► simulador     solo acepta 'PS' de la IP de la pasarela
    pasarela ◄──'PD' (valores de las ranuras)─── simulador     a la IP y puerto fijos de la pasarela

- Guarda las suscripciones de los 'PS' (256 ranuras, caducan a los 6 s sin renovar) y envía en un 'PD' las
  ranuras a las que les toca según su periodo, con secuencia y marca de tiempo en ms (UTC), en big-endian.
- La memoria del PLC (áreas I, Q, M y DB) se mueve sola: cada dirección del fichero de variables cambia según su
  tipo (real: senoide con ruido, entero: contador, byte: bits que cambian, bool: onda cuadrada). Lo que no está
  en el fichero se lee como ceros. Una dirección fuera de la memoria sale con error de lectura, como en el PLC.
- Fallos a propósito, para la prueba de D2 y D3: --perdidas, --duplicados y --desorden (probabilidad por
  datagrama) y señales del sistema: SIGUSR1 pausa o reanuda el envío (la pasarela debe dar la alarma de tiempo
  de recepción), SIGUSR2 hace un salto de secuencia (pérdida).

Uso (desde pasarela/):
    python tools/simulador_plc.py --variables config/variables/variables_out.txt --pasarela 127.0.0.1:5000 \\
        --ip 127.0.0.2
La pasarela tiene que tener ese PLC en su lista (config/plcs.csv) con la IP de --ip. Solo biblioteca estándar.
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import random
import signal
import socket
import struct
import sys
import threading
import time
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "telemetria"))
from servidor import AREAS, BYTES, PUERTO, leer_direccion  # noqa: E402  (protocolo de DL)

log = logging.getLogger("simulador_plc")

CADUCIDAD_S = 6.0          # una ranura sin renovar se borra (FB_Telemetria)
MAX_PD = 1440              # bytes como mucho por datagrama 'PD'
TAM_AREA = 4096            # bytes de cada área o DB simulada
PERIODO_MIN_MS = 10        # periodo 0 = "cada ciclo": aquí, cada 10 ms


def ahora_ms() -> int:
    return time.time_ns() // 1_000_000


def leer_variables(ruta: str):
    """(nombre, tipo) de cada dirección directa del fichero (mismo formato que config/variables/)."""
    direcciones = []
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            linea = linea.split("#", 1)[0].split("[", 1)[0].strip()      # sin comentario ni unidad
            if not linea:
                continue
            partes = [p.strip() for p in linea.split("=")]
            nombre = partes[1] if len(partes) == 3 else partes[0]
            base, _, tipo = nombre.partition(":")
            d = leer_direccion(base, tipo or None)
            if d is None:
                log.warning("%s: es simbólica; el simulador solo anima direcciones directas", nombre)
                continue
            direcciones.append((nombre, d))
    return direcciones


class Memoria:
    """Áreas del PLC con valores que cambian con el tiempo."""

    def __init__(self, direcciones, semilla: int = 0):
        self.zonas: dict[tuple[int, int], bytearray] = {}
        self.animadas = []
        self.azar = random.Random(semilla)
        for nombre, (area, db, byte, bit, tipo) in direcciones:
            h = zlib.crc32(nombre.encode())          # cada señal con su propio ritmo, igual en cada arranque
            self.animadas.append((area, db, byte, bit, tipo, h))
            self._zona(area, db)
        self.inicio = time.monotonic()
        self.contador = 0

    def _zona(self, area: int, db: int) -> bytearray:
        return self.zonas.setdefault((area, db), bytearray(TAM_AREA))

    def avanzar(self) -> None:
        t = time.monotonic() - self.inicio
        self.contador += 1
        for area, db, byte, bit, tipo, h in self.animadas:
            z = self._zona(area, db)
            periodo = 5 + h % 25                     # segundos
            if tipo == "bool":
                activo = int(t / (periodo / 2)) % 2 == 1
                z[byte] = (z[byte] | (1 << bit)) if activo else (z[byte] & ~(1 << bit))
            elif tipo in ("real", "lreal"):
                v = (20 + h % 80) + (5 + h % 20) * math.sin(2 * math.pi * t / periodo) + self.azar.gauss(0, 0.2)
                z[byte:byte + BYTES[tipo]] = struct.pack(">f" if tipo == "real" else ">d", v)
            elif tipo in ("byte", "usint", "sint"):
                if self.azar.random() < 0.002:       # cada 5 s de media cambia un bit (entradas y salidas)
                    z[byte] ^= 1 << self.azar.randrange(8)
            else:                                    # enteros: contador que sube cada `periodo / 5` s
                largo = BYTES[tipo]
                v = int(t / max(1, periodo / 5)) % (1 << (8 * largo - 1))
                if tipo in ("word", "int", "uint"):
                    v %= 10                          # etapas de una secuencia: 0..9
                z[byte:byte + largo] = v.to_bytes(largo, "big")

    def leer(self, area: int, db: int, byte: int, bit: int, largo: int):
        """Bytes de la ranura, o None si la dirección no existe (error de lectura en el 'PD')."""
        z = self.zonas.get((area, db))
        if z is None:
            if area == AREAS["DB"]:
                return None                          # DB que no existe en este PLC
            z = self._zona(area, db)
        if byte + max(1, largo) > len(z):
            return None
        if largo == 0:
            return bytes([(z[byte] >> bit) & 1])
        return bytes(z[byte:byte + largo])


class SimuladorPlc:
    def __init__(self, memoria: Memoria, pasarela: tuple[str, int], ip: str = "0.0.0.0", puerto: int = PUERTO,
                 perdidas: float = 0.0, duplicados: float = 0.0, desorden: float = 0.0, semilla: int = 0):
        self.memoria, self.pasarela = memoria, pasarela
        self.perdidas, self.duplicados, self.desorden = perdidas, duplicados, desorden
        self.azar = random.Random(semilla + 1)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((ip, puerto))
        self.sock.settimeout(PERIODO_MIN_MS / 1000)
        self.subs: dict[int, dict] = {}            # id -> area, db, byte, bit, largo, periodo, proximo, visto
        self.seq = 0
        self.pausado = False
        self._retenido: bytes | None = None         # para enviar fuera de orden
        self._parar = threading.Event()
        self.cont = {"ps": 0, "ps_rechazados": 0, "pd": 0, "perdidos": 0, "duplicados": 0, "desordenados": 0}

    # --- 'PS' ---
    def recibir_ps(self, datos: bytes, origen: str) -> None:
        if origen != self.pasarela[0] and self.pasarela[0] not in ("0.0.0.0", ""):
            self.cont["ps_rechazados"] += 1        # el FB solo acepta 'PS' de Ip_pasarela
            return
        if len(datos) < 4 or datos[:3] != b"PS\x01" or len(datos) < 4 + 10 * datos[3]:
            self.cont["ps_rechazados"] += 1
            return
        self.cont["ps"] += 1
        ahora = time.monotonic()
        for i in range(datos[3]):
            ident, area, db, byte, bit, largo, periodo = struct.unpack(">BBHHBBH", datos[4 + 10 * i:14 + 10 * i])
            previa = self.subs.get(ident)
            self.subs[ident] = dict(area=area, db=db, byte=byte, bit=bit, largo=largo,
                                    periodo=max(PERIODO_MIN_MS, periodo) / 1000,
                                    proximo=previa["proximo"] if previa else ahora, visto=ahora)

    # --- 'PD' ---
    def datagramas_pd(self) -> list[bytes]:
        ahora = time.monotonic()
        for ident in [i for i, s in self.subs.items() if ahora - s["visto"] > CADUCIDAD_S]:
            del self.subs[ident]
        filas = []
        for ident, s in sorted(self.subs.items()):
            if ahora < s["proximo"]:
                continue
            s["proximo"] = max(s["proximo"] + s["periodo"], ahora)
            dato = self.memoria.leer(s["area"], s["db"], s["byte"], s["bit"], s["largo"])
            if dato is None:
                filas.append(bytes([ident, 1, max(1, s["largo"])]) + bytes(max(1, s["largo"])))
            else:
                filas.append(bytes([ident, 0, len(dato)]) + dato)
        datagramas, actual, n = [], b"", 0
        for f in filas:
            if 18 + len(actual) + len(f) > MAX_PD:
                datagramas.append((actual, n))
                actual, n = b"", 0
            actual, n = actual + f, n + 1
        if n:
            datagramas.append((actual, n))
        marca = ahora_ms()
        salida = []
        for cuerpo, n in datagramas:
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            salida.append(b"PD\x01\x00" + struct.pack(">IQH", self.seq, marca, n) + cuerpo)
        return salida

    def enviar(self, d: bytes) -> None:
        if self.azar.random() < self.perdidas:
            self.cont["perdidos"] += 1             # la secuencia avanzó y no se envía: hueco en la pasarela
            return
        if self._retenido is None and self.azar.random() < self.desorden:
            self._retenido = d                      # sale después del siguiente
            return
        self.sock.sendto(d, self.pasarela)
        self.cont["pd"] += 1
        if self._retenido is not None:
            self.sock.sendto(self._retenido, self.pasarela)
            self.cont["desordenados"] += 1
            self._retenido = None
        if self.azar.random() < self.duplicados:
            self.sock.sendto(d, self.pasarela)
            self.cont["duplicados"] += 1

    # --- bucle ---
    def ejecutar(self) -> None:
        ultimo_aviso = time.monotonic()
        while not self._parar.is_set():
            try:
                datos, origen = self.sock.recvfrom(2048)
                self.recibir_ps(datos, origen[0])
            except socket.timeout:
                pass
            except OSError as e:
                log.debug("recvfrom: %s", e)
            self.memoria.avanzar()
            if not self.pausado:
                for d in self.datagramas_pd():
                    try:
                        self.enviar(d)
                    except OSError as e:           # pasarela inalcanzable: el PLC sigue igual
                        log.debug("PD: %s", e)
            if time.monotonic() - ultimo_aviso >= 10:
                ultimo_aviso = time.monotonic()
                log.info("ranuras %d, seq %d%s, %s", len(self.subs), self.seq,
                         " (EN PAUSA)" if self.pausado else "", self.cont)

    def parar(self, *_):
        self._parar.set()

    def alternar_pausa(self, *_):
        self.pausado = not self.pausado
        log.warning("envío %s", "EN PAUSA" if self.pausado else "reanudado")

    def saltar_secuencia(self, *_):
        self.seq = (self.seq + 10) & 0xFFFFFFFF
        log.warning("salto de secuencia: la pasarela debe contar 10 perdidos")


def destino(texto: str) -> tuple[str, int]:
    host, _, puerto = texto.rpartition(":")
    return socket.gethostbyname(host), int(puerto)


def main(argv=None) -> None:
    e = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--variables", default=e("SIM_VARIABLES"), required=e("SIM_VARIABLES") is None,
                    help="fichero de variables del PLC (direcciones directas); env SIM_VARIABLES")
    ap.add_argument("--pasarela", default=e("SIM_PASARELA", f"127.0.0.1:{PUERTO}"),
                    help="IP:puerto de la pasarela (Ip_pasarela:Puerto del FB); env SIM_PASARELA")
    ap.add_argument("--ip", default=e("SIM_IP", "0.0.0.0"), help="IP local del PLC simulado; env SIM_IP")
    ap.add_argument("--puerto", type=int, default=int(e("SIM_PUERTO", PUERTO)), help="puerto local (el del FB)")
    ap.add_argument("--perdidas", type=float, default=float(e("SIM_PERDIDAS", 0)), help="probabilidad 0..1")
    ap.add_argument("--duplicados", type=float, default=float(e("SIM_DUPLICADOS", 0)), help="probabilidad 0..1")
    ap.add_argument("--desorden", type=float, default=float(e("SIM_DESORDEN", 0)), help="probabilidad 0..1")
    ap.add_argument("--semilla", type=int, default=int(e("SIM_SEMILLA", 0)))
    a = ap.parse_args(argv)
    logging.basicConfig(level=e("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")

    memoria = Memoria(leer_variables(a.variables), a.semilla)
    pasarela = destino(a.pasarela)
    sim = SimuladorPlc(memoria, pasarela, a.ip, a.puerto, a.perdidas, a.duplicados, a.desorden, a.semilla)
    signal.signal(signal.SIGTERM, sim.parar)
    signal.signal(signal.SIGINT, sim.parar)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, sim.alternar_pausa)
        signal.signal(signal.SIGUSR2, sim.saltar_secuencia)
    log.info("PLC simulado en %s:%d -> pasarela %s:%d, %d direcciones animadas (pérdidas %.3f, duplicados %.3f, "
             "desorden %.3f)", a.ip, sim.sock.getsockname()[1], *pasarela, len(memoria.animadas),
             a.perdidas, a.duplicados, a.desorden)
    sim.ejecutar()
    log.info("parado: %s", sim.cont)


if __name__ == "__main__":
    main()
