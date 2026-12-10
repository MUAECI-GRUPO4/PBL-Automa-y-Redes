"""Pruebas de la salida Modbus TCP sin PLC. Desde pasarela/tools: python -m unittest test_salida_modbus

Como maestro, el cliente de la práctica 2 (src/outputs/modbus_tcp.py): las mismas funciones read_* y write_* que
se usaron en el laboratorio. Usan el núcleo real (src/core/nucleo.py) si está; si no, uno mínimo con lo que la
salida le pide (ingest, get, snapshot) y la caducidad no se prueba. Casos de docs/contrato_nucleo.md §9.
"""
import os
import socket
import struct
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "..", "src"))

try:
    from core.nucleo import Nucleo, Signal, ahora_ms  # noqa: E402
    NUCLEO_REAL = True
except ImportError:
    NUCLEO_REAL = False

    @dataclass(frozen=True)
    class Signal:
        """Como el Signal de docs/contratos.md §1."""
        path: str
        value: object
        ts_origin: int
        ts_rx: int
        quality: str
        unit: str
        plc_id: int

    def ahora_ms():
        return int(time.time() * 1000)

    class Nucleo:
        """Lo que la salida Modbus usa del núcleo: get() y snapshot(); ingest() para meter datos en las pruebas."""

        def __init__(self, **_):
            self._ultimo = {}

        def ingest(self, s):
            self._ultimo[s.path] = s

        def get(self, path):
            return self._ultimo.get(path)

        def snapshot(self, prefijo=""):
            return {p: s for p, s in self._ultimo.items() if p.startswith(prefijo)}

        def stop(self):
            pass
from outputs import modbus_tcp as mb  # noqa: E402
from outputs.modbus import Entrada, MapaInvalido, SalidaModbus, cargar_mapa, palabras  # noqa: E402

MAPA = [
    Entrada("cplab/out/marcha", "bool", 10, 100, 0),
    Entrada("cplab/out/emergencia", "bool", 11, 100, 1),
    Entrada("cplab/out/etapa", "int16", 0, 100, 2),
    Entrada("cplab/out/piezas", "int32", 1, 100, 3),
    Entrada("cplab/out/tiempo", "float32", 3, 100, 4),
    Entrada("cplab/out/nueva", "int16", 5, 100, 5),
]


def senal(path, valor, calidad="GOOD"):
    t = ahora_ms()
    return Signal(path, valor, t, t, calidad, "", 4)


def con_signo(r):
    return r - 0x10000 if r >= 0x8000 else r


def real(r0, r1):
    return struct.unpack(">f", struct.pack(">HH", r0, r1))[0]


class Base(unittest.TestCase):
    ORDEN = "alta_primero"

    def setUp(self):
        self.nucleo = Nucleo(tiempo_max_ms=50)
        # Estado inicial: señales que ya estaban antes de arrancar la salida
        for s in (senal("cplab/out/marcha", True), senal("cplab/out/emergencia", False),
                  senal("cplab/out/etapa", -3), senal("cplab/out/piezas", 70000),
                  senal("cplab/out/tiempo", 12.5), senal("cplab/otra/fuera_de_tabla", 1)):
            self.nucleo.ingest(s)
        self.salida = SalidaModbus(MAPA, host="127.0.0.1", puerto=0, orden_palabras=self.ORDEN)
        self.salida.start(self.nucleo)
        self.cli = mb.ModbusTCP("127.0.0.1", self.salida.puerto, timeout=3, unit_id=1)
        self.cli.connect()

    def tearDown(self):
        self.cli.close()
        self.salida.stop()
        self.nucleo.stop()

    def excepcion(self, llamada):
        with self.assertRaises(mb.ExceptionModbus) as ctx:
            llamada()
        return ctx.exception.code


class TestSalidaModbus(Base):
    def test_estado_inicial_y_cuatro_tipos(self):
        self.assertEqual(mb.read_discrete_inputs(self.cli, 10, 2), [True, False])
        self.assertEqual(mb.read_coils(self.cli, 10, 2), [True, False])               # también como coils
        r = mb.read_input_registers(self.cli, 0, 6)
        self.assertEqual(con_signo(r[0]), -3)                                         # int16
        self.assertEqual((r[1] << 16) | r[2], 70000)                                  # int32, palabra alta primero
        self.assertEqual(real(r[3], r[4]), 12.5)                                      # float32, palabra alta primero
        self.assertEqual(r[5], 0)                                                     # aún sin dato
        self.assertEqual(mb.read_holding_register(self.cli, 0, 6), r)                 # también como holding
        self.assertEqual(mb.read_input_registers(self.cli, 100, 1)[0], 0b011111)      # calidad: todas menos "nueva"

    def test_cambio_de_valor_y_senal_nueva(self):
        self.nucleo.ingest(senal("cplab/out/etapa", 7))
        self.nucleo.ingest(senal("cplab/out/nueva", 42))
        self.assertEqual(mb.read_input_registers(self.cli, 0, 1)[0], 7)
        self.assertEqual(mb.read_input_registers(self.cli, 5, 1)[0], 42)
        self.assertEqual(mb.read_input_registers(self.cli, 100, 1)[0], 0b111111)

    def test_paso_a_bad_conserva_valor_y_baja_el_bit(self):
        self.nucleo.ingest(senal("cplab/out/etapa", 9, "BAD"))
        self.assertEqual(mb.read_input_registers(self.cli, 0, 1)[0], 9)
        self.assertEqual(mb.read_input_registers(self.cli, 100, 1)[0] & 0b100, 0)

    @unittest.skipUnless(NUCLEO_REAL, "necesita el núcleo real (src/core/nucleo.py)")
    def test_caducidad_del_nucleo(self):
        time.sleep(0.1)
        self.nucleo.revisar_caducadas()
        self.assertEqual(mb.read_input_registers(self.cli, 100, 1)[0], 0)
        self.assertEqual(con_signo(mb.read_input_registers(self.cli, 0, 1)[0]), -3)   # el valor se conserva

    def test_excepcion_01_escrituras(self):
        for llamada in (lambda: mb.write_coil(self.cli, 10, True),
                        lambda: mb.write_registry(self.cli, 0, 1),
                        lambda: mb.write_multiple_coils(self.cli, 10, [True]),
                        lambda: mb.write_multiple_registries(self.cli, 0, [1, 2]),
                        lambda: mb.read_write_multiple_registries(self.cli, 0, 1, 0, [1])):
            self.assertEqual(self.excepcion(llamada), mb.EXC_ILLEGAL_FUNCTION)
        self.assertEqual(con_signo(mb.read_input_registers(self.cli, 0, 1)[0]), -3)   # nada ha cambiado
        self.assertEqual(self.salida.contadores()["escrituras_rechazadas"], 5)

    def test_excepcion_01_funcion_no_soportada(self):
        self.assertEqual(self.salida.atender(b"\x2b\x0e\x01\x00"), b"\xab\x01")       # 0x2B: identificación

    def test_excepcion_02_direccion_fuera_del_mapa(self):
        self.assertEqual(self.excepcion(lambda: mb.read_input_registers(self.cli, 200, 1)), mb.EXC_ILLEGAL_DATA_ADDRESS)
        self.assertEqual(self.excepcion(lambda: mb.read_input_registers(self.cli, 4, 3)), mb.EXC_ILLEGAL_DATA_ADDRESS)
        self.assertEqual(self.excepcion(lambda: mb.read_coils(self.cli, 9, 2)), mb.EXC_ILLEGAL_DATA_ADDRESS)
        self.assertEqual(self.excepcion(lambda: mb.read_input_registers(self.cli, 0xFFFF, 2)),
                         mb.EXC_ILLEGAL_DATA_ADDRESS)

    def test_excepcion_03_cantidad_no_valida(self):
        self.assertEqual(self.excepcion(lambda: mb.read_input_registers(self.cli, 0, 126)), mb.EXC_ILLEGAL_DATA_VALUE)
        self.assertEqual(self.excepcion(lambda: mb.read_coils(self.cli, 10, 2001)), mb.EXC_ILLEGAL_DATA_VALUE)
        self.assertEqual(self.salida.atender(b"\x04\x00\x00\x00"), b"\x84\x03")      # PDU corta

    def test_excepcion_04_fallo_del_nucleo(self):
        def roto(_path):
            raise RuntimeError("núcleo roto")
        self.nucleo.get = roto
        self.assertEqual(self.excepcion(lambda: mb.read_input_registers(self.cli, 0, 1)),
                         mb.EXC_SERVER_DEVICE_FAILURE)

    def test_la_conexion_sigue_tras_una_excepcion(self):
        self.excepcion(lambda: mb.read_input_registers(self.cli, 200, 1))
        self.assertEqual(mb.read_discrete_inputs(self.cli, 10, 1), [True])

    def test_valor_que_no_cabe_baja_la_calidad(self):
        self.nucleo.ingest(senal("cplab/out/etapa", 40000))
        self.assertEqual(mb.read_input_registers(self.cli, 0, 1)[0], 0)
        self.assertEqual(mb.read_input_registers(self.cli, 100, 1)[0] & 0b100, 0)
        self.assertGreaterEqual(self.salida.contadores()["valores_no_validos"], 1)

    def test_contadores(self):
        mb.read_input_registers(self.cli, 0, 1)       # con una respuesta recibida, la conexión ya está dada de alta
        self.excepcion(lambda: mb.read_input_registers(self.cli, 200, 1))
        c = self.salida.contadores()
        self.assertEqual(c["clientes"], 1)
        self.assertEqual(c["sin_direccion"], 1)       # cplab/otra/fuera_de_tabla
        self.assertEqual(c["excepciones"], {2: 1})

    def test_stop_libera_el_puerto(self):
        puerto = self.salida.puerto
        self.salida.stop()
        with socket.socket() as s:
            s.bind(("127.0.0.1", puerto))
        self.salida.puerto = 0
        self.salida.start(self.nucleo)    # y se puede volver a arrancar
        self.cli.close()
        self.cli = mb.ModbusTCP("127.0.0.1", self.salida.puerto)
        self.cli.connect()
        self.assertEqual(mb.read_coils(self.cli, 10, 1), [True])


class TestOrdenBajaPrimero(Base):
    ORDEN = "baja_primero"

    def test_palabra_baja_primero(self):
        r = mb.read_input_registers(self.cli, 1, 4)
        self.assertEqual((r[1] << 16) | r[0], 70000)
        self.assertEqual(real(r[3], r[2]), 12.5)
        self.assertEqual(con_signo(mb.read_input_registers(self.cli, 0, 1)[0]), -3)   # int16 no cambia


class TestMapa(unittest.TestCase):
    def test_palabras(self):
        self.assertEqual(palabras("int16", -1), [0xFFFF])
        self.assertEqual(palabras("int32", -2), [0xFFFF, 0xFFFE])
        self.assertEqual(palabras("int32", -2, "baja_primero"), [0xFFFE, 0xFFFF])
        self.assertEqual(palabras("float32", 12.5), [0x4148, 0])
        self.assertEqual(palabras("float32", 12.5, "baja_primero"), [0, 0x4148])
        self.assertEqual(palabras("int16", 3.0), [3])
        for tipo, valor in (("int16", 1.5), ("int16", True), ("int16", 1 << 15), ("float32", 1e39)):
            with self.assertRaises(ValueError):
                palabras(tipo, valor)

    def test_solapes_y_errores(self):
        malos = [
            [Entrada("a", "int32", 0, 100, 0), Entrada("b", "int16", 1, 100, 1)],     # registros solapados
            [Entrada("a", "bool", 0, 100, 0), Entrada("b", "bool", 0, 100, 1)],      # mismo bit
            [Entrada("a", "int16", 0, 100, 0), Entrada("b", "int16", 1, 100, 0)],    # misma calidad
            [Entrada("a", "int16", 100, 100, 0)],                                    # estado pisa un valor
            [Entrada("a", "texto", 0, 100, 0)],
            [Entrada("a", "int16", 0, 100, 16)],
            [Entrada("a", "int32", 0xFFFF, 100, 0)],
            [Entrada("a", "int16", 0, 100, 0), Entrada("a", "int16", 1, 100, 1)],    # path repetido
        ]
        for mapa in malos:
            with self.assertRaises(MapaInvalido, msg=mapa):
                SalidaModbus(mapa)
        with self.assertRaises(ValueError):
            SalidaModbus(MAPA, orden_palabras="al_reves")

    def test_tabla_de_la_pasarela(self):
        mapa = cargar_mapa(os.path.join(AQUI, "..", "config", "modbus_mapa.csv"))
        self.assertEqual(len(mapa), 33)
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as f:
            f.write("path,tipo,direccion,estado,bit\na,int16,0,100\n")
        try:
            with self.assertRaises(MapaInvalido):
                cargar_mapa(f.name)
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
