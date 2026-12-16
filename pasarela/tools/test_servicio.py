"""Pruebas del servicio (src/servicio.py): una salida defectuosa no arrastra a las demás (A3, §7.2).

Desde pasarela/tools:   python -m unittest test_servicio
Con el núcleo y el conector reales y salidas de prueba, sanas y rotas, en una carpeta temporal.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import outputs  # noqa: E402
import servicio  # noqa: E402
from core.nucleo import Signal, ahora_ms  # noqa: E402

CABECERA = """import threading, time
from outputs.base import SalidaBase
class S(SalidaBase):
    nombre = "prueba"
    arrancadas, paradas, vistas = [], [], []
    def al_parar(self): self.paradas.append(1)
"""
CREAR = "\ndef crear(opciones, base): return S(opciones)\n"
SALIDAS = {
    "t_sana": CABECERA + "    def al_cambiar(self, lote): self.vistas.extend(s.path for s in lote)" + CREAR,
    "t_sintaxis": "def crear(opciones, base:\n",
    "t_libreria": "import libreria_que_no_existe\ndef crear(opciones, base): pass\n",
    "t_exit": "import sys\nsys.exit(3)\n",
    "t_error": CABECERA + "    def al_arrancar(self, e): raise RuntimeError('fallo a propósito')" + CREAR,
    "t_colgada": CABECERA + "    def al_arrancar(self, e): time.sleep(60)" + CREAR,
    "t_lenta": CABECERA + "    def al_arrancar(self, e): time.sleep(1.5)" + CREAR,
}


def esperar(cond, segundos=8.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.02)
    return False


class PruebaServicio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logging.disable(logging.CRITICAL)                    # los fallos a propósito llenarían la pantalla
        cls.tmp = tempfile.TemporaryDirectory()
        for nombre, codigo in SALIDAS.items():
            with open(os.path.join(cls.tmp.name, nombre + ".py"), "w", encoding="utf-8") as f:
                f.write(codigo)
        cls.ruta_original = outputs.__path__
        outputs.__path__ = [*outputs.__path__, cls.tmp.name]
        with open(os.path.join(cls.tmp.name, "plcs.csv"), "w", encoding="utf-8") as f:
            f.write("a,1,127.0.0.9\n")
        cls.ini = os.path.join(cls.tmp.name, "pasarela.ini")

    @classmethod
    def tearDownClass(cls):
        outputs.__path__ = cls.ruta_original
        cls.tmp.cleanup()
        logging.disable(logging.NOTSET)

    def escribir(self, *activas):
        texto = ("[pasarela]\npuerto_salud = 0\nrevisar_config_s = 0.1\narranque_salida_max_s = 0.5\n"
                 f"[adquisicion]\nhost = 127.0.0.1\npuerto = 0\n[salidas]\nactivas = {', '.join(activas)}\n")
        with open(self.ini + ".nuevo", "w", encoding="utf-8") as f:
            f.write(texto)
        os.replace(self.ini + ".nuevo", self.ini)            # de una vez: que no lo lea a medio escribir

    def arrancar(self, *activas):
        self.escribir(*activas)
        s = servicio.Servicio(self.ini)
        s.arrancar()
        hilo = threading.Thread(target=s.ejecutar, daemon=True)
        hilo.start()

        def cerrar():
            s.parar()
            hilo.join(timeout=20)
            s.detener()
        self.addCleanup(cerrar)
        return s

    def salud(self, s):
        puerto = s._http.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/salud", timeout=3) as r:
            return json.load(r)

    def comprobar_sana(self, s, path):
        """La salida sana sigue recibiendo datos del núcleo."""
        t = ahora_ms()
        s.nucleo.ingest(Signal(path, 1, t, t, "GOOD", "", 1))
        vistas = sys.modules["outputs.t_sana"].S.vistas
        self.assertTrue(esperar(lambda: path in vistas), "la salida sana no recibe datos")

    def test_al_arrancar_la_salida_rota_queda_fuera(self):
        for rota, motivo in (("t_sintaxis", "SyntaxError"), ("t_libreria", "libreria_que_no_existe"),
                             ("t_exit", "SystemExit"), ("t_error", "fallo a propósito"),
                             ("t_colgada", "no ha terminado"), ("no_existe", "no existe src/outputs")):
            with self.subTest(rota):
                s = self.arrancar(rota, "t_sana")
                d = self.salud(s)
                self.assertEqual(d["salidas_activas"], ["t_sana"])
                self.assertIn(motivo, d["errores_salida"][rota])
                self.comprobar_sana(s, f"cplab/a/arranque_{rota}")

    def test_en_directo_un_modulo_roto_deja_la_configuracion_anterior(self):
        s = self.arrancar("t_sana")
        for rota in ("t_sintaxis", "t_libreria", "t_exit", "no_existe"):
            with self.subTest(rota):
                self.escribir(rota)                           # sin t_sana: si se aplicara, la pararía
                self.assertTrue(esperar(lambda: rota in (s.error_config or "")))
                self.assertEqual(self.salud(s)["salidas_activas"], ["t_sana"])
                self.comprobar_sana(s, f"cplab/a/directo_{rota}")

    def test_un_arranque_colgado_no_impide_cambios_posteriores(self):
        s = self.arrancar("t_sana")
        self.escribir("t_sana", "t_colgada")
        self.assertTrue(esperar(lambda: "t_colgada" in self.salud(s)["errores_salida"]))
        self.comprobar_sana(s, "cplab/a/con_colgada")
        self.escribir()                                       # y los cambios siguientes se siguen aplicando
        self.assertTrue(esperar(lambda: self.salud(s)["salidas_activas"] == []))
        self.assertEqual(self.salud(s)["errores_salida"], {})

    def test_la_que_arranca_tarde_se_para_sola(self):
        s = self.arrancar("t_lenta")
        self.assertIn("t_lenta", self.salud(s)["errores_salida"])
        paradas = sys.modules["outputs.t_lenta"].S.paradas
        self.assertTrue(esperar(lambda: paradas), "quedaría funcionando sin que nadie la controle")

    def test_senal_quitada_en_directo_no_queda_en_alarma(self):
        variables, plcs = (os.path.join(self.tmp.name, n) for n in ("vars.txt", "plcs.csv"))
        with open(plcs, encoding="utf-8") as f:
            original = f.read()

        def restaurar():
            with open(plcs, "w", encoding="utf-8") as f:
                f.write(original)
        self.addCleanup(restaurar)
        with open(variables, "w", encoding="utf-8") as f:
            f.write("queda = IB0 = 100\nsobra = IB1 = 100\n")
        with open(plcs, "w", encoding="utf-8") as f:
            f.write("a,1,127.0.0.9,vars.txt\n")
        s = self.arrancar()
        t = ahora_ms()
        for p in ("cplab/a/queda", "cplab/a/sobra"):
            s.nucleo.ingest(Signal(p, 1, t, t, "GOOD", "", 1))
        with open(variables, "w", encoding="utf-8") as f:
            f.write("queda = IB0 = 100\n")
        self.assertTrue(esperar(lambda: set(s.nucleo.snapshot()) == {"cplab/a/queda"}))
        self.assertTrue(esperar(lambda: self.salud(s)["alarmas"], 4))    # la que queda sí avisa: ya no llega
        self.assertNotIn("sobra", [a["senal"] for a in self.salud(s)["alarmas"]])

    def test_parar_mientras_una_salida_arranca_no_espera_el_limite(self):
        parar = threading.Event()
        threading.Timer(0.2, parar.set).start()
        t = time.monotonic()
        with self.assertRaises(TimeoutError):
            servicio.con_limite(lambda: time.sleep(60), 30, parar)
        self.assertLess(time.monotonic() - t, 2)


if __name__ == "__main__":
    unittest.main()
