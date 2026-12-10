#!/usr/bin/env python3
"""Alimentador de InfluxDB (tarea 2.9). Lee de Mosquitto y escribe en InfluxDB con el esquema de
docs/esquema_influxdb.md. Es un programa propio que consume una salida de la pasarela (I1, sin Telegraf).

Uso: python3 alimentador.py [--env ../../deploy/alimentador/.env]

- MQTT con sesión persistente y QoS 1: si el alimentador se cae, Mosquitto le guarda los mensajes.
- Escribe por lotes (I3): cada segundo, como mucho lote_max líneas por petición.
- Si InfluxDB no responde, guarda en memoria hasta cola_max líneas y reintenta con espera creciente (I2).
  Lo que no cabe se cuenta en perdidos. Pendiente (C7): guardarlo en disco para sobrevivir a un reinicio.
- 400/422 (dato malo): InfluxDB ya ha guardado el resto del lote; no se reintenta, se registra y se cuenta.
- Una señal que llega con calidad mala y la misma marca que el último punto escrito no se escribe: es el
  último valor bueno repetido por el núcleo y lo machacaría. El hueco y la alarma ya lo muestran (esquema, 5 y 7).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

log = logging.getLogger("pasarela.alimentador")

CAMPO_VALOR = {"b": "valor_b", "i": "valor_i", "f": "valor_f"}


def ahora_ms() -> int:
    return time.time_ns() // 1_000_000


# --- line protocol ---
def _escapa(texto: str, especiales: str) -> str:
    texto = texto.replace("\\", "\\\\")
    for c in especiales:
        texto = texto.replace(c, "\\" + c)
    return texto


def _campo(valor) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, int):
        return f"{valor}i"
    if isinstance(valor, float):
        return repr(valor)
    if isinstance(valor, str):
        return '"' + valor.replace("\\", "\\\\").replace('"', '\\"') + '"'
    raise TypeError(f"tipo de campo no admitido: {type(valor).__name__}")


def linea(medida: str, tags: dict, campos: dict, ts_ms: int) -> str:
    """Una línea de line protocol. Las tags van ordenadas por nombre (lo recomienda InfluxDB)."""
    if not campos:
        raise ValueError("un punto necesita al menos un campo")
    t = "".join(f",{_escapa(k, ',= ')}={_escapa(str(v), ',= ')}" for k, v in sorted(tags.items()))
    c = ",".join(f"{_escapa(k, ',= ')}={_campo(v)}" for k, v in campos.items())
    return f"{_escapa(medida, ', ')}{t} {c} {int(ts_ms)}"


# --- de mensaje MQTT a líneas ---
class Traductor:
    """Convierte cada mensaje en líneas. Guarda dos estados: alarmas activas por estación (para escribir
    solo los cambios) y la última marca escrita de cada señal."""

    def __init__(self, planta: str = "cplab"):
        self.planta = planta
        self.alarmas: dict[str, set[tuple[str, str]]] = {}
        self.ultima_ts: dict[str, int] = {}

    def traduce(self, topic: str, carga: bytes | str, ahora: int) -> list[str]:
        partes = topic.split("/")
        if partes[0] == "pasarela":
            return self._salud(partes, json.loads(carga) if partes[1:2] != ["estado"] else None, ahora)
        if len(partes) < 3:
            raise ValueError("el topic de una señal es planta/estacion/senal")
        return self._senal(topic, partes[0], partes[1], "/".join(partes[2:]), json.loads(carga))

    def _senal(self, path, planta, estacion, senal, d) -> list[str]:
        campo = CAMPO_VALOR.get(d.get("t"))
        if campo is None or "v" not in d or "ts" not in d or d.get("q") not in ("good", "bad"):
            raise ValueError("faltan v, t, ts o q, o tienen un valor no válido")
        valor = d["v"]
        if campo == "valor_f":
            valor = float(valor)
        elif campo == "valor_i" and (isinstance(valor, bool) or not isinstance(valor, int)):
            raise ValueError("t=i y el valor no es entero")
        elif campo == "valor_b" and not isinstance(valor, bool):
            raise ValueError("t=b y el valor no es booleano")
        ts, bueno = int(d["ts"]), d["q"] == "good"
        previa = self.ultima_ts.get(path)
        if previa is not None and ts <= previa and not bueno:
            return []  # último valor bueno repetido con calidad mala: no se machaca
        if previa is not None and ts < previa:
            raise ValueError(f"marca anterior a la última escrita ({ts} < {previa})")
        self.ultima_ts[path] = ts
        campos = {campo: valor, "calidad": 1 if bueno else 0}
        if "ts_rx" in d:
            campos["ts_rx"] = int(d["ts_rx"])
        return [linea("senal", {"planta": planta, "estacion": estacion, "senal": senal}, campos, ts)]

    def _salud(self, partes, d, ahora) -> list[str]:
        tipo = "/".join(partes[1:3])
        if partes[1] == "estado":
            return []  # online/offline: lo usa quien mire el broker, no se guarda
        if tipo == "salud/plc" and len(partes) == 4:
            campos = {k: v for k, v in d.items() if k != "plc_id"}
            return [linea("plc", {"planta": self.planta, "estacion": partes[3]}, campos, ahora)]
        if tipo == "salud/recepcion" and len(partes) == 4:
            return [linea("recepcion", {"planta": self.planta, "estacion": partes[3], "senal": s}, c, ahora)
                    for s, c in d.items()]
        if tipo == "salud/salida" and len(partes) == 4:
            return [linea("salida", {"protocolo": partes[3]}, d, ahora)]
        if partes[1] == "alarma" and len(partes) == 3:
            return self._alarmas(partes[2], {(a["senal"], a["tipo"]) for a in d["activas"]}, ahora)
        raise ValueError(f"topic de salud desconocido: {'/'.join(partes)}")

    def _alarmas(self, estacion, activas, ahora) -> list[str]:
        """Solo los cambios: activa=true al aparecer, activa=false al desaparecer."""
        antes = self.alarmas.get(estacion, set())
        self.alarmas[estacion] = activas
        lineas = []
        for senal, tipo in sorted(activas - antes):
            lineas.append(linea("alarma", {"planta": self.planta, "estacion": estacion, "senal": senal,
                                           "tipo": tipo}, {"activa": True}, ahora))
        for senal, tipo in sorted(antes - activas):
            lineas.append(linea("alarma", {"planta": self.planta, "estacion": estacion, "senal": senal,
                                           "tipo": tipo}, {"activa": False}, ahora))
        return lineas


# --- envío a InfluxDB ---
class ErrorDato(Exception):
    """InfluxDB rechaza el contenido (400/422): reintentar no sirve."""


def escritor_http(url: str, org: str, bucket: str, token: str, timeout: float = 10.0):
    destino = f"{url.rstrip('/')}/api/v2/write?" + urllib.parse.urlencode(
        {"org": org, "bucket": bucket, "precision": "ms"})

    def escribe(lineas: list[str]) -> None:
        peticion = urllib.request.Request(destino, data="\n".join(lineas).encode(), method="POST", headers={
            "Authorization": f"Token {token}", "Content-Type": "text/plain; charset=utf-8",
            "Accept": "application/json"})
        try:
            with urllib.request.urlopen(peticion, timeout=timeout) as r:
                if r.status != 204:
                    raise ConnectionError(f"respuesta inesperada {r.status}")
        except urllib.error.HTTPError as e:
            cuerpo = e.read().decode(errors="replace")[:300]
            if e.code in (400, 422):
                raise ErrorDato(f"{e.code}: {cuerpo}") from None
            raise ConnectionError(f"{e.code}: {cuerpo}") from None  # 401, 403, 5xx...: se reintenta
    return escribe


class Alimentador:
    def __init__(self, escribe, traductor: Traductor | None = None, lote_max: int = 5000,
                 cola_max: int = 200_000, periodo_s: float = 1.0, periodo_propio_s: float = 5.0,
                 reloj=ahora_ms):
        self.escribe, self.traductor = escribe, traductor or Traductor()
        self.lote_max, self.cola_max = lote_max, cola_max
        self.periodo_s, self.periodo_propio_s, self.reloj = periodo_s, periodo_propio_s, reloj
        self._cola: deque[str] = deque()
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None
        self._espera_hasta = 0.0
        self._fallos = 0
        self._avisados: set[str] = set()
        self.escritos = self.perdidos = self.rechazados = self.lotes_con_error = 0
        self.latencia_ms: int | None = None

    # paho llama aquí (hilo de red)
    def recibe(self, topic: str, carga) -> None:
        ahora = self.reloj()
        try:
            lineas = self.traductor.traduce(topic, carga, ahora)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self._rechaza(topic, str(e))
            return
        if topic.startswith("pasarela/") is False and lineas:
            self.latencia_ms = ahora - int(lineas[0].rsplit(" ", 1)[1])
        self._encola(lineas)

    def _encola(self, lineas: list[str]) -> None:
        with self._lock:
            caben = max(0, self.cola_max - len(self._cola))
            self._cola.extend(lineas[:caben])
            self.perdidos += len(lineas) - min(caben, len(lineas))

    def _rechaza(self, que: str, motivo: str) -> None:
        with self._lock:
            self.rechazados += 1
            nuevo = que not in self._avisados
            self._avisados.add(que)
        if nuevo:
            log.warning("mensaje no válido en %s: %s", que, motivo)

    def vacia(self) -> None:
        """Envía lo que haya en la cola, en lotes. Si InfluxDB falla, lo deja en la cola y espera."""
        while time.monotonic() >= self._espera_hasta:
            with self._lock:
                lote = [self._cola[i] for i in range(min(self.lote_max, len(self._cola)))]
            if not lote:
                return
            try:
                self.escribe(lote)
            except ErrorDato as e:
                with self._lock:
                    self.lotes_con_error += 1
                log.error("InfluxDB rechaza datos de un lote de %d líneas (el resto se guardó): %s", len(lote), e)
            except (ConnectionError, OSError) as e:
                self._fallos += 1
                espera = min(30, 2 ** (self._fallos - 1))
                self._espera_hasta = time.monotonic() + espera
                log.warning("InfluxDB no disponible (%s): %d líneas en cola, reintento en %d s",
                            e, len(self._cola), espera)
                return
            else:
                with self._lock:
                    self.escritos += len(lote)
                if self._fallos:
                    log.info("InfluxDB vuelve a responder")
                self._fallos = 0
            with self._lock:
                for _ in lote:
                    self._cola.popleft()

    def contadores(self) -> dict:
        with self._lock:
            return {"escritos": self.escritos, "pendientes": len(self._cola), "perdidos": self.perdidos,
                    "rechazados": self.rechazados, "lotes_con_error": self.lotes_con_error,
                    "latencia_ms": self.latencia_ms}

    def anota_propios(self) -> None:
        c = self.contadores()
        campos = {k: v for k, v in c.items() if v is not None}
        self._encola([linea("alimentador", {}, campos, self.reloj())])

    def start(self) -> None:
        self._hilo = threading.Thread(target=self._bucle, name="alimentador", daemon=True)
        self._hilo.start()

    def stop(self) -> None:
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=15)

    def _bucle(self) -> None:
        ultimo_propio = time.monotonic()
        while not self._parar.wait(self.periodo_s):
            if time.monotonic() - ultimo_propio >= self.periodo_propio_s:
                ultimo_propio = time.monotonic()
                self.anota_propios()
            self.vacia()
        self._espera_hasta = 0
        self.vacia()  # último intento al parar


def lee_env(ruta: str) -> dict:
    valores = {}
    with open(ruta, encoding="utf-8") as f:
        for texto in f:
            texto = texto.strip()
            if texto and not texto.startswith("#") and "=" in texto:
                k, _, v = texto.partition("=")
                valores[k.strip()] = v.strip()
    return valores


def main() -> None:
    import paho.mqtt.client as mqtt

    aqui = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(description="Alimentador MQTT -> InfluxDB")
    p.add_argument("--env", default=os.path.join(aqui, "..", "..", "deploy", "alimentador", ".env"))
    p.add_argument("--id", default="alimentador", help="id de cliente MQTT (sesión persistente)")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = lee_env(a.env)
        escribe = escritor_http(cfg["INFLUX_URL"], cfg["INFLUX_ORG"], cfg["INFLUX_BUCKET"], cfg["INFLUX_TOKEN"])
    except (OSError, KeyError) as e:
        raise SystemExit(f"configuración incompleta en {a.env} ({e}). Plantilla: .env.example")

    alimentador = Alimentador(escribe)
    cliente = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=a.id,
                          protocol=mqtt.MQTTv311, clean_session=False)
    cliente.username_pw_set(cfg.get("MQTT_USUARIO", "alimentador"), cfg["MQTT_CLAVE"])
    cliente.reconnect_delay_set(1, 10)

    def al_conectar(c, u, flags, rc, props=None):
        if rc.is_failure:
            log.error("el broker rechaza la conexión: %s", rc)
            return
        log.info("conectado a MQTT (sesión previa: %s)", flags.session_present)
        c.subscribe([("cplab/#", 1), ("pasarela/#", 1)])

    cliente.on_connect = al_conectar
    cliente.on_disconnect = lambda c, u, f, rc, p=None: log.warning("desconectado de MQTT (%s)", rc)
    cliente.on_message = lambda c, u, m: alimentador.recibe(m.topic, m.payload)
    cliente.connect_async(cfg.get("MQTT_HOST", "127.0.0.1"), int(cfg.get("MQTT_PUERTO", 1883)), keepalive=30)
    alimentador.start()
    cliente.loop_start()
    try:
        while True:
            time.sleep(5)
            log.info("alimentador: %s", json.dumps(alimentador.contadores()))
    except KeyboardInterrupt:
        pass
    finally:
        cliente.disconnect()
        cliente.loop_stop()
        alimentador.stop()
        log.info("parado. Contadores finales: %s", json.dumps(alimentador.contadores()))


if __name__ == "__main__":
    main()
