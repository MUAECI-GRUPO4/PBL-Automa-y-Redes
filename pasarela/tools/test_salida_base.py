"""Pruebas de la base de salidas (src/outputs/base.py), de la plantilla y de cómo las encuentra la pasarela.

Desde pasarela/tools:   python -m unittest test_salida_base
Con el núcleo real; solo biblioteca estándar.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import unittest

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)

from core.nucleo import Nucleo, Signal, ahora_ms  # noqa: E402
from outputs.base import SalidaBase, recibir_exacto  # noqa: E402
from outputs.plantilla import SalidaPlantilla  # noqa: E402
import servicio  # noqa: E402


def senal(path, valor, calidad="GOOD"):
    t = ahora_ms()
    return Signal(path, valor, t, t, calidad, "", 1)


def esperar(cond, segundos=3.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Registro(SalidaBase):
    """Salida de prueba que apunta lo que recibe; falla a propósito con la señal 'cplab/x/falla'."""
    nombre = "registro"

    def __init__(self, opciones=None):
        super().__init__(opciones)
        self.inicial, self.recibidas, self.parada = None, [], False

    def al_arrancar(self, estado):
        self.inicial = dict(estado)

    def al_cambiar(self, lote):
        if any(s.path == "cplab/x/falla" for s in lote):
            raise RuntimeError("fallo a propósito")
        self.recibidas.extend(lote)

    def al_parar(self):
        self.parada = True


class Eco(SalidaBase):
    """Protocolo mínimo para probar servidor_tcp: lee 4 bytes y los devuelve."""
    nombre = "eco"
    escuchar_cambios = False

    def al_arrancar(self, estado):
        self.puerto = self.servidor_tcp(self.atender, 0, "127.0.0.1", max_clientes=2)

    def atender(self, sock, direccion):
        while True:
            datos = recibir_exacto(sock, 4)
            if datos is None:
                return
            self.contar("peticiones")
            sock.sendall(datos)


class PruebaBase(unittest.TestCase):
    def setUp(self):
        self.nucleo = Nucleo(tiempo_max_ms=100_000)

    def tearDown(self):
        self.nucleo.stop()

    def test_estado_inicial_y_cambios(self):
        self.nucleo.ingest(senal("cplab/a/antes", 1))
        s = Registro()
        s.start(self.nucleo)
        self.assertIn("cplab/a/antes", s.inicial)
        self.nucleo.ingest(senal("cplab/a/despues", 2.5))
        self.assertTrue(esperar(lambda: any(x.path == "cplab/a/despues" for x in s.recibidas)))
        self.assertGreaterEqual(s.contadores()["cambios"], 1)
        s.stop()
        self.assertTrue(s.parada)
        self.assertNotIn("registro", self.nucleo.health()["salidas"])   # buzón dado de baja

    def test_una_excepcion_no_para_la_salida(self):
        s = Registro()
        s.start(self.nucleo)
        self.nucleo.ingest(senal("cplab/x/falla", 1))
        self.assertTrue(esperar(lambda: s.contadores()["errores"] == 1))
        self.nucleo.ingest(senal("cplab/a/sigue", True))
        self.assertTrue(esperar(lambda: any(x.path == "cplab/a/sigue" for x in s.recibidas)))
        s.stop()

    def test_prefijo(self):
        class SoloA(Registro):
            prefijo = "cplab/a/"
        s = SoloA()
        s.start(self.nucleo)
        self.nucleo.ingest(senal("cplab/b/otra", 1))
        self.nucleo.ingest(senal("cplab/a/esta", 1))
        self.assertTrue(esperar(lambda: s.recibidas))
        time.sleep(0.1)
        self.assertEqual({x.path for x in s.recibidas}, {"cplab/a/esta"})
        s.stop()

    def test_servidor_tcp_clientes_y_puerto_libre(self):
        s = Eco()
        s.start(self.nucleo)
        c1 = socket.create_connection(("127.0.0.1", s.puerto))
        c1.sendall(b"hola")
        self.assertEqual(recibir_exacto(c1, 4), b"hola")
        c2 = socket.create_connection(("127.0.0.1", s.puerto))
        self.assertTrue(esperar(lambda: s.contadores()["clientes"] == 2))
        c3 = socket.create_connection(("127.0.0.1", s.puerto))         # pasa del máximo: se cierra
        c3.settimeout(2)
        self.assertEqual(c3.recv(1), b"")
        self.assertEqual(s.contadores()["clientes_rechazados"], 1)
        puerto = s.puerto
        s.stop()
        for c in (c1, c2, c3):
            c.close()
        libre = socket.socket()                                           # stop() deja el puerto libre
        libre.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        libre.bind(("127.0.0.1", puerto))
        libre.close()

    def test_recibir_exacto_junta_trozos(self):
        a, b = socket.socketpair()
        threading.Thread(target=lambda: [a.sendall(b"ab"), time.sleep(0.05), a.sendall(b"cd")]).start()
        self.assertEqual(recibir_exacto(b, 4), b"abcd")
        a.close()
        self.assertIsNone(recibir_exacto(b, 1))
        b.close()


class PruebaPlantilla(unittest.TestCase):
    def test_vuelca_las_senales_con_su_calidad(self):
        nucleo = Nucleo(tiempo_max_ms=100_000)
        nucleo.ingest(senal("cplab/a/x", 7))
        nucleo.ingest(senal("cplab/a/y", 1.5, "BAD"))
        s = SalidaPlantilla({"puerto": "0", "host": "127.0.0.1"})
        s.start(nucleo)
        with socket.create_connection(("127.0.0.1", s.puerto)) as c:
            c.settimeout(2)
            texto = b""
            while True:
                trozo = c.recv(4096)
                if not trozo:
                    break
                texto += trozo
        lineas = texto.decode().splitlines()
        self.assertTrue(lineas[0].startswith("cplab/a/x 7 GOOD"))
        self.assertTrue(lineas[1].startswith("cplab/a/y 1.5 BAD"))
        self.assertEqual(s.contadores()["senales"], 2)
        s.stop()
        nucleo.stop()


class PruebaDescubrimiento(unittest.TestCase):
    def test_salida_nueva_sin_tocar_servicio(self):
        self.assertEqual(servicio.fabrica("plantilla").__module__, "outputs.plantilla")

    def test_errores_claros(self):
        with self.assertRaisesRegex(ValueError, "no existe src/outputs/inventada.py"):
            servicio.fabrica("inventada")
        with self.assertRaisesRegex(ValueError, "no tiene la función crear"):
            servicio.fabrica("base")
        with self.assertRaisesRegex(ValueError, "no válido"):
            servicio.fabrica("../core")


if __name__ == "__main__":
    unittest.main()
