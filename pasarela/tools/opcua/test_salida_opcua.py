"""Pruebas de la salida OPC UA sin broker ni PLC: python test_salida_opcua.py

Necesita las dependencias de pasarela/requirements.txt (asyncua, paho-mqtt).
"""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "outputs"))

from asyncua import Client, ua  # noqa: E402

import nucleo_mqtt as N  # noqa: E402
from opcua import SalidaOpcua  # noqa: E402

PUERTO = 48410
URI = "urn:pruebas:pasarela"


def senal(path="planta/estacion_a/nivel", value=1.5, quality="GOOD", unit="m", plc_id=1, ts=1765000000000):
    return N.Signal(path=path, value=value, ts_origin=ts, ts_rx=ts + 5, quality=quality, unit=unit, plc_id=plc_id)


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
        return {"bus_conectado": True}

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


class TestNucleoMqtt(unittest.TestCase):
    """Lógica del núcleo remoto llamando a sus callbacks como lo haría paho."""

    def setUp(self):
        self.n = N.NucleoMqtt({"prefijo": "pasarela/senal", "tema_estado": "pasarela/estado/adquisicion"})
        self.recibidas = []
        self.n.subscribe(self.recibidas.append)

    def mensaje(self, s, tema=None):
        self.n._al_mensaje(None, None, SimpleNamespace(topic=tema or f"pasarela/senal/{s.path}",
                                                       payload=N.signal_a_json(s)))

    def estado(self, texto):
        self.n._al_mensaje(None, None, SimpleNamespace(topic="pasarela/estado/adquisicion", payload=texto.encode()))

    def test_ida_y_vuelta_json(self):
        s = senal(value=True)
        self.assertEqual(N.signal_desde_json(N.signal_a_json(s)), s)

    def test_rechaza_mensajes_malos(self):
        for malo in (b"no json", b"[]", b'{"path":"a/b","value":"x","ts_origin":1,"ts_rx":1,"quality":"GOOD","plc_id":1}',
                     b'{"path":"a/b","value":1,"ts_origin":1,"ts_rx":1,"quality":"good","plc_id":1}',
                     b'{"path":"a//b","value":1,"ts_origin":1,"ts_rx":1,"quality":"GOOD","plc_id":1}',
                     b'{"path":"a/b","value":1,"ts_origin":true,"ts_rx":1,"quality":"GOOD","plc_id":1}'):
            with self.assertRaises(N.MensajeInvalido, msg=malo):
                N.signal_desde_json(malo)

    def test_tema_distinto_del_path_se_rechaza(self):
        self.mensaje(senal(), tema="pasarela/senal/otra/cosa")
        self.assertEqual(self.n.health()["rechazados"], 1)
        self.assertEqual(self.recibidas, [])

    def test_publicador_offline_pasa_todo_a_bad(self):
        self.mensaje(senal())
        self.estado("offline")
        self.assertEqual(self.recibidas[-1].quality, "BAD")
        self.mensaje(senal(value=2.0))  # mientras siga offline, lo que llegue retenido es BAD
        self.assertEqual(self.n.snapshot()["planta/estacion_a/nivel"].quality, "BAD")
        self.estado("online")
        self.mensaje(senal(value=3.0))
        self.assertEqual(self.n.snapshot()["planta/estacion_a/nivel"].quality, "GOOD")

    def test_perder_broker_pasa_todo_a_bad(self):
        self.n._bus_conectado = True
        self.mensaje(senal())
        self.n._al_desconectar(None, None, None, "prueba", None)
        self.assertEqual(self.n.snapshot()["planta/estacion_a/nivel"].quality, "BAD")
        self.assertFalse(self.n.health()["bus_conectado"])

    def test_suscriptor_roto_no_afecta_a_otros(self):
        self.n.subscribe(lambda s: 1 / 0)
        otro = []
        self.n.subscribe(otro.append)
        self.mensaje(senal())
        self.assertEqual(len(otro), 1)
        self.assertEqual(self.n.health()["errores_suscriptor"], 1)


if __name__ == "__main__":
    unittest.main()
