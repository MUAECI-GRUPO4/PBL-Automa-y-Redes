"""Salida MQTT de la pasarela (tarea 2.6). Cumple OutputConnector de docs/contratos.md: start(core) y stop().

Qué publica (QoS 1):
  - <path de la señal>          un JSON por señal SOLO cuando cambia (valor o calidad), retenido: quien se
                                conecte más tarde recibe del broker el último valor de cada señal.
                                {"v": valor, "t": "b"|"i"|"f", "ts": ts_origin, "ts_rx": ts_rx, "q": "good"|"bad"}
                                Al arrancar se publica una vez el estado completo (snapshot) y después se
                                recibe cada cambio con core.subscribe(). Un PLC caído no se detecta por
                                silencio: el núcleo pasa sus señales a BAD (y eso es un cambio que se publica)
                                y lo indica en salud y alarmas.
  - pasarela/salud/plc/<estacion>        contadores del PLC (de core.health()), retenido
  - pasarela/salud/recepcion/<estacion>  intervalo y máximo de cada señal, retenido
  - pasarela/alarma/<estacion>           alarmas activas (lista vacía si no hay), retenido
  - pasarela/salud/salida/mqtt           contadores de esta salida, retenido
  - pasarela/estado                      "online" al conectar; "offline" al parar o, si se corta sin
                                         avisar, el broker lo publica (Last Will). Retenido.

Si el broker no está, paho guarda en memoria hasta cola_max mensajes y los envía al volver. Los que no
caben se cuentan en descartados: nada se pierde sin quedar contado (I2). Solo lee del núcleo (O1).
El formato de health() es el del núcleo (src/core/nucleo.py, docs/contrato_nucleo.md).
"""
from __future__ import annotations

import json
import logging
import threading

import paho.mqtt.client as mqtt

log = logging.getLogger("pasarela.salida.mqtt")

TOPIC_ESTADO = "pasarela/estado"


def tipo_de(valor) -> str:
    if isinstance(valor, bool):  # antes que int: en Python True también es int
        return "b"
    if isinstance(valor, int):
        return "i"
    if isinstance(valor, float):
        return "f"
    raise TypeError(f"tipo de valor no admitido: {type(valor).__name__}")


def carga_senal(s) -> str:
    """JSON de una señal. ValueError o TypeError si el valor no se puede enviar (NaN, infinito, otro tipo)."""
    datos = {"v": s.value, "t": tipo_de(s.value), "ts": s.ts_origin, "ts_rx": s.ts_rx, "q": s.quality.lower()}
    return json.dumps(datos, separators=(",", ":"), allow_nan=False)


def topic_valido(topic: str) -> bool:
    """Un topic de publicación no puede estar vacío, llevar comodines (+ #), NUL ni empezar por $."""
    return bool(topic) and not topic.startswith("$") and not any(c in topic for c in "+#\0") \
        and len(topic.encode()) <= 65535


class SalidaMqtt:
    def __init__(self, host: str = "127.0.0.1", puerto: int = 1883, usuario: str = "pasarela", clave: str = "",
                 id_cliente: str = "pasarela", periodo_salud_s: float = 5.0,
                 cola_max: int = 50000, senales: set[str] | None = None, cliente=None):
        self.host, self.puerto = host, puerto
        self.periodo_salud_s = periodo_salud_s
        self._lock_pub = threading.Lock()    # ordena el estado inicial y los cambios
        self._ts_publicado: dict[str, int] = {}   # path -> ts_rx de lo último publicado
        self._activa = False
        self._suscripcion = None
        self.senales = senales  # None: todas las del núcleo
        self._lock = threading.Lock()
        self.conectado = False
        self.enviados = 0       # aceptados por paho (en la red o en su cola)
        self.confirmados = 0    # el broker devolvió PUBACK
        self.descartados = 0    # cola llena: perdidos, pero contados
        self.rechazados = 0     # topic o valor no válidos
        self._avisados: set[str] = set()
        self._ultima_info = None
        self._core = None
        self._hilo: threading.Thread | None = None
        self._parar = threading.Event()
        if cliente is None:
            cliente = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=id_cliente,
                                  protocol=mqtt.MQTTv311, clean_session=True)
            cliente.username_pw_set(usuario, clave)
            cliente.will_set(TOPIC_ESTADO, "offline", qos=1, retain=True)
            cliente.max_queued_messages_set(cola_max)
            cliente.reconnect_delay_set(min_delay=1, max_delay=10)
        self.cliente = cliente
        self.cliente.on_connect = self._al_conectar
        self.cliente.on_disconnect = self._al_desconectar
        self.cliente.on_publish = self._al_confirmar

    # --- OutputConnector ---
    def start(self, core) -> None:
        self._core = core
        self._parar.clear()
        self.cliente.connect_async(self.host, self.puerto, keepalive=30)
        self.cliente.loop_start()
        self._activa = True
        # Primero suscribirse y luego el estado completo: así no se pierde ningún cambio, y _publica_senal
        # descarta lo que sea más viejo que lo ya publicado.
        self._suscripcion = core.subscribe(self._al_cambio)
        self.publicar_senales()
        self._hilo = threading.Thread(target=self._bucle, name="salida_mqtt", daemon=True)
        self._hilo.start()

    def stop(self) -> None:
        self._activa = False
        if self._suscripcion is not None and hasattr(self._core, "quitar"):
            self._core.quitar(self._suscripcion)   # el núcleo real permite darse de baja
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=5)
        if self.conectado:
            self._publica(TOPIC_ESTADO, "offline", retener=True)
            self._ultima_info.wait_for_publish(timeout=3)
        self.cliente.disconnect()
        self.cliente.loop_stop()

    # --- publicación ---
    def _bucle(self) -> None:
        """Solo la salud, cada periodo_salud_s. Las señales salen por _al_cambio."""
        while not self._parar.wait(self.periodo_salud_s):
            try:
                self.publicar_salud()
            except Exception:  # un fallo de un ciclo no debe parar la salida
                log.exception("fallo publicando la salud")

    def _al_cambio(self, s) -> None:
        """Callback de core.subscribe(). paho no bloquea (encola), así que es rápido en cualquier núcleo."""
        if not self._activa:
            return
        try:
            self._publica_senal(s)
        except Exception:
            log.exception("fallo publicando %s", getattr(s, "path", s))

    def publicar_senales(self) -> None:
        """Estado completo: al arrancar (o a mano). Lo normal después son solo los cambios."""
        for s in self._core.snapshot().values():
            self._publica_senal(s)

    def _publica_senal(self, s) -> None:
        path = s.path
        if self.senales is not None and path not in self.senales:
            return
        try:
            carga = carga_senal(s)
        except (TypeError, ValueError) as e:
            self._rechaza(path, f"valor no válido: {e}")
            return
        with self._lock_pub:
            if s.ts_rx < self._ts_publicado.get(path, s.ts_rx):
                return  # ya se publicó un dato más nuevo de esta señal
            self._ts_publicado[path] = s.ts_rx
            self._publica(path, carga, retener=True)

    def publicar_salud(self) -> None:
        salud = self._core.health()
        estaciones = salud.get("plc", {})
        for estacion, datos in estaciones.items():
            self._publica(f"pasarela/salud/plc/{estacion}", json.dumps(datos), retener=True)
        por_estacion: dict[str, dict] = {e: {} for e in estaciones}
        for path, datos in salud.get("recepcion", {}).items():
            partes = path.split("/", 2)
            if len(partes) == 3:
                por_estacion.setdefault(partes[1], {})[partes[2]] = datos
        for estacion, datos in por_estacion.items():
            self._publica(f"pasarela/salud/recepcion/{estacion}", json.dumps(datos), retener=True)
        alarmas: dict[str, list] = {e: [] for e in estaciones}
        for a in salud.get("alarmas", []):
            alarmas.setdefault(a["estacion"], []).append({"senal": a["senal"], "tipo": a["tipo"]})
        for estacion, activas in alarmas.items():
            self._publica(f"pasarela/alarma/{estacion}", json.dumps({"activas": activas}), retener=True)
        self._publica("pasarela/salud/salida/mqtt", json.dumps(self.contadores()), retener=True)

    def contadores(self) -> dict:
        with self._lock:
            return {"conectado": self.conectado, "enviados": self.enviados, "confirmados": self.confirmados,
                    "pendientes": self.enviados - self.confirmados, "descartados": self.descartados,
                    "rechazados": self.rechazados}

    def _publica(self, topic: str, carga: str, retener: bool = False) -> None:
        if not topic_valido(topic):
            self._rechaza(topic, "topic no válido")
            return
        info = self.cliente.publish(topic, carga, qos=1, retain=retener)
        self._ultima_info = info
        with self._lock:
            if info.rc == mqtt.MQTT_ERR_QUEUE_SIZE:
                self.descartados += 1
            else:  # MQTT_ERR_SUCCESS o MQTT_ERR_NO_CONN: paho lo guarda y lo envía al reconectar
                self.enviados += 1

    def _rechaza(self, que: str, motivo: str) -> None:
        with self._lock:
            self.rechazados += 1
            nuevo = que not in self._avisados
            self._avisados.add(que)
        if nuevo:  # se avisa una vez por topic, no en cada ciclo
            log.warning("no se publica %r: %s", que, motivo)

    # --- avisos de paho (hilo de red) ---
    def _al_conectar(self, cliente, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.error("el broker rechaza la conexión: %s", reason_code)
            return
        with self._lock:
            self.conectado = True
        log.info("conectado a %s:%s", self.host, self.puerto)
        self._publica(TOPIC_ESTADO, "online", retener=True)

    def _al_desconectar(self, cliente, userdata, flags, reason_code, properties=None) -> None:
        with self._lock:
            self.conectado = False
        if not self._parar.is_set():
            log.warning("desconectado del broker (%s): se guarda en cola y se reintenta", reason_code)

    def _al_confirmar(self, cliente, userdata, mid, reason_code=None, properties=None) -> None:
        with self._lock:
            self.confirmados += 1
