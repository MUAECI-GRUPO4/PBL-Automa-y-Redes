"""Pruebas de la configuración del despliegue (despliegue/config): que los ficheros encajen entre sí.

Desde pasarela/tools:   python -m unittest test_despliegue
"""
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
                conf = servicio.leer_config(os.path.join(CONFIG, "pasarela.ini"), estricta=False)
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


if __name__ == "__main__":
    unittest.main()
