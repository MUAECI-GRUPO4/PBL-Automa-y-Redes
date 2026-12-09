"""Núcleo remoto: implementa la parte de lectura de `Core` a partir del broker MQTT.

PROVISIONAL. Sirve para que las salidas que corren en su propio contenedor reciban
las señales sin importar el núcleo. El formato del bus todavía no está en
`docs/contratos.md`; cuando el grupo lo acuerde, este fichero se ajusta y pasa a
`src/core/`. Formato que se supone mientras tanto (ver `docs/salida_opcua.md`):

- Un mensaje retenido por señal en `<prefijo>/<path>`, con el `Signal` en JSON y
  exactamente los campos del contrato: path, value, ts_origin, ts_rx, quality,
  unit, plc_id.
- Opcional: un tema de estado del publicador (`online` / `offline`, con Last Will).

La calidad la sigue decidiendo el núcleo: si se pierde el broker o el publicador
avisa de que está `offline`, este núcleo pasa todas las señales a `BAD` y avisa a
las salidas suscritas. Las salidas solo copian la calidad que reciben.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import threading
from dataclasses import dataclass
from typing import Callable, Mapping

import paho.mqtt.client as mqtt

log = logging.getLogger("nucleo_mqtt")

CALIDADES = ("GOOD", "BAD")


@dataclass(frozen=True)
class Signal:
    """Copia del `Signal` de `docs/contratos.md` §1, hasta que el núcleo publique el suyo."""
    path: str
    value: bool | int | float
    ts_origin: int
    ts_rx: int
    quality: str
    unit: str
    plc_id: int


class MensajeInvalido(ValueError):
    pass


def _entero(d: dict, campo: str) -> int:
    v = d.get(campo)
    if isinstance(v, bool) or not isinstance(v, int):
        raise MensajeInvalido(f"'{campo}' debe ser entero")
    return v


def signal_desde_json(payload: bytes) -> Signal:
    """Valida un mensaje del bus y devuelve el `Signal`. Lanza `MensajeInvalido`."""
    try:
        d = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as e:
        raise MensajeInvalido(f"JSON no válido: {e}") from None
    if not isinstance(d, dict):
        raise MensajeInvalido("se esperaba un objeto JSON")
    path = d.get("path")
    if not isinstance(path, str) or not path or any(not p for p in path.split("/")):
        raise MensajeInvalido("'path' vacío o mal formado")
    value = d.get("value")
    if not isinstance(value, (bool, int, float)):
        raise MensajeInvalido("'value' debe ser bool, int o float")
    quality = d.get("quality")
    if quality not in CALIDADES:
        raise MensajeInvalido(f"'quality' debe ser GOOD o BAD, no {quality!r}")
    unit = d.get("unit", "")
    if not isinstance(unit, str):
        raise MensajeInvalido("'unit' debe ser texto")
    return Signal(path=path, value=value, ts_origin=_entero(d, "ts_origin"),
                  ts_rx=_entero(d, "ts_rx"), quality=quality, unit=unit,
                  plc_id=_entero(d, "plc_id"))


def signal_a_json(s: Signal) -> bytes:
    return json.dumps(dataclasses.asdict(s), separators=(",", ":")).encode()


class NucleoMqtt:
    """`Core` de solo lectura alimentado por el broker (subscribe, snapshot, health)."""

    def __init__(self, conf: Mapping[str, str] | None = None) -> None:
        conf = dict(conf or {})
        self.host = conf.get("host", "localhost")
        self.port = int(conf.get("port", "1883"))
        self.prefijo = conf.get("prefijo", "pasarela/senal").rstrip("/")
        self.tema_estado = conf.get("tema_estado", "pasarela/estado/adquisicion").strip()
        self.client_id = conf.get("client_id", "")
        self._usuario = conf.get("usuario", "")
        self._clave = conf.get("clave", "")

        self._lock = threading.Lock()
        self._senales: dict[str, Signal] = {}
        self._suscriptores: list[Callable[[Signal], None]] = []
        self._bus_conectado = False
        self._origen_online: bool | None = None  # None: no hay tema de estado o aún no se sabe
        self._cont = {"recibidos": 0, "rechazados": 0, "desconexiones": 0, "errores_suscriptor": 0}

        self._cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id)
        if self._usuario:
            self._cli.username_pw_set(self._usuario, self._clave)
        self._cli.reconnect_delay_set(min_delay=1, max_delay=10)
        self._cli.on_connect = self._al_conectar
        self._cli.on_disconnect = self._al_desconectar
        self._cli.on_message = self._al_mensaje

    # --- ciclo de vida -------------------------------------------------------
    def start(self) -> None:
        log.info("conectando a mqtt://%s:%d, señales en %s/#", self.host, self.port, self.prefijo)
        self._cli.connect_async(self.host, self.port, keepalive=10)
        self._cli.loop_start()

    def stop(self) -> None:
        self._cli.disconnect()
        self._cli.loop_stop()

    # --- interfaz Core (docs/contratos.md §2) --------------------------------
    def ingest(self, s: Signal) -> None:
        raise NotImplementedError("el núcleo remoto es de solo lectura: la adquisición publica en el broker")

    def subscribe(self, cb: Callable[[Signal], None]) -> None:
        with self._lock:
            self._suscriptores.append(cb)

    def snapshot(self) -> dict[str, Signal]:
        with self._lock:
            return dict(self._senales)

    def health(self) -> dict:
        with self._lock:
            return {"bus_conectado": self._bus_conectado, "origen_online": self._origen_online,
                    "senales": len(self._senales), **self._cont}

    # --- callbacks de paho (hilo de red de paho) -----------------------------
    def _al_conectar(self, cli, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            log.warning("el broker rechaza la conexión: %s", reason_code)
            return
        with self._lock:
            self._bus_conectado = True
        temas = [(f"{self.prefijo}/#", 0)]
        if self.tema_estado:
            temas.append((self.tema_estado, 0))
        cli.subscribe(temas)
        log.info("conectado al broker; los mensajes retenidos traen el estado actual")

    def _al_desconectar(self, _cli, _userdata, _flags, reason_code, _props) -> None:
        with self._lock:
            estaba = self._bus_conectado
            self._bus_conectado = False
            if estaba:
                self._cont["desconexiones"] += 1
        if estaba:
            log.warning("broker perdido (%s): todas las señales pasan a BAD", reason_code)
            self._todas_a_bad()

    def _al_mensaje(self, _cli, _userdata, msg) -> None:
        if self.tema_estado and msg.topic == self.tema_estado:
            self._estado_origen(msg.payload)
            return
        try:
            s = signal_desde_json(msg.payload)
            if msg.topic != f"{self.prefijo}/{s.path}":
                raise MensajeInvalido(f"el tema no coincide con path '{s.path}'")
        except MensajeInvalido as e:
            with self._lock:
                self._cont["rechazados"] += 1
            log.warning("mensaje rechazado en %s: %s", msg.topic, e)
            return
        with self._lock:
            self._cont["recibidos"] += 1
            if self._origen_online is False and s.quality != "BAD":
                s = dataclasses.replace(s, quality="BAD")
        self._publicar(s)

    # --- interno -------------------------------------------------------------
    def _estado_origen(self, payload: bytes) -> None:
        texto = payload.decode(errors="replace").strip().lower()
        online = texto == "online"
        with self._lock:
            antes = self._origen_online
            self._origen_online = online
        if antes is not online:
            log.info("el publicador de señales está %s", texto or "(vacío)")
        if not online:
            self._todas_a_bad()

    def _todas_a_bad(self) -> None:
        with self._lock:
            malas = [dataclasses.replace(s, quality="BAD")
                     for s in self._senales.values() if s.quality != "BAD"]
        for s in malas:
            self._publicar(s)

    def _publicar(self, s: Signal) -> None:
        with self._lock:
            self._senales[s.path] = s
            subs = list(self._suscriptores)
        for cb in subs:
            try:
                cb(s)
            except Exception:  # un suscriptor roto no debe tumbar a los demás
                with self._lock:
                    self._cont["errores_suscriptor"] += 1
                log.exception("error en un suscriptor con %s", s.path)
