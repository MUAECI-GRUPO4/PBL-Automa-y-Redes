"""Entrada provisional de la pasarela: telemetria de DL (HTTPS + UDP, tools/telemetria/servidor.py) -> nucleo.

Es la unica pieza que mete datos en el nucleo (ingest). Las salidas (MQTT, OPC UA...) no dependen de ella: se
eligen en src/main.py. Atiende 1 PLC por instancia; el conector de los 4 PLC por un solo socket es la tarea 2.3.

Que hace:
  - Reutiliza la Pasarela de DL sin tocarla: interfaz web en http://127.0.0.1:8080 para cargar el catalogo por
    HTTPS y marcar las variables. El PLC solo manda las marcadas.
  - Por cada valor que llega en un datagrama PD crea una Signal del contrato (docs/contrato_nucleo.md):
      path      cplab/<estacion>/<variable en minusculas, '.' -> '/'>   (o el alias del fichero --subs)
      ts_origin marca_ms del PD (RD_SYS_T del PLC, UTC)
      ts_rx     hora del PC al recibirlo
      quality   BAD si el PLC marca error de lectura (GET_ERR_ID); si no, GOOD (el nucleo pone BAD por tiempo)
  - Entrega todo con nucleo.ingest(); el nucleo filtra los cambios y avisa a las salidas.
  - Al desmarcar una variable en la web se borra del nucleo (olvidar): deja de publicarse y no salta como alarma.

Ficheros de variables (--subs): una por linea, "Nombre", "Nombre=periodo_ms" o "alias = Nombre = periodo_ms";
# para comentarios. Las direcciones directas (DB8.DBB0, IB0) se piden al arrancar; los nombres simbolicos, al
pulsar "Cargar catalogo". Ejemplos en config/variables/.
"""
from __future__ import annotations

import logging
import os
import sys

_TELEMETRIA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools", "telemetria")
if _TELEMETRIA not in sys.path:
    sys.path.insert(0, _TELEMETRIA)

from servidor import PUERTO, PUERTO_WEB, Pasarela, crear_servidor_http, leer_datos  # noqa: E402,F401  (DL)
from core.nucleo import Nucleo, Signal, ahora_ms  # noqa: E402

log = logging.getLogger("pasarela.puente_nucleo")

PLANTA = "cplab"


def path_de(estacion: str, nombre: str) -> str:
    """'DB_App_out.Etapa_app' -> 'cplab/out/db_app_out/etapa_app'; 'DB2.DBD2:real' -> 'cplab/out/db2/dbd2_real'."""
    senal = nombre.strip().lstrip("%").lower().replace('"', "").replace(".", "/").replace(":", "_")
    return f"{PLANTA}/{estacion}/{senal}"


class NucleoPuente(Nucleo):
    """Nucleo real con su estacion declarada (sale en health() aunque aun no haya enviado nada) y la opcion
    de olvidar las senales desmarcadas en la web de DL. olvidar() es solo del puente: no esta en el contrato."""

    def __init__(self, estacion: str, plc_id: int, **kw):
        super().__init__(plcs={estacion: plc_id}, **kw)

    def olvidar(self, paths) -> None:
        with self._lock:
            for p in paths:
                for d in (self._ultimo, self._intervalo, self._maximo):
                    d.pop(p, None)
                self._caducadas.discard(p)


class PuenteNucleo(Pasarela):
    """Pasarela de DL que, ademas de guardar el valor para su web, lo entrega al nucleo como Signal."""

    def __init__(self, ip: str, estacion: str, plc_id: int, nucleo: NucleoPuente, reloj=ahora_ms,
                 puerto: int = PUERTO):
        super().__init__(ip=ip, puerto=puerto)
        self.estacion, self.plc_id, self.nucleo, self.reloj = estacion, plc_id, nucleo, reloj
        self.pendientes: dict[str, int] = {}   # --subs simbolicas a la espera del catalogo
        self.alias: dict[str, str] = {}        # nombre/direccion -> nombre de la senal (--subs con alias)

    def path(self, nombre: str) -> str:
        alias = self.alias.get(nombre) or self.alias.get(nombre.lower())
        return path_de(self.estacion, alias or nombre)

    # --- datos: PD -> Signal ---
    def recibir(self, datagrama):
        ts_rx = self.reloj()
        super().recibir(datagrama)              # DL: contadores de secuencia y valores para su web
        leido = leer_datos(datagrama)
        if not leido:
            return
        _, marca, filas = leido
        with self._lock:
            por_id = {s["id"]: (n, s) for n, s in self.subs.items()}
            senales = []
            for ident, error, _dato in filas:
                if ident not in por_id:
                    continue
                nombre, s = por_id[ident]
                if s["marca"] != marca:        # DL la descarto (longitud que no cuadra)
                    continue
                senales.append((self.path(nombre), s["valor"], bool(error)))
        for path, valor, error in senales:
            if error:                           # sin valor nuevo: se repite el ultimo con calidad BAD
                previo = self.nucleo.get(path)
                if previo is None:
                    continue
                valor = previo.value
            self.nucleo.ingest(Signal(path, valor, marca, ts_rx, "BAD" if error else "GOOD", "", self.plc_id))

    # --- desmarcar: tambien fuera del nucleo ---
    def quitar(self, nombre):
        super().quitar(nombre)
        self.nucleo.olvidar([self.path(nombre)])

    def quitar_todas(self):
        with self._lock:
            nombres = list(self.subs)
        super().quitar_todas()
        self.nucleo.olvidar([self.path(n) for n in nombres])

    # --- catalogo: aplica las --subs simbolicas pendientes ---
    def cargar_catalogo(self, ip, usuario, clave):
        total = super().cargar_catalogo(ip, usuario, clave)
        for nombre, periodo in list(self.pendientes.items()):
            try:
                self.poner(nombre, periodo)
                del self.pendientes[nombre]
            except RuntimeError as e:
                log.warning("--subs %s: %s", nombre, e)
        return total


def _lineas_subs(archivo: str, periodo: int):
    """(alias o None, nombre, periodo) por linea. Formatos: 'Nombre', 'Nombre=periodo' o
    'alias = Nombre = periodo' (periodo vacio = el de por defecto)."""
    with open(archivo, encoding="utf-8") as f:
        for linea in f:
            linea = linea.split("#", 1)[0].strip()
            if not linea:
                continue
            partes = [p.strip() for p in linea.split("=")]
            if len(partes) > 3:
                raise ValueError(f"{archivo}: linea no valida: {linea!r}")
            alias = partes.pop(0) if len(partes) == 3 else None
            nombre, per = partes[0], (partes[1] if len(partes) == 2 else "")
            yield alias, nombre, int(per) if per else periodo


def leer_subs(archivo: str, periodo: int) -> dict[str, int]:
    return {nombre: per for _, nombre, per in _lineas_subs(archivo, periodo)}


def leer_alias(archivo: str) -> dict[str, str]:
    """Nombre (direccion) -> alias, para que la senal no se llame como su direccion (db910/dbw6_int)."""
    return {nombre: alias for alias, nombre, _ in _lineas_subs(archivo, 0) if alias}


def cargar_subs(puente: PuenteNucleo, archivo: str, periodo: int) -> None:
    """Aplica un fichero --subs: las direcciones directas se piden ya; las simbolicas esperan al catalogo."""
    puente.alias = leer_alias(archivo)
    for nombre, per in leer_subs(archivo, periodo).items():
        try:
            puente.poner(nombre, per)              # direcciones directas: ya
        except RuntimeError:
            puente.pendientes[nombre] = per        # simbolicas: al cargar el catalogo
