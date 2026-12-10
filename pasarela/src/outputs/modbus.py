"""Salida Modbus TCP de la pasarela (tarea 2.7). Cumple OutputConnector: start(core) y stop().

Servidor Modbus TCP de solo lectura hecho con el Modbus de la práctica 2 (`modbus_tcp.py`, sin librerías de
protocolo). Cada petición se responde con `core.get(path)` en ese momento (docs/contrato_nucleo.md §5, modelo de
lectura de Modbus): no hay copia de los datos ni hilo que la mantenga.

Modbus no tiene nombres: la tabla fija `path` -> dirección está en un CSV (`cargar_mapa()`), y el diagrama del
mapa se genera de ese CSV (tools/modbus/diagrama_mapa.py). Formato completo en docs/salida_modbus.md.

  tipo      dónde                                     lectura
  bool      bit `direccion`                           FC01 (coils) y FC02 (discrete inputs)
  int16     registro `direccion`                      FC03 (holding) y FC04 (input registers)
  int32     registros `direccion` y `direccion+1`     orden de palabras: `orden_palabras`
  float32   registros `direccion` y `direccion+1`     IEEE 754; orden de palabras: `orden_palabras`
  calidad   bit `bit` del registro `estado`           1 = GOOD; 0 = BAD, sin dato o valor que no cabe

Orden de palabras de los valores de 32 bits: "alta_primero" (por defecto; la palabra alta en `direccion`, lo
habitual en Modbus, también llamado ABCD) o "baja_primero" (CDAB). Dentro de cada registro, siempre big-endian.

Excepciones: 01 función no soportada o cualquier escritura (O1); 02 dirección fuera del mapa; 03 cantidad o
longitud no válidas; 04 fallo interno al leer del núcleo. Acepta cualquier unit id.
"""
from __future__ import annotations

import csv
import logging
import socket
import socketserver
import struct
import sys
import threading
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

try:
    from . import modbus_tcp as mb        # como paquete: from outputs.modbus import SalidaModbus
except ImportError:
    import modbus_tcp as mb               # src/outputs en sys.path

log = logging.getLogger("pasarela.salida.modbus")

TIPOS = {"bool": 0, "int16": 1, "int32": 2, "float32": 2}   # tipo -> registros que ocupa
ORDENES = ("alta_primero", "baja_primero")
FC_BITS = (mb.ReadCoils.FUNC, mb.ReadDiscreteInputs.FUNC)


class MapaInvalido(ValueError):
    pass


@dataclass(frozen=True)
class Entrada:
    """Una fila de la tabla: dónde se ve una señal por Modbus."""
    path: str
    tipo: str
    direccion: int
    estado: int
    bit: int

    @property
    def registros(self) -> range:
        return range(self.direccion, self.direccion + TIPOS.get(self.tipo, 0))


def validar_mapa(entradas: Iterable[Entrada]) -> List[Entrada]:
    """Comprueba tipos, rangos y solapes. Lanza MapaInvalido con todos los errores juntos."""
    entradas = list(entradas)
    errores: List[str] = []
    paths: set = set()
    bits: Dict[int, str] = {}
    registros: Dict[int, str] = {}
    calidad: Dict[Tuple[int, int], str] = {}
    for e in entradas:
        if e.path in paths:
            errores.append(f"{e.path}: repetida")
            continue
        paths.add(e.path)
        if e.tipo not in TIPOS:
            errores.append(f"{e.path}: tipo {e.tipo!r} no es {', '.join(TIPOS)}")
            continue
        if not 0 <= e.bit <= 15:
            errores.append(f"{e.path}: bit {e.bit} fuera de 0..15")
        if not 0 <= e.estado <= 0xFFFF:
            errores.append(f"{e.path}: registro de estado {e.estado} fuera de 0..65535")
        if (e.estado, e.bit) in calidad:
            errores.append(f"{e.path}: estado {e.estado} bit {e.bit} ya es de {calidad[(e.estado, e.bit)]}")
        calidad[(e.estado, e.bit)] = e.path
        if e.tipo == "bool":
            if not 0 <= e.direccion <= 0xFFFF:
                errores.append(f"{e.path}: dirección {e.direccion} fuera de 0..65535")
            elif e.direccion in bits:
                errores.append(f"{e.path}: bit {e.direccion} ya es de {bits[e.direccion]}")
            bits[e.direccion] = e.path
        else:
            if e.direccion < 0 or e.registros[-1] > 0xFFFF:
                errores.append(f"{e.path}: registros {e.direccion}..{e.registros[-1]} fuera de 0..65535")
            for r in e.registros:
                if r in registros:
                    errores.append(f"{e.path}: registro {r} ya es de {registros[r]}")
                registros[r] = e.path
    for e in entradas:   # los registros de estado no pueden pisar valores
        duenno = registros.get(e.estado)
        if duenno is not None:
            errores.append(f"{e.path}: registro de estado {e.estado} es un valor de {duenno}")
    if errores:
        raise MapaInvalido("tabla Modbus no válida:\n  " + "\n  ".join(dict.fromkeys(errores)))
    return entradas


def cargar_mapa(ruta: str) -> List[Entrada]:
    """Lee la tabla CSV: path,tipo,direccion,estado,bit. Las líneas vacías o que empiezan por # se ignoran."""
    entradas = []
    with open(ruta, encoding="utf-8", newline="") as f:
        filas = [linea for linea in f if linea.strip() and not linea.lstrip().startswith("#")]
    for n, fila in enumerate(csv.reader(filas), 1):
        campos = [c.strip() for c in fila]
        if campos[:1] == ["path"]:
            continue   # cabecera
        if len(campos) != 5:
            raise MapaInvalido(f"{ruta}: fila {n} con {len(campos)} campos, se esperan 5: {fila}")
        try:
            entradas.append(Entrada(campos[0], campos[1], int(campos[2]), int(campos[3]), int(campos[4])))
        except ValueError:
            raise MapaInvalido(f"{ruta}: fila {n}: dirección, estado y bit deben ser enteros: {fila}") from None
    return validar_mapa(entradas)


def palabras(tipo: str, valor, orden: str = "alta_primero") -> List[int]:
    """Registros de 16 bits de un valor. ValueError si el tipo no encaja o no cabe."""
    es_bool = isinstance(valor, bool)
    if tipo == "float32":
        if es_bool or not isinstance(valor, (int, float)):
            raise ValueError(f"{valor!r} no es un número")
        try:
            regs = list(struct.unpack(">HH", struct.pack(">f", valor)))
        except (OverflowError, struct.error):
            raise ValueError(f"{valor!r} no cabe en float32") from None
    else:
        if isinstance(valor, float) and valor.is_integer():
            valor = int(valor)
        if es_bool or not isinstance(valor, int):
            raise ValueError(f"{valor!r} no es un entero")
        if tipo == "int16":
            if not -0x8000 <= valor <= 0x7FFF:
                raise ValueError(f"{valor} no cabe en int16")
            return [valor & 0xFFFF]
        if not -0x80000000 <= valor <= 0x7FFFFFFF:
            raise ValueError(f"{valor} no cabe en int32")
        valor &= 0xFFFFFFFF
        regs = [valor >> 16, valor & 0xFFFF]
    return regs if orden == "alta_primero" else regs[::-1]


class _Servidor(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    # En Windows SO_REUSEADDR deja que otro programa abra el mismo puerto a la vez: solo fuera de Windows.
    allow_reuse_address = sys.platform != "win32"


class _Cliente(socketserver.BaseRequestHandler):
    """Una conexión: lee ADU (MBAP + PDU) con modbus_tcp y responde hasta que el cliente cierra."""

    def handle(self) -> None:
        salida: SalidaModbus = self.server.salida   # type: ignore[attr-defined]
        sock: socket.socket = self.request
        if not salida._alta(sock):
            return
        try:
            while True:
                cabecera = mb.recv_exact(sock, 7)
                if cabecera is None:
                    return
                transaccion, protocolo, largo, unidad = mb.MBAP.unpack(cabecera)
                if protocolo != 0 or not 2 <= largo <= mb.MAX_PDU + 1:
                    salida._contar("tramas_invalidas")
                    return   # no es Modbus TCP: se cierra la conexión
                pdu = mb.recv_exact(sock, largo - 1)
                if pdu is None:
                    return
                sock.sendall(mb.pack_adu(transaccion, unidad, salida.atender(pdu)))
        except OSError:
            pass   # el cliente cortó o stop() cerró el socket
        except Exception:
            log.exception("error atendiendo a un cliente Modbus")
        finally:
            salida._baja(sock)


class SalidaModbus:
    def __init__(self, mapa, host: str = "0.0.0.0", puerto: int = 502, max_clientes: int = 8,
                 orden_palabras: str = "alta_primero"):
        """`mapa`: ruta del CSV o lista de `Entrada`. Puerto 0 elige uno libre (pruebas)."""
        if orden_palabras not in ORDENES:
            raise ValueError(f"orden_palabras debe ser {' o '.join(ORDENES)}, no {orden_palabras!r}")
        self.mapa = cargar_mapa(mapa) if isinstance(mapa, str) else validar_mapa(mapa)
        self.host, self.puerto = host, puerto
        self.max_clientes = max_clientes
        self.orden_palabras = orden_palabras
        self._bits = {e.direccion: e for e in self.mapa if e.tipo == "bool"}
        self._regs: Dict[int, Tuple[Entrada, int]] = {}   # registro -> (entrada, índice de palabra)
        for e in self.mapa:
            for i, r in enumerate(e.registros):
                self._regs[r] = (e, i)
        self._estados: Dict[int, List[Entrada]] = {}
        for e in self.mapa:
            self._estados.setdefault(e.estado, []).append(e)
        self._paths = {e.path for e in self.mapa}
        self._core = None
        self._servidor: Optional[_Servidor] = None
        self._hilo: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._socks: set = set()
        self._avisados: set = set()
        self._cont = {"peticiones": 0, "excepciones": {}, "escrituras_rechazadas": 0, "tramas_invalidas": 0,
                      "valores_no_validos": 0, "clientes_rechazados": 0}

    # --- OutputConnector ---
    def start(self, core) -> None:
        if self._servidor is not None:
            raise RuntimeError("la salida Modbus ya está arrancada")
        self._core = core
        self._servidor = _Servidor((self.host, self.puerto), _Cliente)
        self._servidor.salida = self   # type: ignore[attr-defined]
        self.puerto = self._servidor.server_address[1]
        self._hilo = threading.Thread(target=self._servidor.serve_forever, kwargs={"poll_interval": 0.2},
                                      name="salida_modbus", daemon=True)
        self._hilo.start()
        log.info("Modbus TCP en %s:%d, %d señales en la tabla, palabras %s", self.host, self.puerto,
                 len(self.mapa), self.orden_palabras)

    def stop(self) -> None:
        if self._servidor is None:
            return
        self._servidor.shutdown()          # deja de aceptar conexiones
        with self._lock:
            socks = list(self._socks)
        for s in socks:                    # y corta las abiertas, para que sus hilos terminen
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._servidor.server_close()      # libera el puerto
        if self._hilo:
            self._hilo.join(timeout=5)
        self._servidor = self._hilo = None
        log.info("Modbus TCP detenido")

    def contadores(self) -> dict:
        sin_direccion = 0
        if self._core is not None:
            sin_direccion = sum(1 for p in self._core.snapshot() if p not in self._paths)
        with self._lock:
            return {"clientes": len(self._socks), "senales_en_tabla": len(self.mapa),
                    "sin_direccion": sin_direccion, **self._cont, "excepciones": dict(self._cont["excepciones"])}

    # --- conexiones ---
    def _alta(self, sock: socket.socket) -> bool:
        with self._lock:
            if len(self._socks) >= self.max_clientes:
                self._cont["clientes_rechazados"] += 1
                return False
            self._socks.add(sock)
            return True

    def _baja(self, sock: socket.socket) -> None:
        with self._lock:
            self._socks.discard(sock)

    def _contar(self, clave: str) -> None:
        with self._lock:
            self._cont[clave] += 1

    # --- protocolo ---
    def atender(self, pdu: bytes) -> bytes:
        """PDU de petición -> PDU de respuesta (o de excepción)."""
        fc = pdu[0]
        with self._lock:
            self._cont["peticiones"] += 1
        try:
            if fc in mb.ESCRITURAS:
                self._contar("escrituras_rechazadas")
                raise mb.ExceptionModbus(fc, mb.EXC_ILLEGAL_FUNCTION)
            peticion = mb.LECTURAS.get(fc)
            if peticion is None:
                raise mb.ExceptionModbus(fc, mb.EXC_ILLEGAL_FUNCTION)
            direccion, cantidad = peticion.parse_request(pdu)
            try:
                if fc in FC_BITS:
                    valores = self.leer_bits(direccion, cantidad)
                else:
                    valores = self.leer_registros(direccion, cantidad)
            except mb.ExceptionModbus:
                raise
            except Exception:
                log.exception("fallo leyendo del núcleo")
                raise mb.ExceptionModbus(fc, mb.EXC_SERVER_DEVICE_FAILURE) from None
            return peticion.pack_response(valores)
        except mb.ExceptionModbus as e:
            with self._lock:
                self._cont["excepciones"][e.code] = self._cont["excepciones"].get(e.code, 0) + 1
            return mb.pack_exception(fc, e.code)

    # --- traducción Signal -> Modbus (en el momento de la petición) ---
    def _senal(self, path: str, vistas: dict):
        """Cada señal se pide al núcleo una sola vez por petición: valor y calidad salen de la misma lectura."""
        if path not in vistas:
            vistas[path] = self._core.get(path)
        return vistas[path]

    def _valor(self, e: Entrada, s):
        """Palabras (o bool) del valor, o None si no hay dato o el valor no encaja en el tipo."""
        if s is None:
            return None
        try:
            if e.tipo == "bool":
                if not isinstance(s.value, bool):
                    raise ValueError(f"{s.value!r} no es bool")
                return s.value
            return palabras(e.tipo, s.value, self.orden_palabras)
        except ValueError as err:
            self._contar("valores_no_validos")
            if e.path not in self._avisados:   # se avisa una vez por señal
                self._avisados.add(e.path)
                log.warning("%s no se puede dar como %s: %s", e.path, e.tipo, err)
            return None

    def leer_bits(self, direccion: int, cantidad: int) -> List[bool]:
        entradas = [self._bits.get(direccion + i) for i in range(cantidad)]
        if None in entradas:
            raise mb.ExceptionModbus(mb.ReadDiscreteInputs.FUNC, mb.EXC_ILLEGAL_DATA_ADDRESS)
        vistas: dict = {}
        return [bool(self._valor(e, self._senal(e.path, vistas))) for e in entradas]

    def leer_registros(self, direccion: int, cantidad: int) -> List[int]:
        rango = range(direccion, direccion + cantidad)
        if any(r not in self._regs and r not in self._estados for r in rango):
            raise mb.ExceptionModbus(mb.ReadInputRegisters.FUNC, mb.EXC_ILLEGAL_DATA_ADDRESS)
        vistas: dict = {}
        resultado = []
        for r in rango:
            if r in self._regs:
                e, indice = self._regs[r]
                valor = self._valor(e, self._senal(e.path, vistas))
                resultado.append(valor[indice] if valor is not None else 0)
            else:
                palabra = 0
                for e in self._estados[r]:
                    s = self._senal(e.path, vistas)
                    if s is not None and s.quality == "GOOD" and self._valor(e, s) is not None:
                        palabra |= 1 << e.bit
                resultado.append(palabra)
        return resultado


__all__ = ["SalidaModbus", "Entrada", "cargar_mapa", "validar_mapa", "palabras", "MapaInvalido"]
