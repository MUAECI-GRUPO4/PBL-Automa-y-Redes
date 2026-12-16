"""Salida TCP con protocolo propio (tarea 2.8): un cliente pide una señal por su nombre y la pasarela responde.

Protocolo completo en docs/salida_tcp.md. Resumen:

    trama = longitud (u32, big-endian) + JSON en UTF-8        (la misma delimitación que el PBL 1)

    petición:  {"id": 7, "op": "get", "path": "cplab/out/db8/dbb0"}
    respuesta: {"id": 7, "ok": true, "path": "cplab/out/db8/dbb0", "v": 21, "t": "i", "unit": "",
                "ts": 1796816316123, "ts_rx": 1796816316131, "quality": "good"}
    error:     {"id": 7, "ok": false, "error": "NOT_FOUND", "msg": "..."}

    op: get (una señal), list (paths con un prefijo), ping (comprobar el enlace).

Modelo de lectura (docs/contrato_nucleo.md §5.2): como Modbus, pregunta al núcleo con get() / snapshot() en el
momento de la petición. El buzón no sirve aquí: solo recibe los cambios de valor, así que una señal que llega
siempre igual tendría ts y ts_rx atrasados en una copia propia.

Reglas del contrato que cumple: solo lectura (cualquier op de escritura -> READ_ONLY), la calidad viaja en el
campo "quality" (un BAD nunca se presenta como bueno), un hilo por cliente y ninguna excepción escapa de un hilo:
se registra, se cuenta y se cierra solo esa conexión.

Solo biblioteca estándar.
"""
from __future__ import annotations

import json
import logging
import socket
import struct
import threading
import time
from typing import Mapping, Optional

log = logging.getLogger("salida_tcp")

CABECERA = struct.Struct(">I")      # u32 big-endian: longitud del JSON que viene detrás
MAX_TRAMA = 64 * 1024               # una petición nunca necesita más; si llega más, el cliente no habla nuestro protocolo
OPS_ESCRITURA = ("set", "write", "put")


class ConexionCerrada(Exception):
    """El cliente cerró la conexión (recv devolvió b"")."""


TICK_S = 0.5                        # cada cuánto se despiertan accept() y recv() para ver si hay que parar


def recibir_exacto(sock: socket.socket, n: int, parar: threading.Event, limite: float) -> bytes:
    """Lee exactamente n bytes. TCP es un flujo: un recv puede traer menos de lo pedido.

    El socket tiene un timeout corto (TICK_S): así el hilo comprueba `parar` aunque el cliente no envíe nada
    (en Windows, cerrar el socket desde otro hilo no despierta a un recv bloqueado). `limite` es el instante
    (time.monotonic) a partir del cual el cliente se da por inactivo.
    """
    datos = bytearray()
    while len(datos) < n:
        try:
            trozo = sock.recv(n - len(datos))
        except socket.timeout:
            if parar.is_set():
                raise ConexionCerrada()
            if time.monotonic() > limite:
                raise
            continue
        if not trozo:
            raise ConexionCerrada()
        datos += trozo
    return bytes(datos)


def leer_trama(sock: socket.socket, parar: threading.Event, timeout_s: float) -> bytes:
    """Lee una trama completa y devuelve su contenido (sin la cabecera)."""
    limite = time.monotonic() + timeout_s
    (longitud,) = CABECERA.unpack(recibir_exacto(sock, CABECERA.size, parar, limite))
    if longitud > MAX_TRAMA:
        raise ValueError(f"trama de {longitud} bytes, máximo {MAX_TRAMA}")
    return recibir_exacto(sock, longitud, parar, limite)


def enviar_trama(sock: socket.socket, mensaje: dict) -> None:
    datos = json.dumps(mensaje, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    sock.sendall(CABECERA.pack(len(datos)) + datos)


def tipo_de(valor) -> str:
    """Letra del tipo, la misma que usa la salida MQTT: b (bool), i (int), f (float)."""
    if isinstance(valor, bool):         # antes que int: en Python bool es subclase de int
        return "b"
    if isinstance(valor, int):
        return "i"
    return "f"


def respuesta_senal(id_peticion, s) -> dict:
    """Traduce un Signal del núcleo a la respuesta del protocolo (sin modificar el Signal)."""
    return {"id": id_peticion, "ok": True, "path": s.path, "v": s.value, "t": tipo_de(s.value),
            "unit": s.unit, "ts": s.ts_origin, "ts_rx": s.ts_rx, "quality": s.quality.lower()}


def error(id_peticion, codigo: str, msg: str) -> dict:
    return {"id": id_peticion, "ok": False, "error": codigo, "msg": msg}


class SalidaTcp:
    """Servidor TCP de solo lectura. start(core) abre el puerto; stop() lo cierra todo."""

    def __init__(self, conf: Optional[Mapping[str, str]] = None) -> None:
        conf = conf or {}
        self.host = conf.get("bind", "0.0.0.0")
        self.puerto = int(conf.get("port", "5050"))
        self.max_clientes = int(conf.get("max_clients", "8"))
        self.timeout_s = float(conf.get("idle_timeout_s", "60"))
        self._core = None
        self._servidor: Optional[socket.socket] = None
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self._clientes: dict[socket.socket, threading.Thread] = {}
        self._hilo_aceptar: Optional[threading.Thread] = None
        # contadores para health()
        self.conexiones = 0
        self.rechazadas = 0
        self.peticiones = 0
        self.errores = 0

    # ------------------------------------------------------------------ arranque y parada
    def start(self, core) -> None:
        self._core = core
        self._parar.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.puerto))
        srv.listen()
        srv.settimeout(TICK_S)          # accept() se despierta cada TICK_S para ver si hay que parar
        self.puerto = srv.getsockname()[1]   # por si se pidió el puerto 0 (uno libre, en las pruebas)
        self._servidor = srv
        self._hilo_aceptar = threading.Thread(target=self._aceptar, name="salida-tcp", daemon=True)
        self._hilo_aceptar.start()
        log.info("salida TCP escuchando en %s:%d", self.host, self.puerto)

    def stop(self) -> None:
        self._parar.set()
        if self._hilo_aceptar:
            self._hilo_aceptar.join(timeout=5)
        if self._servidor:
            self._servidor.close()
        with self._lock:
            clientes = list(self._clientes.items())
        for _, hilo in clientes:        # cada hilo ve _parar en menos de TICK_S y cierra su socket
            hilo.join(timeout=5)
        log.info("salida TCP parada")

    def health(self) -> dict:
        with self._lock:
            return {"puerto": self.puerto, "clientes": len(self._clientes), "conexiones": self.conexiones,
                    "rechazadas": self.rechazadas, "peticiones": self.peticiones, "errores": self.errores}

    # ------------------------------------------------------------------ hilos
    def _aceptar(self) -> None:
        while not self._parar.is_set():
            try:
                sock, direccion = self._servidor.accept()
            except socket.timeout:
                continue
            except OSError:
                if not self._parar.is_set():
                    log.exception("fallo en accept()")
                break
            with self._lock:
                lleno = len(self._clientes) >= self.max_clientes
                if lleno:
                    self.rechazadas += 1
                else:
                    self.conexiones += 1
            if lleno:
                self._rechazar(sock, direccion)
                continue
            sock.settimeout(TICK_S)
            hilo = threading.Thread(target=self._atender, args=(sock, direccion),
                                    name=f"salida-tcp-{direccion[0]}:{direccion[1]}", daemon=True)
            with self._lock:
                self._clientes[sock] = hilo
            hilo.start()

    def _rechazar(self, sock: socket.socket, direccion) -> None:
        log.warning("cliente %s rechazado: ya hay %d conectados", direccion, self.max_clientes)
        try:
            enviar_trama(sock, error(None, "BUSY", f"máximo {self.max_clientes} clientes"))
        except OSError:
            pass
        sock.close()

    def _atender(self, sock: socket.socket, direccion) -> None:
        log.info("cliente conectado: %s", direccion)
        try:
            while not self._parar.is_set():
                trama = leer_trama(sock, self._parar, self.timeout_s)
                enviar_trama(sock, self._responder(trama))
        except ConexionCerrada:
            log.info("cliente desconectado: %s", direccion)
        except socket.timeout:
            log.info("cliente %s sin peticiones en %.0f s: se cierra", direccion, self.timeout_s)
        except ValueError as e:         # trama demasiado grande: no se puede seguir leyendo el flujo
            self._contar_error()
            log.warning("cliente %s: %s; se cierra", direccion, e)
        except OSError as e:
            if not self._parar.is_set():
                self._contar_error()
                log.warning("cliente %s: error de red: %s", direccion, e)
        except Exception:               # nunca dejar escapar una excepción del hilo (contrato §5.7)
            self._contar_error()
            log.exception("cliente %s: error inesperado", direccion)
        finally:
            sock.close()
            with self._lock:
                self._clientes.pop(sock, None)

    def _contar_error(self) -> None:
        with self._lock:
            self.errores += 1

    # ------------------------------------------------------------------ protocolo
    def _responder(self, trama: bytes) -> dict:
        """Una petición -> una respuesta. Los errores de la petición no cierran la conexión."""
        with self._lock:
            self.peticiones += 1
        try:
            peticion = json.loads(trama.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            self._contar_error()
            return error(None, "BAD_REQUEST", f"JSON no válido: {e}")
        if not isinstance(peticion, dict):
            self._contar_error()
            return error(None, "BAD_REQUEST", "la petición debe ser un objeto JSON")

        id_peticion = peticion.get("id")
        op = peticion.get("op")
        if op == "get":
            path = peticion.get("path")
            if not isinstance(path, str) or not path:
                return error(id_peticion, "BAD_REQUEST", "falta 'path'")
            s = self._core.get(path)
            if s is None:
                return error(id_peticion, "NOT_FOUND", f"no hay ninguna señal '{path}'")
            return respuesta_senal(id_peticion, s)
        if op == "list":
            prefijo = peticion.get("prefix", "")
            if not isinstance(prefijo, str):
                return error(id_peticion, "BAD_REQUEST", "'prefix' debe ser texto")
            return {"id": id_peticion, "ok": True, "paths": sorted(self._core.snapshot(prefijo))}
        if op == "ping":
            return {"id": id_peticion, "ok": True}
        if op in OPS_ESCRITURA:
            return error(id_peticion, "READ_ONLY", "la pasarela es de solo lectura (O1)")
        return error(id_peticion, "UNKNOWN_OP", f"operación desconocida: {op!r} (hay get, list, ping)")
