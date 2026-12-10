"""Pruebas de la salida OPC UA con un núcleo falso: python test_salida_opcua.py

Necesita las dependencias de pasarela/requirements.txt (asyncua).
"""
import asyncio
import os
import sys
import time
import unittest
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "outputs"))

from asyncua import Client, ua  # noqa: E402

from opcua import SalidaOpcua  # noqa: E402

PUERTO = 48410
URI = "urn:pruebas:pasarela"


@dataclass(frozen=True)
class Signal:
    """Como el `Signal` de docs/contratos.md §1."""
    path: str
    value: bool | int | float
    ts_origin: int
    ts_rx: int
    quality: str
    unit: str
    plc_id: int


def senal(path="planta/estacion_a/nivel", value=1.5, quality="GOOD", unit="m", plc_id=1, ts=1765000000000):
    return Signal(path=path, value=value, ts_origin=ts, ts_rx=ts + 5, quality=quality, unit=unit, plc_id=plc_id)


class NucleoFalso:
    """Core en memoria: lo justo para la salida (subscribe, snapshot, health)."""

    def __init__(self, inicial=()):
        self._datos = {s.path: s for s in inicial}
        self._subs = []

    def subscribe(self, cb):
        self._subs.append(cb)

    def snapshot(self):
        return dict(self._datos)

    def health(self):
        return {}

    def emitir(self, s):
        self._datos[s.path] = s
        for cb in self._subs:
            cb(s)


def leer(*paths):
    """Lee los DataValue de varios nodos con un cliente OPC UA real."""
    async def _leer():
        async with Client(f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/") as c:
            idx = await c.get_namespace_index(URI)
            return [await c.get_node(ua.NodeId(p, idx)).read_data_value(raise_on_bad_status=False) for p in paths]
    return asyncio.run(_leer())


def esperar(cond, segundos=5.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.05)
    return False


class TestSalidaOpcua(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nucleo = NucleoFalso([senal(), senal("planta/estacion_a/marcha", True, unit="")])
        cls.salida = SalidaOpcua({"endpoint": f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/", "uri_espacio": URI,
                                  "periodo_estado_s": "0.2"})
        cls.salida.start(cls.nucleo)

    @classmethod
    def tearDownClass(cls):
        cls.salida.stop()

    def test_snapshot_inicial(self):
        nivel, marcha = leer("planta/estacion_a/nivel", "planta/estacion_a/marcha")
        self.assertEqual(nivel.Value.Value, 1.5)
        self.assertEqual(nivel.Value.VariantType, ua.VariantType.Double)
        self.assertTrue(nivel.StatusCode.is_good())
        self.assertEqual(int(nivel.SourceTimestamp.timestamp() * 1000), 1765000000000)
        self.assertIs(marcha.Value.Value, True)

    def test_cambio_y_calidad_bad(self):
        self.nucleo.emitir(senal("planta/estacion_b/caudal", 7, quality="GOOD", plc_id=2))
        self.assertTrue(esperar(lambda: self.salida.health()["nodos"] >= 3))
        self.nucleo.emitir(senal("planta/estacion_b/caudal", 9, quality="BAD", plc_id=2))
        self.assertTrue(esperar(lambda: leer("planta/estacion_b/caudal")[0].StatusCode.value == ua.StatusCodes.Bad))
        # Con StatusCode Bad, asyncua no envía el valor al cliente (llega Null), como permite OPC UA.
        self.assertIsNone(leer("planta/estacion_b/caudal")[0].Value.Value)

    def test_valor_de_otro_tipo_se_descarta(self):
        antes = self.salida.health()["descartadas"]
        self.nucleo.emitir(senal("planta/estacion_a/marcha", 3.7))
        self.assertTrue(esperar(lambda: self.salida.health()["descartadas"] == antes + 1))

    def test_solo_lectura(self):
        async def escribir():
            async with Client(f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/") as c:
                idx = await c.get_namespace_index(URI)
                await c.get_node(ua.NodeId("planta/estacion_a/nivel", idx)).write_value(99.0)
        with self.assertRaises(ua.UaStatusCodeError):
            asyncio.run(escribir())


if __name__ == "__main__":
    unittest.main()
