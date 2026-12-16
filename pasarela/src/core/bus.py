"""Bus interno sobre MQTT: lleva el núcleo a las salidas que corren en otros contenedores.

    contenedor pasarela                                              contenedor de cada salida
    entrada ─► Nucleo ─► PublicadorBus ──► Mosquitto (bus/...) ──► NucleoRemoto ─► salida (OPC UA, Modbus, TCP)

NucleoRemoto tiene la misma interfaz que Nucleo (docs/contrato_nucleo.md §3): una salida no sabe si el núcleo está en
su proceso o en otro contenedor, y su código no cambia.

Topics (QoS 1), separados de los públicos (cplab/#, pasarela/#), que usan el alimentador y los clientes MQTT:
  bus/senal/<path>       retenido   {"v", "ts", "ts_rx", "q", "u", "plc", "a"}: la señal completa, con unidad y plc_id.
                                    Vacío: la señal ya no existe
  bus/latido             cada LATIDO_S   {"a", "plc", "alarmas"}
  bus/estado             retenido   "online" u "offline". Last Will: si la pasarela muere, lo publica el broker
  bus/salida/<nombre>    retenido   {"conectada", "activa", "error", "contadores"}, de cada salida, para /salud de la
                                    pasarela. Last Will: {"conectada": false}

Un valor viejo no se da por actual (D3):
  - `a` identifica cada arranque de la pasarela: lo retenido de un arranque anterior no se usa.
  - Sin latido durante corte_max_s (broker, red o pasarela caídos) todas las señales pasan a BAD. Al volver el latido
    se piden otra vez las retenidas, y recuperan su calidad.
Con el broker caído el bus no guarda cambios: al volver se publica el último valor de cada señal, que es lo que sirven
estas salidas. El histórico lo conserva la salida MQTT pública, que sí los guarda en cola.

Solo lectura (O1): con el fichero acl del broker, una salida solo puede escribir su propio estado.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import replace
from typing import Callable, Dict, Optional

import paho.mqtt.client as mqtt

from core.nucleo import Nucleo, Signal, estacion_de

log = logging.getLogger("pasarela.bus")

RAIZ = "bus"
T_SENAL, T_LATIDO, T_ESTADO, T_SALIDA = (f"{RAIZ}/{t}" for t in ("senal", "latido", "estado", "salida"))
LATIDO_S = 1.0
INFORME_S = 5.0


def crear_cliente(usuario: str, clave: str, id_cliente: str) -> mqtt.Client:
    c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=id_cliente,
                    protocol=mqtt.MQTTv311, clean_session=True)
    c.username_pw_set(usuario, clave)
    c.reconnect_delay_set(min_delay=1, max_delay=5)
    return c


def _json(datos) -> str:
    return json.dumps(datos, separators=(",", ":"), ensure_ascii=False, default=str)


class _Conexion:
    """Lo común a los dos lados: conectar, reconectar y saber si hay broker."""

    def _preparar(self, cliente: mqtt.Client, host: str, puerto: int) -> None:
        self.cliente, self.host, self.puerto = cliente, host, puerto
        self.con_broker = False
        cliente.on_connect = self._al_conectar
        cliente.on_disconnect = self._al_desconectar
        cliente.on_message = self._al_mensaje

    def _al_conectar(self, cliente, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.error("bus: el broker rechaza la conexión: %s", reason_code)
            return
        log.info("bus: conectado al broker %s:%d", self.host, self.puerto)
        self._conectado()
        self.con_broker = True

    def _al_desconectar(self, cliente, userdata, flags, reason_code, properties=None) -> None:
        if self.con_broker:
            log.warning("bus: sin conexión con el broker (%s); se reintenta", reason_code)
        self.con_broker = False

    def _al_mensaje(self, cliente, userdata, m) -> None:
        try:
            self._tratar(m.topic, m.payload)
        except Exception:                        # un mensaje malo no para el hilo de red
            log.exception("bus: mensaje no válido en %s", m.topic)

    def _cerrar(self, ultimo_topic: str, ultima_carga: str) -> None:
        if self.con_broker:
            self.cliente.publish(ultimo_topic, ultima_carga, qos=1, retain=True).wait_for_publish(timeout=2)
        self.cliente.disconnect()
        self.cliente.loop_stop()


# ---------------------------------------------------------------- lado de la pasarela
class PublicadorBus(_Conexion):
    def __init__(self, nucleo: Nucleo, host: str, puerto: int = 1883, usuario: str = "pasarela", clave: str = "",
                 id_cliente: str = "pasarela-bus"):
        self.nucleo = nucleo
        self.arranque = uuid.uuid4().hex[:12]
        self._publicadas: Dict[str, tuple] = {}  # path -> (valor, calidad, unidad) de lo último publicado
        self._repetir = threading.Event()        # tras conectar: publicar todo otra vez
        self._salidas: Dict[str, dict] = {}
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo: Optional[threading.Thread] = None
        self._buzon = None
        c = crear_cliente(usuario, clave, id_cliente)
        c.will_set(T_ESTADO, "offline", qos=1, retain=True)
        c.max_inflight_messages_set(200)
        self._preparar(c, host, puerto)

    def start(self) -> None:
        self._buzon = self.nucleo.buzon("bus")
        self.cliente.connect_async(self.host, self.puerto, keepalive=10)
        self.cliente.loop_start()
        self._hilo = threading.Thread(target=self._bucle, name="bus", daemon=True)
        self._hilo.start()

    def stop(self) -> None:
        self._parar.set()
        self.nucleo.quitar(self._buzon)
        self._hilo.join(timeout=5)
        self._cerrar(T_ESTADO, "offline")

    def salidas(self) -> Dict[str, dict]:
        """nombre -> {"conectada", "activa", "error", "contadores"} de las salidas en contenedor que se han visto."""
        with self._lock:
            return dict(self._salidas)

    def _conectado(self) -> None:
        self._repetir.set()
        self.cliente.subscribe(f"{T_SALIDA}/+", qos=1)

    def _tratar(self, topic: str, carga: bytes) -> None:
        nombre = topic.rsplit("/", 1)[1]
        datos = json.loads(carga) if carga else {}
        with self._lock:
            previo = self._salidas.get(nombre, {})
            if not datos.get("conectada") and not datos.get("error"):
                datos["error"] = previo.get("error")     # el Last Will no trae el motivo: se conserva
            self._salidas[nombre] = datos

    def _bucle(self) -> None:
        toca = 0.0
        while not self._parar.is_set():
            lote = self._buzon.sacar(timeout=max(0.0, toca - time.monotonic()))
            try:
                if not self.con_broker:          # no se encola: al volver va el estado completo
                    self._parar.wait(0.1)
                    continue
                if self._repetir.is_set():
                    self._repetir.clear()
                    self._publicadas.clear()
                    self.cliente.publish(T_ESTADO, "online", qos=1, retain=True)
                    toca = 0.0
                for s in lote:
                    self._publicar(s)
                if time.monotonic() >= toca:
                    self._igualar()              # antes que el latido: quien lo recibe ya tiene las señales
                    salud = self.nucleo.health()
                    self.cliente.publish(T_LATIDO, _json({"a": self.arranque, "plc": salud["plc"],
                                                          "alarmas": salud["alarmas"]}), qos=1)
                    toca = time.monotonic() + LATIDO_S
            except Exception:
                log.exception("fallo publicando en el bus")
                self._parar.wait(0.5)

    def _publicar(self, s: Signal) -> None:
        try:
            carga = json.dumps({"v": s.value, "ts": s.ts_origin, "ts_rx": s.ts_rx, "q": s.quality, "u": s.unit,
                                "plc": s.plc_id, "a": self.arranque}, separators=(",", ":"), ensure_ascii=False)
            self.cliente.publish(f"{T_SENAL}/{s.path}", carga, qos=1, retain=True)
        except (TypeError, ValueError) as e:     # un valor o un topic no válidos no paran a los demás
            log.warning("bus: no se publica %s: %s", s.path, e)
        self._publicadas[s.path] = (s.value, s.quality, s.unit)

    def _igualar(self) -> None:
        """Publica lo que falte (al conectar, todo; una unidad cambiada) y borra lo que ya no está en el núcleo."""
        estado = self.nucleo.snapshot()
        for path, s in estado.items():
            if self._publicadas.get(path) != (s.value, s.quality, s.unit):
                self._publicar(s)
        for path in [p for p in self._publicadas if p not in estado]:
            self.cliente.publish(f"{T_SENAL}/{path}", b"", qos=1, retain=True)
            del self._publicadas[path]


# ---------------------------------------------------------------- lado de la salida
class NucleoRemoto(Nucleo, _Conexion):
    """Copia del núcleo de la pasarela con su misma interfaz. La calidad la decide el núcleo de verdad; aquí solo se
    pasa todo a BAD si se pierde el latido."""

    def __init__(self, nombre: str, host: str, puerto: int = 1883, clave: str = "", corte_max_s: float = 3.0,
                 informe: Optional[Callable[[], dict]] = None):
        super().__init__()
        self.nombre, self.corte_max_s = nombre, corte_max_s
        self._informe = informe or (lambda: {})  # lo que la salida cuenta de sí misma
        self.vivo = False                        # hay latido de la pasarela
        self._arranque: Optional[str] = None
        self._pedir = True                       # conexión nueva con el broker: hay que pedir otra vez las señales
        self._latido = 0.0
        self._datos_latido: dict = {}
        c = crear_cliente(nombre, clave, f"salida-{nombre}")
        c.will_set(f"{T_SALIDA}/{nombre}", _json({"conectada": False}), qos=1, retain=True)
        self._preparar(c, host, puerto)

    # --- Core ---
    def start(self, periodo_s: Optional[float] = None) -> None:
        self._parar.clear()
        self.cliente.connect_async(self.host, self.puerto, keepalive=10)
        self.cliente.loop_start()
        hilos = [threading.Thread(target=f, name=n, daemon=True)
                 for f, n in ((self._vigilar, "bus_latido"), (self._informar, "bus_informe"))]
        for h in hilos:
            h.start()
        with self._lock:
            self._hilos += hilos

    def stop(self) -> None:
        self._parar.set()
        self._cerrar(f"{T_SALIDA}/{self.nombre}", _json({"conectada": False, "error": self._informe().get("error")}))
        super().stop()

    def health(self) -> dict:
        with self._lock:
            datos, vivo = self._datos_latido, self.vivo
            propio = {"senales": len(self._ultimo), "ingestados": self.ingestados, "cambios": self.cambios,
                      "rechazados": self.rechazados}
            buzones = list(self._buzones)
        plc, alarmas = datos.get("plc", {}), datos.get("alarmas", [])
        if not vivo:                             # sin latido no se sabe nada de los PLC: todos fuera de línea
            plc = {e: {**d, "en_linea": False} for e, d in plc.items()}
            alarmas = [{"estacion": e, "senal": "_plc", "tipo": "perdida_plc"} for e in plc]
        return {"plc": plc, "recepcion": {}, "alarmas": alarmas, "nucleo": propio,
                "salidas": {b.nombre: b.contadores() for b in buzones}}

    # --- bus ---
    def _conectado(self) -> None:
        self._pedir = True
        self.cliente.subscribe([(T_LATIDO, 1), (T_ESTADO, 1)])

    def _tratar(self, topic: str, carga: bytes) -> None:
        if topic.startswith(T_SENAL + "/"):
            self._senal(topic[len(T_SENAL) + 1:], carga)
        elif topic == T_LATIDO:
            self._al_latir(json.loads(carga))
        elif topic == T_ESTADO and carga == b"offline" and self.vivo:
            self._todo_malo("la pasarela se ha parado")

    def _al_latir(self, d: dict) -> None:
        self._latido, self._datos_latido = time.monotonic(), d
        if self.vivo and not self._pedir and d["a"] == self._arranque:
            return
        if d["a"] != self._arranque:             # pasarela nueva: lo que no vuelva a publicar ya no existe
            self._olvidar_todo()
            self._arranque = d["a"]
        self.vivo, self._pedir = True, False
        log.info("bus: pasarela en marcha (arranque %s): se piden las señales", self._arranque)
        self.cliente.subscribe(f"{T_SENAL}/#", qos=1)     # repetir la suscripción trae otra vez las retenidas

    def _senal(self, path: str, carga: bytes) -> None:
        if not carga:
            with self._lock:
                previo = self._ultimo.pop(path, None)
                buzones = list(self._buzones)
            if previo is not None and previo.quality != "BAD":
                self._repartir(replace(previo, quality="BAD"), buzones)
            return
        d = json.loads(carga)
        if not self.vivo or d["a"] != self._arranque:
            return                               # retenida de otro arranque, o todavía sin latido
        s = Signal(path, d["v"], d["ts"], d["ts_rx"], d["q"], d["u"], d["plc"])
        with self._lock:
            previo = self._ultimo.get(path)
            self._ultimo[path] = s
            self._plc_id.setdefault(estacion_de(path), s.plc_id)
            self.ingestados += 1
            cambia = previo is None or type(previo.value) is not type(s.value) \
                or (previo.value, previo.quality, previo.unit) != (s.value, s.quality, s.unit)
            self.cambios += cambia
            buzones = list(self._buzones)
        if cambia:
            self._repartir(s, buzones)

    def _todo_malo(self, motivo: str) -> None:
        with self._lock:
            self.vivo = False
            nuevas = [replace(s, quality="BAD") for s in self._ultimo.values() if s.quality != "BAD"]
            self._ultimo.update({s.path: s for s in nuevas})
            buzones = list(self._buzones)
        log.warning("bus: %s: %d señales pasan a calidad mala", motivo, len(nuevas))
        for s in nuevas:
            self._repartir(s, buzones)

    def _olvidar_todo(self) -> None:
        with self._lock:
            viejas, self._ultimo = self._ultimo, {}
            buzones = list(self._buzones)
        for s in viejas.values():                # los clientes no deben seguir viéndolas como actuales
            if s.quality != "BAD":
                self._repartir(replace(s, quality="BAD"), buzones)

    # --- hilos ---
    def _vigilar(self) -> None:
        while not self._parar.wait(0.25):
            if self.vivo and time.monotonic() - self._latido > self.corte_max_s:
                self._todo_malo(f"sin noticias de la pasarela en {self.corte_max_s:g} s")

    def informar_ya(self) -> None:
        """Publica el estado de la salida: completo para la pasarela y, para el panel de Grafana, solo los números."""
        if not self.con_broker:
            return
        d = {"conectada": True, **self._informe()}
        self.cliente.publish(f"{T_SALIDA}/{self.nombre}", _json(d), qos=1, retain=True)
        if d.get("activa"):
            numeros = {k: v for k, v in (d.get("contadores") or {}).items() if isinstance(v, (int, float))}
            self.cliente.publish(f"pasarela/salud/salida/{self.nombre}", _json({"conectado": True, **numeros}), qos=1)

    def _informar(self) -> None:
        toca, antes = 0.0, None
        while not self._parar.wait(0.25):
            try:
                if not self.con_broker:
                    toca = 0.0
                    continue
                d = self._informe()
                ahora = (d.get("activa"), d.get("error"))    # un cambio de estado se cuenta al momento
                if ahora != antes or time.monotonic() >= toca:
                    self.informar_ya()
                    toca, antes = time.monotonic() + INFORME_S, ahora
            except Exception:
                log.exception("fallo informando a la pasarela")
