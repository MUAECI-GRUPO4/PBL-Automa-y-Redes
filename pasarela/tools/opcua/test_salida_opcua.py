"""Pruebas de la salida OPC UA con un núcleo falso: python test_salida_opcua.py

Necesita las dependencias de pasarela/requirements.txt (asyncua).
"""
import asyncio
import os
import shutil
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "outputs"))

from asyncua import Client, ua  # noqa: E402
from asyncua.crypto.security_policies import (SecurityPolicyAes256Sha256RsaPss,  # noqa: E402
                                              SecurityPolicyBasic256Sha256)

from opcua import SalidaOpcua  # noqa: E402
from opcua_seguridad import asegurar_certificado  # noqa: E402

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
                                  "periodo_estado_s": "0.2", "seguridad": "ninguna"})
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

    def test_el_nombre_admin_no_da_permiso_de_escritura(self):
        """asyncua da el papel de administrador a quien diga llamarse admin: la salida no lo permite (O1)."""
        async def escribir():
            c = Client(f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/")
            c.set_user("admin")
            async with c:
                idx = await c.get_namespace_index(URI)
                await c.get_node(ua.NodeId("planta/estacion_a/nivel", idx)).write_value(99.0)
        with self.assertRaises(ua.UaError):
            asyncio.run(escribir())
        self.assertNotEqual(leer("planta/estacion_a/nivel")[0].Value.Value, 99.0)

    def test_unidades(self):
        async def propiedades(path):
            async with Client(f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/") as c:
                idx = await c.get_namespace_index(URI)
                hijos = await c.get_node(ua.NodeId(path, idx)).get_properties()
                return {(await h.read_browse_name()).Name: await h.read_value() for h in hijos}
        p = "planta/estacion_c/temperatura"
        self.nucleo.emitir(senal(p, 20.5, unit="°C"))
        self.assertTrue(esperar(lambda: p in self.salida._nodos))
        props = asyncio.run(propiedades(p))
        self.assertEqual(props["Unidad"], "°C")
        self.assertEqual(props["EngineeringUnits"].DisplayName.Text, "°C")
        self.assertEqual(props["EngineeringUnits"].UnitId, 4408652)        # "CEL", tabla UNECE de la OPC Foundation
        self.nucleo.emitir(senal(p, 21.5, unit="piezas"))                   # cambia en directo y no está en la tabla
        self.assertTrue(esperar(lambda: asyncio.run(propiedades(p))["Unidad"] == "piezas"))
        props = asyncio.run(propiedades(p))
        self.assertEqual((props["EngineeringUnits"].DisplayName.Text, props["EngineeringUnits"].UnitId), ("piezas", -1))
        self.nucleo.emitir(senal(p, 22.5, unit=""))
        self.assertTrue(esperar(lambda: "EngineeringUnits" not in asyncio.run(propiedades(p))))


class TestSeguridad(unittest.TestCase):
    """Servidor y clientes reales, con certificados creados en una carpeta temporal."""
    PUERTO = 48411
    URL = f"opc.tcp://127.0.0.1:{PUERTO}/pasarela/"
    NIVEL = "planta/estacion_a/nivel"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pki = Path(self.tmp.name)
        (self.pki / "clientes").mkdir()
        self.nucleo = NucleoFalso([senal()])
        self.salida = SalidaOpcua({"endpoint": self.URL, "uri_espacio": URI, "pki": str(self.pki)})
        self.salida.start(self.nucleo)
        self.addCleanup(self.salida.stop)

    def cliente(self, nombre="a", uri="urn:pruebas:cliente", admitir=False):
        cert, clave = self.pki / "mios" / f"{nombre}.der", self.pki / "mios" / f"{nombre}_clave.pem"
        asegurar_certificado(cert, clave, uri, f"Cliente {nombre}", ["localhost"], servidor=False)
        if admitir:
            shutil.copy(cert, self.pki / "clientes")
        return cert, clave

    def leer(self, cert, clave, politica=SecurityPolicyBasic256Sha256, uri="urn:pruebas:cliente", escribir=None,
             sin_declarar=False):
        async def _leer():
            c = Client(self.URL, timeout=3)
            c.application_uri = uri
            await c.set_security(politica, str(cert), str(clave), mode=ua.MessageSecurityMode.SignAndEncrypt)
            if sin_declarar:                       # cliente malicioso: no declara su certificado en CreateSession
                original = c.uaclient.create_session

                async def sin_certificado(params):
                    params.ClientCertificate = None
                    return await original(params)
                c.uaclient.create_session = sin_certificado
            async with c:
                idx = await c.get_namespace_index(URI)
                nodo = c.get_node(ua.NodeId(self.NIVEL, idx))
                if escribir is not None:
                    await nodo.write_value(escribir)
                return await nodo.read_value()
        return asyncio.run(_leer())

    def test_cliente_admitido_lee_y_no_escribe(self):
        c = self.cliente(admitir=True)
        for politica in (SecurityPolicyBasic256Sha256, SecurityPolicyAes256Sha256RsaPss):
            self.assertEqual(self.leer(*c, politica), 1.5)
        with self.assertRaises(ua.UaStatusCodeError):
            self.leer(*c, escribir=99.0)
        self.assertEqual(self.leer(*c), 1.5)
        self.assertEqual(self.salida.contadores()["clientes_no_admitidos"], 0)

    def test_desconocido_se_rechaza_y_se_admite_sin_reiniciar(self):
        c = self.cliente()
        with self.assertRaises(ua.uaerrors.BadCertificateUntrusted):
            self.leer(*c)
        copias = list((self.pki / "rechazados").iterdir())
        self.assertEqual(len(copias), 1)
        shutil.copy(copias[0], self.pki / "clientes")                         # aprobarlo
        self.assertEqual(self.leer(*c), 1.5)
        (self.pki / "clientes" / copias[0].name).unlink()                     # y retirarlo
        with self.assertRaises(ua.uaerrors.BadCertificateUntrusted):
            self.leer(*c)

    def test_no_vale_omitir_el_certificado_al_crear_la_sesion(self):
        with self.assertRaises(ua.UaError):
            self.leer(*self.cliente(), sin_declarar=True)
        self.assertGreater(self.salida.contadores()["clientes_no_admitidos"], 0)

    def test_sin_cifrar_no_se_abre_sesion(self):
        async def forzar():
            """Como un cliente propio que no mira los endpoints: canal sin seguridad y sesión."""
            c = Client(self.URL, timeout=3)
            await c.connect_socket()
            try:
                await c.send_hello()
                await c.open_secure_channel()
                endpoints = await c.get_endpoints()
                modos = {e.SecurityMode for e in endpoints}
                try:
                    await c.create_session()
                except ua.UaError as e:
                    if "endpoint" not in str(e).lower():
                        return modos, e
                try:
                    await c.activate_session()
                except (ua.UaError, TypeError, AttributeError) as e:
                    return modos, e
                return modos, None
            finally:
                c.disconnect_socket()
        modos, error = asyncio.run(forzar())
        self.assertEqual(modos, {ua.MessageSecurityMode.SignAndEncrypt})
        self.assertIsInstance(error, ua.uaerrors.BadUserAccessDenied)

    def test_uri_que_no_es_la_del_certificado(self):
        with self.assertRaises(ua.uaerrors.BadCertificateUriInvalid):
            self.leer(*self.cliente(admitir=True), uri="urn:otra:aplicacion")

    def test_firmado_por_un_admitido_no_basta(self):
        """Los autofirmados de OPC UA van marcados como CA: un cliente admitido no puede admitir a otros."""
        self.cliente("a", admitir=True)
        with self.assertRaises(ua.uaerrors.BadCertificateUntrusted):
            self.leer(*self.cliente("b"))

    def test_clave_privada_protegida_y_certificado_estable(self):
        clave = self.pki / "servidor_clave.pem"
        if os.name == "posix":
            self.assertEqual(clave.stat().st_mode & 0o777, 0o600)
        antes = (self.pki / "servidor.der").read_bytes()
        self.salida.stop()
        otra = SalidaOpcua({"endpoint": self.URL, "uri_espacio": URI, "pki": str(self.pki)})
        otra.start(self.nucleo)
        otra.stop()
        self.assertEqual((self.pki / "servidor.der").read_bytes(), antes)


if __name__ == "__main__":
    unittest.main()
