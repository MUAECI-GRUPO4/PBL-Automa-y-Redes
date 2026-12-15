"""Base común para escribir una salida nueva sin repetir la fontanería (guía: docs/nueva_salida.md).

Una salida hecha con esta base cumple sola las reglas de docs/contrato_nucleo.md §5 que no dependen del
protocolo, y la pasarela la encuentra sin tocar nada más:

    src/outputs/<nombre>.py   con una clase hija de SalidaBase y una función crear(opciones, base)
    config/pasarela.ini       [salidas] activas = ..., <nombre>     y su sección [salida.<nombre>]

Qué hace la base:
  - start(core) / stop(): buzón ANTES que snapshot (regla 3), hilo propio, baja del buzón y join (regla 8).
  - Bucle de cambios: llama a al_cambiar(lote) con los cambios del núcleo, en lotes. Una excepción se registra y
    se cuenta, y el bucle sigue (regla 7).
  - servidor_tcp(): servidor TCP con un hilo por cliente, límite de clientes, cuenta de clientes conectados
    (O3) y cierre limpio que deja el puerto libre. Sirve para cualquier protocolo sobre TCP.
  - contadores(): los comunes (clientes, peticiones, escrituras_rechazadas, errores, cambios) más los de
    contadores_propios(). La pasarela los publica en /salud.
  - escritura_rechazada(): cuenta y registra un intento de escritura (O1). Cada protocolo responde a su manera.

Qué escribe quien hace la salida (todo opcional menos lo que use su protocolo):
  - al_arrancar(estado)      estado inicial: dict path -> Signal (lo que ya había en el núcleo)
  - al_cambiar(lote)         lista de Signal que han cambiado (valor o calidad)
  - al_parar()               cerrar lo propio del protocolo (el servidor TCP de la base se cierra solo)
  - contadores_propios()     dict con los contadores de su protocolo

Solo biblioteca estándar.
"""
from __future__ import annotations

import logging
import socket
import socketserver
import sys
import threading
from typing import Callable, Dict, List, Optional

log = logging.getLogger("pasarela.salida")


class SalidaBase:
    """OutputConnector con la fontanería hecha. Las hijas fijan `nombre` y escriben los métodos al_*."""

    nombre = "base"                 # nombre de la salida: buzón en health(), logs y [salida.<nombre>]
    modo_buzon = "ultimo"           # "ultimo" (telemetría, por defecto) o "cola" (todos los cambios, en orden)
    prefijo = ""                    # solo las señales cuyo path empieza así ("" = todas)
    escuchar_cambios = True         # False si el protocolo solo responde preguntas con get() (como Modbus)

    def __init__(self, opciones: Optional[dict] = None):
        self.opciones = dict(opciones or {})
        self.log = logging.getLogger(f"pasarela.salida.{self.nombre}")
        self.core = None
        self._buzon = None
        self._hilo: Optional[threading.Thread] = None
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self._servidor: Optional[_ServidorTCP] = None
        self._hilo_servidor: Optional[threading.Thread] = None
        self._socks: set = set()
        self._cont = {"cambios": 0, "peticiones": 0, "escrituras_rechazadas": 0, "errores": 0,
                      "clientes_rechazados": 0}

    # ------------------------------------------------------------------ lo que escribe la hija
    def al_arrancar(self, estado: Dict[str, object]) -> None:
        """Estado inicial: path -> Signal de todo lo que ya estaba en el núcleo."""

    def al_cambiar(self, lote: List[object]) -> None:
        """Cambios del núcleo (valor o calidad). Se llama desde el hilo de la salida, nunca desde la entrada."""

    def al_parar(self) -> None:
        """Cerrar lo propio del protocolo."""

    def contadores_propios(self) -> dict:
        return {}

    # ------------------------------------------------------------------ OutputConnector
    def start(self, core) -> None:
        if self.core is not None:
            raise RuntimeError(f"la salida {self.nombre} ya está arrancada")
        self.core = core
        self._parar.clear()
        if self.escuchar_cambios:           # regla 3: primero el buzón, después el estado inicial
            self._buzon = core.buzon(self.nombre, modo=self.modo_buzon, prefijo=self.prefijo)
        self.al_arrancar(core.snapshot(self.prefijo))
        if self.escuchar_cambios:
            self._hilo = threading.Thread(target=self._bucle, name=f"salida_{self.nombre}", daemon=True)
            self._hilo.start()

    def stop(self) -> None:
        if self.core is None:
            return
        self._parar.set()
        if self._buzon is not None:
            self.core.quitar(self._buzon)   # despierta a sacar() y da de baja el buzón
        if self._hilo:
            self._hilo.join(timeout=5)
        self._cerrar_servidor()
        try:
            self.al_parar()
        except Exception:
            self.log.exception("fallo al parar")
        self.core, self._buzon, self._hilo = None, None, None

    def _bucle(self) -> None:
        while not self._parar.is_set():
            lote = self._buzon.sacar(timeout=1.0)
            if not lote:
                continue
            with self._lock:
                self._cont["cambios"] += len(lote)
            try:
                self.al_cambiar(lote)
            except Exception:               # regla 7: se registra, se cuenta y se sigue
                self.contar("errores")
                self.log.exception("fallo tratando %d cambios", len(lote))

    # ------------------------------------------------------------------ ayudas
    def leer(self, path: str):
        """Último valor de una señal (Signal) o None si no existe. Ya viene en BAD si ha caducado."""
        return self.core.get(path) if self.core else None

    def todas(self, prefijo: str = "") -> Dict[str, object]:
        return self.core.snapshot(prefijo) if self.core else {}

    def contar(self, que: str, n: int = 1) -> None:
        with self._lock:
            self._cont[que] = self._cont.get(que, 0) + n

    def escritura_rechazada(self, detalle: str = "") -> None:
        """O1: un cliente ha intentado escribir. La respuesta de error la da cada protocolo."""
        self.contar("escrituras_rechazadas")
        self.log.warning("escritura rechazada%s", f": {detalle}" if detalle else "")

    def contadores(self) -> dict:
        with self._lock:
            comunes = {"clientes": len(self._socks), **self._cont}
        try:
            propios = self.contadores_propios()
        except Exception as e:
            propios = {"error_contadores": str(e)}
        return {**comunes, **propios}

    # ------------------------------------------------------------------ servidor TCP
    def servidor_tcp(self, atender: Callable[[socket.socket, tuple], None], puerto: int,
                     host: str = "0.0.0.0", max_clientes: int = 8) -> int:
        """Abre un servidor TCP: atender(sock, direccion) se ejecuta en un hilo por cliente y debe volver
        cuando el cliente cierra (o al fallar sock, que stop() cierra). Devuelve el puerto (0 = uno libre)."""
        if self._servidor is not None:
            raise RuntimeError("esta salida ya tiene un servidor TCP")
        salida = self

        class Manejador(socketserver.BaseRequestHandler):
            def handle(self):
                sock = self.request
                with salida._lock:
                    if len(salida._socks) >= max_clientes or salida._parar.is_set():
                        salida._cont["clientes_rechazados"] += 1
                        salida.log.warning("cliente %s rechazado: ya hay %d (máximo)", self.client_address[0],
                                           max_clientes)
                        return
                    salida._socks.add(sock)
                salida.log.info("cliente %s:%d conectado", *self.client_address[:2])
                try:
                    atender(sock, self.client_address)
                except OSError:
                    pass                    # el cliente cortó o stop() cerró el socket
                except Exception:
                    salida.contar("errores")
                    salida.log.exception("fallo atendiendo a %s", self.client_address[0])
                finally:
                    with salida._lock:
                        salida._socks.discard(sock)
                    salida.log.info("cliente %s:%d desconectado", *self.client_address[:2])

        self._servidor = _ServidorTCP((host, puerto), Manejador)
        self._hilo_servidor = threading.Thread(target=self._servidor.serve_forever, kwargs={"poll_interval": 0.2},
                                               name=f"salida_{self.nombre}_tcp", daemon=True)
        self._hilo_servidor.start()
        puerto = self._servidor.server_address[1]
        self.log.info("escuchando en TCP %s:%d", host, puerto)
        return puerto

    def _cerrar_servidor(self) -> None:
        if self._servidor is None:
            return
        self._servidor.shutdown()           # deja de aceptar
        with self._lock:
            socks = list(self._socks)
        for s in socks:                     # corta las conexiones abiertas para que sus hilos terminen
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._servidor.server_close()       # libera el puerto
        if self._hilo_servidor:
            self._hilo_servidor.join(timeout=5)
        self._servidor = self._hilo_servidor = None


class _ServidorTCP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    # En Windows SO_REUSEADDR deja abrir el mismo puerto a dos programas a la vez: solo fuera de Windows
    allow_reuse_address = sys.platform != "win32"


def recibir_exacto(sock: socket.socket, n: int) -> Optional[bytes]:
    """Lee exactamente n bytes de un flujo TCP, o None si el cliente cierra antes. TCP no respeta los límites
    de los mensajes: un recv() puede traer medio mensaje o varios; por eso cada protocolo necesita delimitarlos."""
    datos = bytearray()
    while len(datos) < n:
        trozo = sock.recv(n - len(datos))
        if not trozo:
            return None
        datos += trozo
    return bytes(datos)
