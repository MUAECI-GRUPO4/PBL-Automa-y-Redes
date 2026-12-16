"""Pruebas del bus MQTT interno (src/core/bus.py) con un Mosquitto de verdad, en Docker, y el acl del despliegue.

Desde pasarela/tools:   python -m unittest test_bus          (sin Docker se saltan)
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(AQUI, "..", "src"), os.path.join(AQUI, "..", "src", "outputs")]

from core import bus  # noqa: E402
from core.nucleo import Nucleo, Signal, ahora_ms  # noqa: E402

IMAGEN = "eclipse-mosquitto:2.0.20"
USUARIOS = ("pasarela", "alimentador", "opcua", "modbus", "tcp")
GUION = " && ".join(["touch /tmp/p", "chmod 600 /tmp/p", *(f"mosquitto_passwd -b /tmp/p {u} clave-{u}" for u in USUARIOS),
                     "cp /origen/acl /tmp/acl", "chmod 600 /tmp/acl", "chown mosquitto /tmp/p /tmp/acl",
                     "printf 'listener 1883\\nallow_anonymous false\\npassword_file /tmp/p\\nacl_file /tmp/acl\\n' > /tmp/m.conf",
                     "exec mosquitto -c /tmp/m.conf"])


def esperar(cond, segundos=10.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.02)
    return False


def hay_docker() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.strip()


@unittest.skipUnless(hay_docker(), "hace falta Docker para el broker")
class PruebaBus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logging.disable(logging.CRITICAL)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.puerto = s.getsockname()[1]
        cls.nombre = f"prueba-bus-{uuid.uuid4().hex[:6]}"
        cls.tmp = tempfile.TemporaryDirectory()
        shutil.copy(os.path.join(AQUI, "..", "despliegue", "mosquitto", "acl"), cls.tmp.name)
        os.chmod(cls.tmp.name, 0o755)
        docker("run", "-d", "--name", cls.nombre, "-p", f"127.0.0.1:{cls.puerto}:1883", "-v", f"{cls.tmp.name}:/origen:ro",
               "--entrypoint", "sh", IMAGEN, "-c", GUION)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["docker", "rm", "-f", cls.nombre], capture_output=True)
        cls.tmp.cleanup()
        logging.disable(logging.NOTSET)

    def setUp(self):
        self.nucleo = Nucleo(tiempo_max_ms=600_000)
        self.pub = self.publicador(self.nucleo)
        self.remoto = self.salida("modbus")
        self.assertTrue(esperar(lambda: self.remoto.vivo, 15), "la salida no recibe el latido")

    def publicador(self, nucleo):
        p = bus.PublicadorBus(nucleo, "127.0.0.1", self.puerto, "pasarela", "clave-pasarela")
        p.start()
        self.addCleanup(lambda: p._parar.is_set() or p.stop())
        return p

    def salida(self, nombre, **kw):
        r = bus.NucleoRemoto(nombre, "127.0.0.1", self.puerto, f"clave-{nombre}", corte_max_s=2.0, **kw)
        r.start()
        self.addCleanup(r.stop)
        return r

    def poner(self, path, valor, calidad="GOOD", unidad="", nucleo=None):
        t = ahora_ms()
        s = Signal(path, valor, t - 5, t, calidad, unidad, 3)
        (nucleo or self.nucleo).ingest(s)
        return s

    def test_llega_la_senal_completa_con_su_tipo(self):
        puestas = [self.poner("cplab/a/real", 5.0, unidad="kN"), self.poner("cplab/a/entero", -7, unidad="°C"),
                   self.poner("cplab/a/bit", True), self.poner("cplab/a/mala", 1, "BAD")]
        self.assertTrue(esperar(lambda: len(self.remoto.snapshot("cplab/a/")) == 4))
        for s in puestas:
            r = self.remoto.get(s.path)
            self.assertEqual(r, s)
            self.assertIs(type(r.value), type(s.value))

    def test_cambios_por_buzon_y_quien_llega_tarde_recibe_lo_ultimo(self):
        buzon = self.remoto.buzon("x", modo="cola", prefijo="cplab/b/")
        for v in range(5):
            self.poner("cplab/b/n", v)
            time.sleep(0.05)
        recibidos = []
        self.assertTrue(esperar(lambda: recibidos.extend(s.value for s in buzon.sacar(0.1)) or len(recibidos) >= 5))
        self.assertEqual(recibidos, [0, 1, 2, 3, 4])
        tarde = self.salida("opcua")
        self.assertTrue(esperar(lambda: tarde.get("cplab/b/n") and tarde.get("cplab/b/n").value == 4))

    def test_senal_quitada_pasa_a_bad_y_desaparece(self):
        self.poner("cplab/c/x", 1)
        self.assertTrue(esperar(lambda: self.remoto.get("cplab/c/x")))
        buzon = self.remoto.buzon("y", prefijo="cplab/c/")
        with self.nucleo._lock:
            del self.nucleo._ultimo["cplab/c/x"]
        self.assertTrue(esperar(lambda: self.remoto.get("cplab/c/x") is None))
        self.assertEqual([s.quality for s in buzon.sacar(1)], ["BAD"])

    def test_pasarela_parada_todo_a_bad_y_una_nueva_no_hereda_lo_viejo(self):
        self.poner("cplab/d/sigue", 1)
        self.poner("cplab/d/ya_no", 2)
        self.assertTrue(esperar(lambda: len(self.remoto.snapshot("cplab/d/")) == 2))
        self.pub.stop()
        self.assertTrue(esperar(lambda: not self.remoto.vivo, 3))
        self.assertEqual({s.quality for s in self.remoto.snapshot().values()}, {"BAD"})
        nuevo = Nucleo(tiempo_max_ms=600_000)
        self.poner("cplab/d/sigue", 10, nucleo=nuevo)
        self.publicador(nuevo)
        self.assertTrue(esperar(lambda: self.remoto.get("cplab/d/sigue") == nuevo.get("cplab/d/sigue")))
        self.assertIsNone(self.remoto.get("cplab/d/ya_no"))    # sigue retenida en el broker, pero es de antes

    def test_broker_caido_todo_a_bad_y_al_volver_se_recupera_solo(self):
        self.poner("cplab/e/x", 1)
        self.assertTrue(esperar(lambda: self.remoto.get("cplab/e/x")))
        docker("stop", "-t", "1", self.nombre)
        try:
            self.assertTrue(esperar(lambda: self.remoto.get("cplab/e/x").quality == "BAD", 6))
            self.poner("cplab/e/x", 2)                          # cambia mientras no hay broker
        finally:
            docker("start", self.nombre)
        self.assertTrue(esperar(lambda: (self.remoto.get("cplab/e/x").value, self.remoto.get("cplab/e/x").quality)
                                == (2, "GOOD"), 25))

    def test_estado_de_la_salida_llega_a_la_pasarela(self):
        informe = {"activa": True, "error": None, "contadores": {"clientes": 2}}
        tcp = bus.NucleoRemoto("tcp", "127.0.0.1", self.puerto, "clave-tcp", informe=lambda: informe)
        tcp.start()
        self.assertTrue(esperar(lambda: self.pub.salidas().get("tcp", {}).get("contadores") == {"clientes": 2}))
        informe.update(activa=False, error="fallo a propósito")
        self.assertTrue(esperar(lambda: self.pub.salidas()["tcp"].get("error") == "fallo a propósito", 3))
        tcp.stop()
        self.assertTrue(esperar(lambda: not self.pub.salidas()["tcp"]["conectada"]))
        self.assertEqual(self.pub.salidas()["tcp"]["error"], "fallo a propósito")    # el motivo no se pierde

    def test_una_salida_no_puede_escribir_en_el_bus_ni_hacerse_pasar_por_otra(self):
        """O1: lo impide el acl del broker."""
        self.poner("cplab/f/x", 1)
        otra = self.salida("opcua")
        self.assertTrue(esperar(lambda: otra.get("cplab/f/x") and "opcua" in self.pub.salidas()))
        falsa = json.dumps({"v": 99, "ts": 1, "ts_rx": ahora_ms(), "q": "GOOD", "u": "", "plc": 3, "a": self.pub.arranque})
        for topic, carga in (("bus/senal/cplab/f/x", falsa), ("cplab/f/x", falsa), ("bus/estado", "offline"),
                             ("bus/salida/opcua", '{"conectada":true,"error":"intruso"}')):
            self.remoto.cliente.publish(topic, carga, qos=1, retain=True).wait_for_publish(2)
        time.sleep(1)
        self.assertEqual(otra.get("cplab/f/x").value, 1)
        self.assertTrue(otra.vivo)
        self.assertNotEqual(self.pub.salidas()["opcua"].get("error"), "intruso")


if __name__ == "__main__":
    unittest.main()
