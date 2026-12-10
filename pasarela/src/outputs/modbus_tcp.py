"""Modbus TCP hecho a mano en la práctica 2 de Redes (https://github.com/serjav/muaeci-redes, practica2_modbus_tcp),
adaptado a la pasarela. Solo biblioteca estándar.

La práctica era un cliente (maestro): cada clase de petición sabe empaquetar su petición (`pack_pdu`) y leer la
respuesta (`parse_response`). Para la salida Modbus de la pasarela, que es un servidor (esclavo), las clases de
lectura saben además el camino inverso: leer la petición (`parse_request`) y empaquetar la respuesta
(`pack_response`). Así petición y respuesta de cada función están en un solo sitio, y el cliente de la práctica
sirve para probar el servidor.

Trama Modbus TCP (ADU) = cabecera MBAP (7 bytes) + PDU:
    transaction_id u16 | protocol_id u16 (= 0) | length u16 (unit_id + PDU) | unit_id u8 | PDU
Excepción: PDU = (función | 0x80) + código.
"""
from __future__ import annotations

import logging
import socket
import struct

log = logging.getLogger("pasarela.modbus_tcp")

# Códigos de excepción (Modbus Application Protocol v1.1b3, apartado 7)
EXC_ILLEGAL_FUNCTION = 1
EXC_ILLEGAL_DATA_ADDRESS = 2
EXC_ILLEGAL_DATA_VALUE = 3
EXC_SERVER_DEVICE_FAILURE = 4

MBAP = struct.Struct(">HHHB")    # transaction_id, protocol_id, length, unit_id
MAX_PDU = 253                    # 260 bytes de ADU como máximo - 7 de MBAP


class ExceptionModbus(Exception):
    """El servidor respondió, pero con una excepción Modbus."""
    CODES = {
        1: "Illegal function",
        2: "Illegal data address",
        3: "Illegal data value",
        4: "Server device failure",
        5: "Acknowledge",
        6: "Server device busy",
        8: "Memory parity error",
        10: "Gateway path unavailable",
        11: "Gateway target device failed to respond",
    }

    def __init__(self, function, code):
        self.function = function    # función original (sin el bit 0x80)
        self.code = code            # código de excepción Modbus
        self.description = self.CODES.get(code, "Unknown exception")
        super().__init__(f"Function 0x{function:02X} failed with exception {code}: {self.description}")


class ErrorConexion(Exception):
    """Sin respuesta (válida) del servidor: rechazada, inalcanzable o cortada."""


class ErrorTimeout(ErrorConexion):
    """El servidor no respondió a tiempo."""


class ErrorProtocolo(Exception):
    """El servidor respondió, pero la respuesta no es lo que pide el protocolo."""


def _conn_error(message, e):
    # Un timeout es un error de conexión más concreto
    cls = ErrorTimeout if isinstance(e, TimeoutError) else ErrorConexion
    return cls(f"{message}: {e}")


def recv_exact(sock, n):
    """Lee exactamente n bytes. TCP es un flujo: un recv() puede devolver menos de lo pedido.
    Devuelve None si el otro extremo cierra antes (lo usa el servidor para saber que el cliente se ha ido)."""
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:   # bytes vacíos = el otro extremo cerró la conexión
            return None
        buf += chunk
    return buf


def pack_adu(transaction_id, unit_id, pdu):
    """Cabecera MBAP + PDU. length cuenta el unit_id (1 byte) más la PDU."""
    return MBAP.pack(transaction_id, 0, 1 + len(pdu), unit_id) + pdu


def pack_exception(function, code):
    """PDU de excepción: función con el bit 0x80 y el código."""
    return struct.pack(">BB", function | 0x80, code)


def pack_bits(values):
    """Bit i en el byte i//8, bit i%8 (el primero es el menos significativo). El relleno del último byte es 0.
    Lo usan la escritura de varios coils (cliente) y la respuesta a leer coils o entradas (servidor)."""
    data = bytearray((len(values) + 7) // 8)    # empieza a ceros, así el relleno es 0
    for i, on in enumerate(values):
        if on:
            data[i // 8] |= 1 << (i % 8)
    return bytes(data)


class ModbusTCP:
    def __init__(self, host, port=502, timeout=3, unit_id=0xFF):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.unit_id = unit_id   # se envía en cada petición de este cliente
        self.client = None
        self.tid = 0   # contador de transaction id, uno por conexión

    def next_tid(self):
        # El transaction id ocupa 2 bytes: vuelve a empezar después de 0xFFFF
        self.tid = (self.tid + 1) % 0x10000
        return self.tid

    def connect(self):
        # Sin "with": un bloque with cierra el socket al salir y devolveríamos un socket ya cerrado.
        try:
            self.client = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:    # rechazada, timeout, inalcanzable, nombre de host erróneo...
            raise _conn_error(f"Cannot connect to {self.host}:{self.port}", e) from e
        log.info("Connection created to host %s", self.host)

    def close(self):
        if self.client is None:
            return
        try:
            self.client.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.client.close()
        self.client = None
        log.info("Connection closed")

    def execute(self, data):
        frame = data.pack()
        try:
            self.client.sendall(frame)
        except OSError as e:
            raise _conn_error("Send failed", e) from e

    def recv_exact(self, n):
        try:
            buf = recv_exact(self.client, n)
        except OSError as e:    # incluye el timeout de lectura
            raise _conn_error("Receive failed", e) from e
        if buf is None:
            raise ErrorConexion("Connection closed by server")
        return buf

    def receive(self):
        # Lee los 7 bytes de MBAP, saca la longitud y después lee el resto (la PDU)
        mbap = self.recv_exact(7)
        tid, _pid, length, _uid = MBAP.unpack(mbap)
        pdu = self.recv_exact(length - 1)   # length cuenta el unit_id, que ya se ha leído
        return tid, pdu


def _parse_read_request(cls, pdu):
    """Petición de lectura (inverso de pack_pdu): (init_addr, qty). Igual para bits y registros; solo cambian
    FUNC y MAX_QTY. Lanza ExceptionModbus con el código que el servidor tiene que responder."""
    if len(pdu) != 5:
        raise ExceptionModbus(cls.FUNC, EXC_ILLEGAL_DATA_VALUE)
    _, init_addr, qty = struct.unpack(">BHH", pdu)
    if not 1 <= qty <= cls.MAX_QTY:
        raise ExceptionModbus(cls.FUNC, EXC_ILLEGAL_DATA_VALUE)
    if init_addr + qty > 0x10000:      # la última dirección tiene que caber en 16 bits
        raise ExceptionModbus(cls.FUNC, EXC_ILLEGAL_DATA_ADDRESS)
    return init_addr, qty


class MBAPHeader:
    def __init__(self, func, init_addr, qty, transaction_id=0, unit_id=0xFF):
        # Campos de la PDU
        self.func = func
        self.init_addr = init_addr
        self.qty = qty
        # Campos MBAP (protocol_id siempre es 0 en Modbus; length se calcula)
        self.transaction_id = transaction_id
        self.protocol_id = 0
        self.unit_id = unit_id

    def pack_pdu(self):
        # ">BHH" = big-endian: func (1 byte), init_addr (2 bytes), qty (2 bytes)
        return struct.pack(">BHH", self.func, self.init_addr, self.qty)

    def pack(self):
        pdu = self.pack_pdu()
        length = 1 + len(pdu)   # unit_id (1 byte) + PDU
        mbap = struct.pack(">HHHB", self.transaction_id, self.protocol_id, length, self.unit_id)
        return mbap + pdu


class ReadHoldingRegister(MBAPHeader):
    FUNC = 0x03
    MAX_QTY = 125    # límite Modbus: 125 registros = 250 bytes de datos

    def __init__(self, init_addr=0, qty=1, transaction_id=0, unit_id=0xFF):
        # func es fija en esta clase, así que nunca se pasa
        super().__init__(self.FUNC, init_addr, qty, transaction_id, unit_id)

    def parse_response(self, pdu):
        _, byte_count = struct.unpack(">BB", pdu[:2])  # la respuesta lleva un byte count en vez de dirección
        data = pdu[2:2 + byte_count]
        # cada registro son 2 bytes, big-endian
        return struct.unpack(f">{byte_count // 2}H", data)

    # --- lado servidor ---
    parse_request = classmethod(_parse_read_request)

    @classmethod
    def pack_response(cls, registers):
        """Inverso de parse_response: func, byte count y los registros (2 bytes cada uno, big-endian)."""
        return struct.pack(f">BB{len(registers)}H", cls.FUNC, 2 * len(registers), *registers)


def _check_exception(pdu):
    # Una respuesta de excepción es func|0x80 seguida del código de excepción
    if pdu[0] & 0x80:
        raise ExceptionModbus(pdu[0] & 0x7F, pdu[1])


def _transact(client, request_cls, transaction_id, *fields):
    if transaction_id is None:             # None = que lo genere el cliente
        transaction_id = client.next_tid()
    request = request_cls(*fields, transaction_id=transaction_id, unit_id=client.unit_id)
    client.execute(request)
    tid, pdu = client.receive()
    if tid != transaction_id:              # la respuesta tiene que ser de esta petición
        raise ErrorProtocolo(f"Transaction id mismatch: sent {transaction_id}, got {tid}")
    try:
        _check_exception(pdu)              # parse_response solo ve respuestas correctas
        return request.parse_response(pdu)
    except (struct.error, IndexError) as e:  # respuesta corta o mal formada
        raise ErrorProtocolo(f"Malformed response: {e}") from e


def read_holding_register(client, init_addr=0, qty=1, transaction_id=None):
    return _transact(client, ReadHoldingRegister, transaction_id, init_addr, qty)


class ReadInputRegisters(ReadHoldingRegister):
    # Misma petición y respuesta que los holding registers; solo cambia el código de función
    FUNC = 0x04


def read_input_registers(client, init_addr=0, qty=1, transaction_id=None):
    return _transact(client, ReadInputRegisters, transaction_id, init_addr, qty)


class ReadCoils(MBAPHeader):
    FUNC = 0x01
    MAX_QTY = 2000   # límite Modbus: 250 bytes de datos

    # La petición es igual que la de registros: func + dirección inicial + cantidad
    def __init__(self, init_addr=0, qty=1, transaction_id=0, unit_id=0xFF):
        super().__init__(self.FUNC, init_addr, qty, transaction_id, unit_id)

    def parse_response(self, pdu):
        _, byte_count = struct.unpack(">BB", pdu[:2])
        if byte_count != (self.qty + 7) // 8:    # ceil(qty/8) sin importar math
            raise ErrorProtocolo(f"Expected {(self.qty + 7) // 8} bytes, got {byte_count}")
        data = pdu[2:2 + byte_count]
        # El coil i está en el byte i//8, bit i%8 (el primero es el menos significativo).
        # Solo se leen qty bits, así que el relleno a cero del último byte se ignora.
        return [bool((data[i // 8] >> (i % 8)) & 1) for i in range(self.qty)]

    # --- lado servidor ---
    parse_request = classmethod(_parse_read_request)   # como en registros

    @classmethod
    def pack_response(cls, bits):
        """Inverso de parse_response: func, byte count y los bits empaquetados."""
        data = pack_bits(bits)
        return struct.pack(">BB", cls.FUNC, len(data)) + data


def read_coils(client, init_addr=0, qty=1, transaction_id=None):
    return _transact(client, ReadCoils, transaction_id, init_addr, qty)


class ReadDiscreteInputs(ReadCoils):
    # Misma petición y respuesta que los coils; solo cambia el código de función
    FUNC = 0x02


def read_discrete_inputs(client, init_addr=0, qty=1, transaction_id=None):
    return _transact(client, ReadDiscreteInputs, transaction_id, init_addr, qty)


class WriteRegistry(MBAPHeader):
    FUNC = 0x06

    def __init__(self, init_addr=0, value=0, transaction_id=0, unit_id=0xFF):
        if not -32768 <= value <= 32767:       # rango de un entero de 16 bits con signo
            raise ValueError(f"value {value} does not fit in a signed 16-bit register")
        # qty=1: esta función siempre escribe exactamente un registro
        super().__init__(self.FUNC, init_addr, 1, transaction_id, unit_id)
        self.value = value

    def pack_pdu(self):
        # ">BHh": func (1 byte), dirección (2 bytes sin signo), valor (2 bytes CON signo)
        return struct.pack(">BHh", self.FUNC, self.init_addr, self.value)

    def parse_response(self, pdu):
        func, addr, value = struct.unpack(">BHh", pdu[:5])
        # Una escritura correcta responde con un eco exacto de la petición
        if (func, addr, value) != (self.FUNC, self.init_addr, self.value):
            raise ErrorProtocolo(f"Echo mismatch: sent {(self.FUNC, self.init_addr, self.value)}, got {(func, addr, value)}")
        return value


def write_registry(client, init_addr=0, value=0, transaction_id=None):
    return _transact(client, WriteRegistry, transaction_id, init_addr, value)


class WriteCoil(MBAPHeader):
    FUNC = 0x05
    ON = 0xFF00     # el único valor que Modbus acepta como "encendido"
    OFF = 0x0000

    def __init__(self, init_addr=0, value=False, transaction_id=0, unit_id=0xFF):
        # qty=1: esta función siempre escribe exactamente un coil
        super().__init__(self.FUNC, init_addr, 1, transaction_id, unit_id)
        self.value = bool(value)

    def pack_pdu(self):
        raw = self.ON if self.value else self.OFF
        # ">BHH": func (1 byte), dirección (2 bytes), valor del coil (2 bytes)
        return struct.pack(">BHH", self.FUNC, self.init_addr, raw)

    def parse_response(self, pdu):
        func, addr, raw = struct.unpack(">BHH", pdu[:5])
        expected = self.ON if self.value else self.OFF
        # Una escritura correcta responde con un eco exacto de la petición
        if (func, addr, raw) != (self.FUNC, self.init_addr, expected):
            raise ErrorProtocolo(f"Echo mismatch: sent {(self.FUNC, self.init_addr, expected)}, got {(func, addr, raw)}")
        return raw == self.ON


def write_coil(client, init_addr=0, value=False, transaction_id=None):
    return _transact(client, WriteCoil, transaction_id, init_addr, value)


class WriteMultipleRegistries(MBAPHeader):
    FUNC = 0x10
    MAX_QTY = 123    # límite Modbus de esta función, para que la PDU quepa en 253 bytes

    def __init__(self, init_addr=0, values=(1,), transaction_id=0, unit_id=0xFF):
        values = list(values)
        if not 1 <= len(values) <= self.MAX_QTY:
            raise ValueError(f"Need between 1 and {self.MAX_QTY} values, got {len(values)}")
        for v in values:
            if not -32768 <= v <= 32767:       # mismo rango con signo que WriteRegistry
                raise ValueError(f"value {v} does not fit in a signed 16-bit register")
        # qty sale de los valores, así nunca pueden discrepar
        super().__init__(self.FUNC, init_addr, len(values), transaction_id, unit_id)
        self.values = values
        self.byte_count = len(values) * 2      # cada registro son 2 bytes

    def pack_pdu(self):
        # ">BHHB" + un short con signo por valor:
        # func (1), dirección (2), qty (2), byte_count (1) y los valores (2 cada uno)
        return struct.pack(f">BHHB{self.qty}h", self.FUNC, self.init_addr, self.qty,
                           self.byte_count, *self.values)

    def parse_response(self, pdu):
        # La respuesta solo repite función, dirección y cantidad (no los valores)
        func, addr, qty = struct.unpack(">BHH", pdu[:5])
        if (func, addr, qty) != (self.FUNC, self.init_addr, self.qty):
            raise ErrorProtocolo(f"Echo mismatch: sent {(self.FUNC, self.init_addr, self.qty)}, got {(func, addr, qty)}")
        return qty


def write_multiple_registries(client, init_addr=0, values=(1,), transaction_id=None):
    return _transact(client, WriteMultipleRegistries, transaction_id, init_addr, values)


class WriteMultipleCoils(MBAPHeader):
    FUNC = 0x0F
    MAX_QTY = 1968   # límite Modbus de esta función: 246 bytes de datos * 8 bits (0x7B0)

    def __init__(self, init_addr=0, values=(True,), transaction_id=0, unit_id=0xFF):
        values = [bool(v) for v in values]
        if not 1 <= len(values) <= self.MAX_QTY:
            raise ValueError(f"Need between 1 and {self.MAX_QTY} values, got {len(values)}")
        # qty sale de los valores, así nunca pueden discrepar
        super().__init__(self.FUNC, init_addr, len(values), transaction_id, unit_id)
        self.values = values
        self.byte_count = (len(values) + 7) // 8     # ceil(qty/8): 8 coils por byte

    def pack_bits(self):
        return pack_bits(self.values)

    def pack_pdu(self):
        # ">BHHB" + "{n}s": func (1), dirección (2), qty (2), byte_count (1)
        # y n bytes con los bits de los coils
        return struct.pack(f">BHHB{self.byte_count}s", self.FUNC, self.init_addr, self.qty,
                           self.byte_count, self.pack_bits())

    def parse_response(self, pdu):
        # La respuesta solo repite función, dirección y cantidad (no los valores)
        func, addr, qty = struct.unpack(">BHH", pdu[:5])
        if (func, addr, qty) != (self.FUNC, self.init_addr, self.qty):
            raise ErrorProtocolo(f"Echo mismatch: sent {(self.FUNC, self.init_addr, self.qty)}, got {(func, addr, qty)}")
        return qty


def write_multiple_coils(client, init_addr=0, values=(True,), transaction_id=None):
    return _transact(client, WriteMultipleCoils, transaction_id, init_addr, values)


class ReadWriteMultipleRegistries(ReadHoldingRegister):
    # La respuesta es igual que la de leer holding registers (func + byte_count + valores),
    # así que parse_response se hereda. init_addr/qty son la parte de LECTURA de la petición.
    FUNC = 0x17
    MAX_READ_QTY = 125
    MAX_WRITE_QTY = 121

    def __init__(self, read_addr=0, read_qty=1, write_addr=0, write_values=(1,),
                 transaction_id=0, unit_id=0xFF):
        write_values = list(write_values)
        if not 1 <= read_qty <= self.MAX_READ_QTY:
            raise ValueError(f"read_qty must be between 1 and {self.MAX_READ_QTY}, got {read_qty}")
        if not 1 <= len(write_values) <= self.MAX_WRITE_QTY:
            raise ValueError(f"Need between 1 and {self.MAX_WRITE_QTY} values to write, got {len(write_values)}")
        for v in write_values:
            if not -32768 <= v <= 32767:
                raise ValueError(f"value {v} does not fit in a signed 16-bit register")
        # Pasa por ReadHoldingRegister.__init__, que usa nuestro FUNC (0x17)
        super().__init__(read_addr, read_qty, transaction_id, unit_id)
        self.write_addr = write_addr
        self.write_values = write_values
        self.write_qty = len(write_values)           # sale de los valores, como en las otras escrituras
        self.write_byte_count = self.write_qty * 2

    def pack_pdu(self):
        # func (1), dir. lectura (2), qty lectura (2), dir. escritura (2), qty escritura (2),
        # byte_count de escritura (1) y los valores a escribir (2 cada uno, con signo)
        return struct.pack(f">BHHHHB{self.write_qty}h", self.FUNC, self.init_addr, self.qty,
                           self.write_addr, self.write_qty, self.write_byte_count,
                           *self.write_values)


def read_write_multiple_registries(client, read_addr=0, read_qty=1, write_addr=0,
                                   write_values=(1,), transaction_id=None):
    return _transact(client, ReadWriteMultipleRegistries, transaction_id,
                     read_addr, read_qty, write_addr, write_values)


# --- lado servidor: qué hace con cada código de función ---
#: Lecturas que atiende el servidor: código -> clase que sabe leer la petición y empaquetar la respuesta.
LECTURAS = {c.FUNC: c for c in (ReadCoils, ReadDiscreteInputs, ReadHoldingRegister, ReadInputRegisters)}
#: Escrituras: la pasarela es de solo lectura, así que se responden con excepción 01.
ESCRITURAS = {WriteCoil.FUNC, WriteRegistry.FUNC, WriteMultipleCoils.FUNC, WriteMultipleRegistries.FUNC,
              0x16, ReadWriteMultipleRegistries.FUNC}   # 0x16 = mask write register
