"""Pruebas de la salida TCP propia (2.8) sin PLC. Desde pasarela/tools: python -m unittest test_salida_tcp

Usan el núcleo real (src/core/nucleo.py) y un puerto libre que elige el sistema (port = 0).
Protocolo en docs/salida_tcp.md.
"""
import json
import os
import socket
import struct
import sys
import time
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "..", "src"))

from core.nucleo import Nucleo, Signal, ahora_ms  # noqa: E402
from outputs.tcp import CABECERA, MAX_TRAMA, SalidaTcp  # noqa: E402


def senal(path, valor, calidad="GOOD", unidad=""):
    t = ahora_ms()
    return Signal(path=path, value=valor, ts_origin=t - 5, ts_rx=t, quality=calidad, unit=unidad, plc_id=4)


def trama(mensaje) -> bytes:
    datos = mensaje if isinstance(mensaje, bytes) else json.dumps(mensaje).encode("utf-8")
    return CABECERA.pack(len(datos)) + datos


def leer(sock) -> dict:
    def exacto(n):
        datos = b""
        while len(datos) < n:
            trozo = sock.recv(n - len(datos))
            if not trozo:
                raise ConnectionError("el servidor cerró la conexión")
            datos += trozo
        return datos
    (n,) = CABECERA.unpack(exacto(CABECERA.size))
    return json.loads(exacto(n))


class Base(unittest.TestCase):
    MAX_CLIENTES = 8

    def setUp(self):
        self.nucleo = Nucleo(tiempo_max_ms=1000)
        self.nucleo.ingest(senal("cplab/out/ib0", True))
        self.nucleo.ingest(senal("cplab/out/db8/dbb0", 21))
        self.nucleo.ingest(senal("cplab/prensa/presion", 3.5, unidad="bar"))
        self.salida = SalidaTcp({"bind": "127.0.0.1", "port": "0", "max_clients": str(self.MAX_CLIENTES),
                                 "idle_timeout_s": "5"})
        self.salida.start(self.nucleo)
        self.clientes = []

    def tearDown(self):
        for c in self.clientes:
            c.close()
        self.salida.stop()

    def conectar(self):
        c = socket.create_connection(("127.0.0.1", self.salida.puerto), timeout=3)
        self.clientes.append(c)
        return c

    def pedir(self, mensaje, cliente=None):
        c = cliente or self.conectar()
        c.sendall(trama(mensaje))
        return leer(c)


class TestPeticiones(Base):
    def test_get_entero(self):
        r = self.pedir({"id": 1, "op": "get", "path": "cplab/out/db8/dbb0"})
        self.assertEqual(r["id"], 1)
        self.assertTrue(r["ok"])
        self.assertEqual((r["v"], r["t"], r["quality"]), (21, "i", "good"))
        self.assertLess(r["ts"], r["ts_rx"])

    def test_tipos_bool_y_float_con_unidad(self):
        c = self.conectar()
        r = self.pedir({"id": 1, "op": "get", "path": "cplab/out/ib0"}, c)
        self.assertEqual((r["v"], r["t"]), (True, "b"))
        r = self.pedir({"id": 2, "op": "get", "path": "cplab/prensa/presion"}, c)
        self.assertEqual((r["v"], r["t"], r["unit"]), (3.5, "f", "bar"))

    def test_no_existe(self):
        r = self.pedir({"id": 3, "op": "get", "path": "cplab/out/no_hay"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "NOT_FOUND")

    def test_calidad_bad_no_se_presenta_como_buena(self):
        self.nucleo.ingest(senal("cplab/out/db8/dbb0", 21, calidad="BAD"))
        r = self.pedir({"id": 4, "op": "get", "path": "cplab/out/db8/dbb0"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["quality"], "bad")

    def test_caducada_por_tiempo_sale_bad(self):
        reloj = [ahora_ms()]
        self.nucleo.reloj = lambda: reloj[0]
        reloj[0] += 5000                                   # 5 s sin datos, tiempo_max_ms = 1000
        self.nucleo.revisar_caducadas()
        r = self.pedir({"id": 5, "op": "get", "path": "cplab/out/ib0"})
        self.assertEqual(r["quality"], "bad")
        self.assertEqual(r["v"], True)                     # conserva el último valor bueno

    def test_valor_nuevo_se_ve_al_momento(self):
        c = self.conectar()
        self.nucleo.ingest(senal("cplab/out/db8/dbb0", 22))
        self.assertEqual(self.pedir({"id": 6, "op": "get", "path": "cplab/out/db8/dbb0"}, c)["v"], 22)

    def test_list_con_prefijo(self):
        r = self.pedir({"id": 7, "op": "list", "prefix": "cplab/out/"})
        self.assertEqual(r["paths"], ["cplab/out/db8/dbb0", "cplab/out/ib0"])
        r = self.pedir({"id": 8, "op": "list"})
        self.assertEqual(len(r["paths"]), 3)

    def test_ping(self):
        self.assertEqual(self.pedir({"id": 9, "op": "ping"}), {"id": 9, "ok": True})

    def test_solo_lectura(self):
        r = self.pedir({"id": 10, "op": "set", "path": "cplab/out/ib0", "v": False})
        self.assertEqual(r["error"], "READ_ONLY")
        self.assertEqual(self.nucleo.get("cplab/out/ib0").value, True)

    def test_op_desconocida_y_peticion_mal_formada(self):
        c = self.conectar()
        self.assertEqual(self.pedir({"id": 11, "op": "borrar"}, c)["error"], "UNKNOWN_OP")
        self.assertEqual(self.pedir({"id": 12, "op": "get"}, c)["error"], "BAD_REQUEST")
        self.assertEqual(self.pedir(b"esto no es json", c)["error"], "BAD_REQUEST")
        self.assertEqual(self.pedir(b"[1, 2]", c)["error"], "BAD_REQUEST")
        # la conexión sigue sirviendo después de los errores
        self.assertTrue(self.pedir({"id": 13, "op": "ping"}, c)["ok"])


class TestDelimitacion(Base):
    def test_peticion_fragmentada_byte_a_byte(self):
        c = self.conectar()
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for b in trama({"id": 20, "op": "get", "path": "cplab/out/ib0"}):
            c.sendall(bytes([b]))
            time.sleep(0.001)
        self.assertEqual(leer(c)["v"], True)

    def test_dos_peticiones_en_un_solo_envio(self):
        c = self.conectar()
        c.sendall(trama({"id": 21, "op": "ping"}) + trama({"id": 22, "op": "get", "path": "cplab/out/ib0"}))
        self.assertEqual(leer(c)["id"], 21)
        self.assertEqual(leer(c)["id"], 22)

    def test_trama_demasiado_grande_cierra_la_conexion(self):
        c = self.conectar()
        c.sendall(struct.pack(">I", MAX_TRAMA + 1))
        self.assertEqual(c.recv(1), b"")                   # el servidor cierra
        self.assertGreaterEqual(self.salida.health()["errores"], 1)
        self.assertTrue(self.pedir({"id": 23, "op": "ping"})["ok"])   # y sigue atendiendo a otros


class TestClientes(Base):
    MAX_CLIENTES = 2

    def test_varios_clientes_a_la_vez(self):
        a, b = self.conectar(), self.conectar()
        self.assertEqual(self.pedir({"id": 30, "op": "ping"}, b)["id"], 30)
        self.assertEqual(self.pedir({"id": 31, "op": "ping"}, a)["id"], 31)

    def test_limite_de_clientes(self):
        a, b = self.conectar(), self.conectar()
        self.pedir({"id": 32, "op": "ping"}, a)
        self.pedir({"id": 33, "op": "ping"}, b)             # los dos ya están dados de alta
        r = leer(self.conectar())
        self.assertEqual(r["error"], "BUSY")
        self.assertEqual(self.salida.health()["rechazadas"], 1)

    def test_cliente_que_se_va_libera_su_hueco(self):
        a = self.conectar()
        self.pedir({"id": 34, "op": "ping"}, a)
        a.close()
        for _ in range(50):
            if self.salida.health()["clientes"] == 0:
                break
            time.sleep(0.02)
        self.assertEqual(self.salida.health()["clientes"], 0)


class TestParada(unittest.TestCase):
    def test_stop_cierra_el_puerto_y_a_los_clientes(self):
        salida = SalidaTcp({"bind": "127.0.0.1", "port": "0"})
        salida.start(Nucleo())
        c = socket.create_connection(("127.0.0.1", salida.puerto), timeout=3)
        c.sendall(trama({"id": 1, "op": "ping"}))
        leer(c)
        inicio = time.monotonic()
        salida.stop()
        self.assertLess(time.monotonic() - inicio, 3)
        self.assertEqual(c.recv(1), b"")
        c.close()
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", salida.puerto), timeout=1).close()

    def test_cliente_inactivo_se_cierra(self):
        salida = SalidaTcp({"bind": "127.0.0.1", "port": "0", "idle_timeout_s": "1"})
        salida.start(Nucleo())
        try:
            c = socket.create_connection(("127.0.0.1", salida.puerto), timeout=4)
            inicio = time.monotonic()
            self.assertEqual(c.recv(1), b"")               # sin peticiones: el servidor cierra
            self.assertLess(time.monotonic() - inicio, 3)
            c.close()
        finally:
            salida.stop()


if __name__ == "__main__":
    unittest.main()
