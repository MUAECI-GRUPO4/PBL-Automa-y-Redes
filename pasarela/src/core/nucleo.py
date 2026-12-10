"""Núcleo de datos de la pasarela. Cumple la interfaz Core de docs/contratos.md (apartado 2).

Una entrada (el conector UDP de los PLC) y varias salidas (MQTT, OPC UA, Modbus, TCP), cada una en su hilo:

    entrada UDP ──ingest(Signal)──► tabla de últimos valores ──► get / snapshot   (salidas que preguntan: Modbus)
                                        │
                                        └─ copia en el buzón de cada salida ──► hilo MQTT, hilo OPC UA, hilo TCP…

  - ingest() solo actualiza la tabla y deja una copia en cada buzón: no espera a ninguna salida.
    Una salida lenta o colgada no frena la recepción ni a las demás salidas.
  - Solo se reparten los cambios (valor o calidad distintos del anterior).
  - Buzón en modo "ultimo" (telemetría): guarda el último valor de cada señal; si llega otro antes de que la
    salida lo recoja, lo pisa. Memoria acotada (una entrada por señal) y nunca se envía un dato atrasado.
  - Buzón en modo "cola" (eventos, alarmas): guarda todos en orden, hasta max_cola; los que no caben se cuentan.
  - Calidad (D3): si una señal lleva más de tiempo_max_ms sin llegar pasa a BAD, se guarda así y se avisa a las
    salidas. Lo hace un hilo vigilante (start/stop) o quien llame a revisar_caducadas().
  - No hay ninguna operación de escritura hacia el PLC (O1).

Uso típico de una salida:

    buzon = nucleo.buzon("opcua")                 # o nucleo.buzon("alarmas", modo="cola", prefijo="cplab/out/")
    while not parar.is_set():
        for s in buzon.sacar(timeout=1.0):        # lote con los cambios pendientes (puede venir vacío)
            enviar(s)

o, como dice el contrato, con un callback: nucleo.subscribe(cb). El callback se ejecuta en un hilo propio de
ese suscriptor, nunca en el de la entrada.

Solo biblioteca estándar (Python 3.7 o superior).
"""
from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional

log = logging.getLogger("pasarela.nucleo")

MODO_ULTIMO = "ultimo"
MODO_COLA = "cola"
CALIDADES = ("GOOD", "BAD")


@dataclass(frozen=True)
class Signal:
    """Dato común de la pasarela (docs/contratos.md, apartado 1)."""
    path: str          # planta/estacion/senal, p. ej. cplab/backcover/ib0
    value: bool | int | float
    ts_origin: int     # ms UTC, marca del PLC
    ts_rx: int         # ms UTC, llegada a la pasarela
    quality: str       # GOOD o BAD
    unit: str
    plc_id: int


def ahora_ms() -> int:
    return time.time_ns() // 1_000_000


def estacion_de(path: str) -> str:
    partes = path.split("/")
    return partes[1] if len(partes) > 1 else path


class Buzon:
    """Copia de los cambios para UNA salida. La entrada llama a poner(); la salida, a sacar() desde su hilo."""

    def __init__(self, nombre: str, modo: str = MODO_ULTIMO, prefijo: str = "", max_cola: int = 10000):
        if modo not in (MODO_ULTIMO, MODO_COLA):
            raise ValueError(f"modo debe ser {MODO_ULTIMO!r} o {MODO_COLA!r}, no {modo!r}")
        self.nombre, self.modo, self.prefijo = nombre, modo, prefijo
        self._pend = {} if modo == MODO_ULTIMO else collections.deque(maxlen=max_cola)
        self._cv = threading.Condition()
        self._cerrado = False
        self.recibidas = 0      # cambios que han llegado a este buzón
        self.entregadas = 0     # recogidos por la salida
        self.fusionadas = 0     # pisados por uno más nuevo antes de recogerlos (modo ultimo)
        self.descartadas = 0    # cola llena: se pierde el más antiguo (modo cola)
        self.errores = 0        # excepciones del callback (solo con subscribe)

    def acepta(self, path: str) -> bool:
        return path.startswith(self.prefijo)

    def poner(self, s: Signal) -> None:
        with self._cv:
            if self._cerrado:
                return
            self.recibidas += 1
            if self.modo == MODO_ULTIMO:
                if s.path in self._pend:
                    self.fusionadas += 1
                self._pend[s.path] = s
            else:
                if len(self._pend) == self._pend.maxlen:
                    self.descartadas += 1
                self._pend.append(s)
            self._cv.notify()

    def sacar(self, timeout: Optional[float] = 1.0) -> List[Signal]:
        """Todo lo pendiente, de una vez. Espera hasta timeout si no hay nada; lista vacía si no llega nada."""
        with self._cv:
            if not self._pend and not self._cerrado:
                self._cv.wait(timeout)
            lote = list(self._pend.values()) if self.modo == MODO_ULTIMO else list(self._pend)
            self._pend.clear()
            self.entregadas += len(lote)
            return lote

    @property
    def pendientes(self) -> int:
        with self._cv:
            return len(self._pend)

    @property
    def cerrado(self) -> bool:
        return self._cerrado

    def cerrar(self) -> None:
        with self._cv:
            self._cerrado = True
            self._cv.notify_all()

    def contadores(self) -> dict:
        with self._cv:
            return {"modo": self.modo, "prefijo": self.prefijo, "pendientes": len(self._pend),
                    "recibidas": self.recibidas, "entregadas": self.entregadas, "fusionadas": self.fusionadas,
                    "descartadas": self.descartadas, "errores": self.errores}


class Nucleo:
    """Core real. Las estaciones y señales se aprenden de lo que llega por ingest(); `plcs` (estación -> plc_id)
    solo sirve para que un PLC que aún no ha enviado nada salga en health() como fuera de línea."""

    def __init__(self, tiempo_max_ms: int = 1000, reloj: Callable[[], int] = ahora_ms,
                 perdidos: Optional[Callable[[], Dict[str, int]]] = None,
                 plcs: Optional[Dict[str, int]] = None):
        self.tiempo_max_ms = tiempo_max_ms
        self.reloj = reloj
        self._perdidos = perdidos or (lambda: {})    # lo da la entrada UDP (huecos en la secuencia)
        self._lock = threading.Lock()
        self._ultimo: Dict[str, Signal] = {}
        self._caducadas: set = set()                  # paths pasados a BAD por tiempo
        self._buzones: List[Buzon] = []
        self._hilos: List[threading.Thread] = []
        self._plc_id: Dict[str, int] = dict(plcs or {})
        self._recibidos: Dict[str, int] = collections.Counter()
        self._ultima_foto: Dict[str, int] = {}
        self._intervalo: Dict[str, int] = {}
        self._maximo: Dict[str, int] = {}
        self.ingestados = 0
        self.cambios = 0
        self.rechazados = 0
        self._parar = threading.Event()
        self._vigilante: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ entrada -> núcleo
    def ingest(self, s: Signal) -> None:
        if s.quality not in CALIDADES or not s.path:
            with self._lock:
                self.rechazados += 1
            log.warning("señal rechazada: %r", s)
            return
        estacion = estacion_de(s.path)
        with self._lock:
            self.ingestados += 1
            previo = self._ultimo.get(s.path)
            self._plc_id.setdefault(estacion, s.plc_id)
            if self._ultima_foto.get(estacion) != s.ts_origin:   # un datagrama = una foto de la estación
                self._ultima_foto[estacion] = s.ts_origin
                self._recibidos[estacion] += 1
            if previo is not None:
                intervalo = s.ts_rx - previo.ts_rx
                self._intervalo[s.path] = intervalo
                self._maximo[s.path] = max(self._maximo.get(s.path, 0), intervalo)
            self._ultimo[s.path] = s
            self._caducadas.discard(s.path)
            cambia = previo is None or previo.value != s.value or previo.quality != s.quality \
                or type(previo.value) is not type(s.value)
            if cambia:
                self.cambios += 1
            buzones = list(self._buzones)
        if cambia:
            self._repartir(s, buzones)

    @staticmethod
    def _repartir(s: Signal, buzones: List[Buzon]) -> None:
        for b in buzones:                 # fuera del lock del núcleo: cada buzón tiene el suyo y es inmediato
            if b.acepta(s.path):
                b.poner(s)

    # ------------------------------------------------------------------ núcleo -> salidas
    def buzon(self, nombre: str, modo: str = MODO_ULTIMO, prefijo: str = "", max_cola: int = 10000) -> Buzon:
        """Crea el buzón de una salida. La salida lo vacía con sacar() desde su propio hilo."""
        b = Buzon(nombre, modo, prefijo, max_cola)
        with self._lock:
            self._buzones.append(b)
        return b

    def quitar(self, b: Buzon) -> None:
        b.cerrar()
        with self._lock:
            if b in self._buzones:
                self._buzones.remove(b)

    def subscribe(self, cb: Callable[[Signal], None], modo: str = MODO_ULTIMO, prefijo: str = "",
                  nombre: Optional[str] = None) -> Buzon:
        """Interfaz del contrato: cb(señal) por cada cambio. Se llama desde un hilo propio de este suscriptor."""
        b = self.buzon(nombre or getattr(cb, "__qualname__", "suscriptor"), modo, prefijo)

        def despachar():
            while not b.cerrado:
                for s in b.sacar(timeout=0.5):
                    try:
                        cb(s)
                    except Exception:      # un fallo de una salida no debe parar su hilo ni a las demás
                        with b._cv:
                            b.errores += 1
                        log.exception("error en el suscriptor %s", b.nombre)

        hilo = threading.Thread(target=despachar, name=f"nucleo_{b.nombre}", daemon=True)
        with self._lock:
            self._hilos.append(hilo)
        hilo.start()
        return b

    def get(self, path: str) -> Optional[Signal]:
        with self._lock:
            return self._ultimo.get(path)

    def snapshot(self, prefijo: str = "") -> Dict[str, Signal]:
        """Copia del último valor de cada señal (las caducadas ya están en BAD)."""
        with self._lock:
            return {p: s for p, s in self._ultimo.items() if p.startswith(prefijo)}

    # ------------------------------------------------------------------ calidad por tiempo (D3)
    def revisar_caducadas(self) -> int:
        """Pasa a BAD las señales que llevan más de tiempo_max_ms sin llegar y avisa a las salidas.
        Conserva el último valor bueno y su ts_origin. Devuelve cuántas han caducado ahora."""
        ahora = self.reloj()
        nuevas = []
        with self._lock:
            for p, s in self._ultimo.items():
                if p not in self._caducadas and ahora - s.ts_rx > self.tiempo_max_ms:
                    self._caducadas.add(p)
                    if s.quality != "BAD":
                        nuevas.append(replace(s, quality="BAD"))
            for s in nuevas:
                self._ultimo[s.path] = s
            self.cambios += len(nuevas)
            buzones = list(self._buzones)
        for s in nuevas:
            self._repartir(s, buzones)
        return len(nuevas)

    def start(self, periodo_s: Optional[float] = None) -> None:
        """Arranca el vigilante de caducidad (por defecto, 4 revisiones por tiempo máximo)."""
        if self._vigilante and self._vigilante.is_alive():
            return
        periodo = periodo_s if periodo_s is not None else self.tiempo_max_ms / 4000
        self._parar.clear()

        def vigilar():
            while not self._parar.wait(periodo):
                try:
                    self.revisar_caducadas()
                except Exception:
                    log.exception("fallo revisando caducidad")

        self._vigilante = threading.Thread(target=vigilar, name="nucleo_vigilante", daemon=True)
        self._vigilante.start()

    def stop(self) -> None:
        self._parar.set()
        with self._lock:
            buzones, hilos = list(self._buzones), list(self._hilos)
        for b in buzones:
            b.cerrar()
        for h in hilos + ([self._vigilante] if self._vigilante else []):
            h.join(timeout=2)

    # ------------------------------------------------------------------ salud (O3)
    def health(self) -> dict:
        """Mismo formato que el núcleo simulado (plc, recepcion, alarmas), que ya usa la salida MQTT,
        más los contadores del núcleo y de cada buzón."""
        ahora = self.reloj()
        perdidos = self._perdidos()
        with self._lock:
            por_estacion = collections.defaultdict(list)
            for p, s in self._ultimo.items():
                por_estacion[estacion_de(p)].append(s)
            plc, alarmas, recepcion = {}, [], {}
            for estacion in sorted(set(self._plc_id) | set(por_estacion)):
                senales = por_estacion.get(estacion, [])
                en_linea = any(ahora - s.ts_rx <= self.tiempo_max_ms for s in senales)
                plc[estacion] = {"plc_id": self._plc_id.get(estacion), "en_linea": en_linea,
                                 "recibidos": self._recibidos.get(estacion, 0),
                                 "perdidos": perdidos.get(estacion, 0),
                                 "duplicados": 0, "desordenados": 0, "rechazados": 0}
                if not en_linea:
                    alarmas.append({"estacion": estacion, "senal": "_plc", "tipo": "perdida_plc"})
                for s in senales:
                    if ahora - s.ts_rx > self.tiempo_max_ms:
                        alarmas.append({"estacion": estacion, "senal": s.path.split("/", 2)[-1],
                                        "tipo": "tiempo_recepcion"})
            for p, intervalo in self._intervalo.items():
                recepcion[p] = {"intervalo_ms": intervalo, "maximo_ms": self._maximo[p]}
            nucleo = {"senales": len(self._ultimo), "ingestados": self.ingestados, "cambios": self.cambios,
                      "rechazados": self.rechazados}
            buzones = list(self._buzones)
        salidas = {b.nombre: b.contadores() for b in buzones}
        return {"plc": plc, "recepcion": recepcion, "alarmas": alarmas, "nucleo": nucleo, "salidas": salidas}
