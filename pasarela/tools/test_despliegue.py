"""Pruebas de la configuración del despliegue (despliegue/config): que los ficheros encajen entre sí.

Desde pasarela/tools:   python -m unittest test_despliegue
"""
import configparser
import os
import sys
import unittest
from unittest import mock

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(AQUI, "..", "src"), os.path.join(AQUI, "..", "src", "outputs")]

import servicio  # noqa: E402
from acq.udp_multi import SesionPlc  # noqa: E402
from modbus import cargar_mapa  # noqa: E402

CONFIG = os.path.join(AQUI, "..", "despliegue", "config")
RANURAS = 256            # suscripciones que admite FB_Telemetria


class PruebaDespliegue(unittest.TestCase):
    def test_cada_entorno_es_coherente(self):
        for entorno in ("simulacion", "maqueta"):
            with self.subTest(entorno), mock.patch.dict(os.environ, {"ENTORNO": entorno, "MQTT_HOST": "x"}):
                conf = servicio.leer_config(os.path.join(CONFIG, "pasarela.ini"), estricta=False, solo="modbus")
                self.assertEqual({c.estacion: c.plc_id for c in conf["confs_plc"]},
                                 {"camara": 1, "backcover": 2, "prensa": 3, "out": 4})
                pedidas = set()
                for c in conf["confs_plc"]:
                    paths = SesionPlc(c, 5000).paths()
                    self.assertTrue(0 < len(paths) <= RANURAS, c.estacion)
                    pedidas |= paths
                mapa = {e.path for e in cargar_mapa(os.path.join(CONFIG, conf["salidas"]["modbus"]["mapa"]))}
                self.assertEqual(mapa - pedidas, set(), "en la tabla Modbus pero no se piden a ningún PLC")
                self.assertEqual(pedidas - mapa, set(), "se piden a un PLC pero faltan en la tabla Modbus")

    def test_cada_salida_en_contenedor_tiene_servicio_usuario_y_seccion(self):
        raiz = os.path.join(CONFIG, "..")
        with open(os.path.join(raiz, "compose.yml"), encoding="utf-8") as f:
            compose = f.read()
        with open(os.path.join(raiz, "mosquitto", "acl"), encoding="utf-8") as f:
            acl = f.read()
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(os.path.join(CONFIG, "pasarela.ini"), encoding="utf-8")
        for nombre in [n.strip() for n in cp["salidas"]["en_contenedor"].split(",")]:
            with self.subTest(nombre):
                self.assertIn(f"salida-{nombre}:", compose)
                self.assertIn(f'"src/servicio_salida.py", "{nombre}"', compose)
                self.assertIn(f'mosquitto_passwd -b "$$f" {nombre} ', compose)
                self.assertIn(f"user {nombre}\n", acl)
                self.assertIn(f"topic write bus/salida/{nombre}\n", acl)
                self.assertTrue(cp.has_section(f"salida.{nombre}"))


if __name__ == "__main__":
    unittest.main()
