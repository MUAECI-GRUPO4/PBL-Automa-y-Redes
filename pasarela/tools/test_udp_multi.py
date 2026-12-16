"""Pruebas del conector de varios PLC por un socket. Desde pasarela/tools: python -m unittest test_udp_multi

Sin PLC: cada PLC falso escucha en su propia IP de loopback (127.0.0.2, 127.0.0.3...), guarda los 'PS' como
FB_Telemetria y envía 'PD' a la IP y puerto fijos de la pasarela, que aquí es 127.0.0.1. Con el núcleo real
(src/core/nucleo.py) se prueba también la entrega al núcleo; sin él, esa prueba se salta.
"""
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import dataclass

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "..", "src"))

from acq.udp_multi import (ConectorUdpMulti, ConfigPlc, cargar_plcs, credenciales_de_entorno,  # noqa: E402
                           leer_variables, path_de)

try:
    from core.nucleo import Nucleo  # noqa: E402
    NUCLEO_REAL = True
except ImportError:
    NUCLEO_REAL = False

AREA_I, AREA_DB = 0x81, 0x84


@dataclass(frozen=True)
class Senal:
    path: str
    value: object
    ts_origin: int
    ts_rx: int
    quality: str
    unit: str
    plc_id: int


class PlcFalso:
    """Lo que hace FB_Telemetria: guarda las suscripciones de los 'PS' y responde con 'PD' a la pasarela."""

    def __init__(self, ip, puerto=0, pasarela=None):
        self.ip, self.pasarela = ip, pasarela
        self.memoria = {}                 # (area, db) -> bytearray
        self.subs = {}                    # id -> (area, db, byte, bit, largo)
        self.ps_recibidos = 0
        self.seq = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((ip, puerto))
        self.puerto = self.sock.getsockname()[1]
        self.sock.settimeout(0.05)
        self._parar = threading.Event()
        self._hilo = threading.Thread(target=self._escuchar, daemon=True)
        self._hilo.start()

    def _escuchar(self):
        while not self._parar.is_set():
            try:
                d, origen = self.sock.recvfrom(2048)
            except OSError:
                continue
            if d[:3] != b"PS\x01":
                continue
            self.ps_recibidos += 1
            for i in range(d[3]):
                ident, area, db, byte, bit, largo, _periodo = struct.unpack(">BBHHBBH", d[4 + 10 * i:14 + 10 * i])
                self.subs[ident] = (area, db, byte, bit, largo)

    def enviar(self, seq=None, marca=None, errores=()):
        """Un 'PD' con todas las suscripciones. errores: ids que salen con error de lectura."""
        self.seq = self.seq + 1 if seq is None else seq
        marca = int(time.time() * 1000) if marca is None else marca
        filas = b""
        for ident, (area, db, byte, bit, largo) in sorted(self.subs.items()):
            zona = self.memoria.get((area, db))
            if ident in errores or zona is None:
                filas += bytes([ident, 1, max(1, largo)]) + bytes(max(1, largo))
            elif largo == 0:
                filas += bytes([ident, 0, 1, (zona[byte] >> bit) & 1])
            else:
                filas += bytes([ident, 0, largo]) + bytes(zona[byte:byte + largo])
        datos = b"PD\x01\x00" + struct.pack(">IQH", self.seq, marca, len(self.subs)) + filas
        self.sock.sendto(datos, self.pasarela)
        return marca

    def cerrar(self):
        self._parar.set()
        self._hilo.join(timeout=1)
        self.sock.close()


def esperar(cond, segundos=3.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.01)
    return False


def fichero(texto):
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
    f.write(texto)
    f.close()
    return f.name


class Base(unittest.TestCase):
    def setUp(self):
        self.recibidas = []
        self._lock = threading.Lock()
        self.ficheros = [fichero("IB0=100\nmarcha = DB8.DBX2.1 = 100\n"),
                         fichero("DB8.DBB0\ntiempo = DB8.DBD4:real =\nDB8.DBW8:int\n")]
        # Como en la planta: todos los PLC en el MISMO puerto, cada uno en su IP, y la pasarela en otra IP.
        self.out = PlcFalso("127.0.0.2")
        self.puerto_plc = self.out.puerto
        self.back = PlcFalso("127.0.0.3", self.puerto_plc)
        self.conector = ConectorUdpMulti(
            [ConfigPlc("out", 4, "127.0.0.2", self.ficheros[0]),
             ConfigPlc("backcover", 2, "127.0.0.3", self.ficheros[1])],
            puerto=0, host="127.0.0.1", puerto_plc=self.puerto_plc, renovar_s=0.2, signal_cls=Senal,
            credenciales={})
        self.conector.start(self._sink)
        self.out.pasarela = self.back.pasarela = ("127.0.0.1", self.conector.puerto)
        self.out.memoria[(AREA_I, 0)] = bytearray([0b10000001])
        self.out.memoria[(AREA_DB, 8)] = bytearray([0, 0, 0b10, 0])
        self.back.memoria[(AREA_DB, 8)] = bytearray([7, 0, 0, 0]) + bytearray(struct.pack(">f", 12.5)) + \
            bytearray(struct.pack(">h", -20))
        self.assertTrue(esperar(lambda: len(self.out.subs) == 2 and len(self.back.subs) == 3), "no llegaron los PS")

    def tearDown(self):
        self.conector.stop()
        self.out.cerrar()
        self.back.cerrar()
        for f in self.ficheros:
            os.unlink(f)

    def _sink(self, s):
        with self._lock:
            self.recibidas.append(s)

    def de(self, path):
        with self._lock:
            return [s for s in self.recibidas if s.path == path]


class TestConector(Base):
    def test_cada_plc_recibe_sus_suscripciones(self):
        self.assertEqual(sorted(self.out.subs.values()), [(AREA_I, 0, 0, 0, 1), (AREA_DB, 8, 2, 1, 0)])
        self.assertEqual(len(self.back.subs), 3)

    def test_datos_de_dos_plc_por_el_mismo_socket(self):
        marca_out = self.out.enviar()
        marca_back = self.back.enviar()
        self.assertTrue(esperar(lambda: len(self.recibidas) == 5))
        ib0 = self.de("cplab/out/ib0")[0]
        self.assertEqual((ib0.value, ib0.quality, ib0.plc_id, ib0.ts_origin), (129, "GOOD", 4, marca_out))
        self.assertIs(self.de("cplab/out/marcha")[0].value, True)                    # alias del fichero
        self.assertEqual(self.de("cplab/backcover/db8/dbb0")[0].value, 7)
        self.assertEqual(self.de("cplab/backcover/tiempo")[0].value, 12.5)            # real
        self.assertEqual(self.de("cplab/backcover/db8/dbw8_int")[0].value, -20)       # int con signo
        self.assertTrue(all(s.plc_id == 2 and s.ts_origin == marca_back
                            for s in self.recibidas if "/backcover/" in s.path))

    def test_rafaga_simultanea_sin_mezclar(self):
        n = 300
        hilos = [threading.Thread(target=lambda p=p: [p.enviar() for _ in range(n)]) for p in (self.out, self.back)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        self.assertTrue(esperar(lambda: len(self.recibidas) == n * 5, 5), len(self.recibidas))
        c = self.conector.contadores()["plcs"]
        self.assertEqual((c["out"]["paquetes"], c["out"]["perdidos"], c["out"]["duplicados"]), (n, 0, 0))
        self.assertEqual((c["backcover"]["paquetes"], c["backcover"]["perdidos"]), (n, 0))
        self.assertEqual(len([s for s in self.recibidas if s.plc_id == 4]), n * 2)
        self.assertTrue(all(s.path.startswith("cplab/out/") for s in self.recibidas if s.plc_id == 4))

    def test_ip_desconocida_se_descarta(self):
        intruso = PlcFalso("127.0.0.9", pasarela=("127.0.0.1", self.conector.puerto))
        try:
            intruso.subs = dict(self.out.subs)
            intruso.memoria = dict(self.out.memoria)
            intruso.enviar()
            self.assertTrue(esperar(lambda: self.conector.contadores()["rechazados_ip"] == 1))
            self.assertEqual(self.recibidas, [])
        finally:
            intruso.cerrar()

    def test_duplicado_se_descarta_y_hueco_se_cuenta(self):
        t = self.out.enviar(seq=10)
        self.out.enviar(seq=10, marca=t)  # duplicado: el mismo datagrama, con la misma hora
        self.out.enviar(seq=13)          # faltan 11 y 12
        self.assertTrue(esperar(lambda: self.conector.contadores()["plcs"]["out"]["paquetes"] == 3))
        c = self.conector.contadores()["plcs"]["out"]
        self.assertEqual((c["descartados"], c["perdidos"]), (1, 2))
        self.assertEqual(len(self.de("cplab/out/ib0")), 2)
        self.assertEqual(self.conector.perdidos(), {"out": 2, "backcover": 0})

    def test_plc_reiniciado_se_recupera_enseguida(self):
        """La secuencia vuelve a 0 con hora nueva: no es un duplicado, aunque no se llegara a 10000 datagramas."""
        self.assertTrue(esperar(lambda: self.out.subs))
        ses = next(s for s in self.conector.sesiones.values() if s.estacion == "out")
        t = int(time.time() * 1000)
        self.out.enviar(seq=277, marca=t)
        self.assertTrue(esperar(lambda: ses.paquetes == 1))
        # un duplicado y un atrasado (misma hora o anterior) se siguen descartando
        self.out.enviar(seq=277, marca=t)
        self.out.enviar(seq=270, marca=t - 700)
        self.assertTrue(esperar(lambda: ses.descartados == 2))
        self.assertEqual(ses.reinicios, 0)
        antes = len(self.recibidas)
        for i in range(3):
            self.out.enviar(seq=i, marca=t + 5000 + 100 * i)
        self.assertTrue(esperar(lambda: ses.paquetes == 6))
        self.assertTrue(esperar(lambda: len(self.recibidas) == antes + 3 * len(self.out.subs)))
        self.assertEqual((ses.reinicios, ses.descartados, ses.perdidos), (1, 2, 0))

    def test_error_de_lectura_repite_el_ultimo_valor_con_bad(self):
        ident_ib0 = [i for i, s in self.out.subs.items() if s[0] == AREA_I][0]
        self.out.enviar(errores={ident_ib0})              # sin valor previo: no se entrega
        self.assertTrue(esperar(lambda: len(self.de("cplab/out/marcha")) == 1))
        self.assertEqual(self.de("cplab/out/ib0"), [])
        self.out.enviar()
        self.out.memoria[(AREA_I, 0)][0] = 5
        self.out.enviar(errores={ident_ib0})
        self.assertTrue(esperar(lambda: len(self.de("cplab/out/ib0")) == 2))
        malo = self.de("cplab/out/ib0")[-1]
        self.assertEqual((malo.value, malo.quality), (129, "BAD"))

    def test_renueva_las_suscripciones(self):
        antes = self.out.ps_recibidos
        self.assertTrue(esperar(lambda: self.out.ps_recibidos >= antes + 2, 2))

    def test_un_plc_apagado_no_afecta_al_otro(self):
        self.back.cerrar()                               # sus 'PS' van a un puerto cerrado (ICMP en Windows)
        time.sleep(0.5)                                  # dos renovaciones contra el PLC apagado
        self.back = PlcFalso("127.0.0.3", self.puerto_plc)   # para tearDown
        self.out.enviar()
        self.assertTrue(esperar(lambda: len(self.de("cplab/out/ib0")) == 1))

    def test_puerto_ocupado_falla_al_arrancar_y_stop_lo_libera(self):
        otro = ConectorUdpMulti([ConfigPlc("x", 9, "127.0.0.4")], puerto=self.conector.puerto, host="127.0.0.1",
                                signal_cls=Senal, credenciales={})
        with self.assertRaises(OSError):
            otro.start(self._sink)
        puerto = self.conector.puerto
        self.conector.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", puerto))
        self.conector.start(self._sink)                  # se puede volver a arrancar

    @unittest.skipUnless(NUCLEO_REAL, "necesita el núcleo real (src/core/nucleo.py)")
    def test_entrega_al_nucleo_real(self):
        from core.nucleo import Signal
        nucleo = Nucleo(plcs={"out": 4, "backcover": 2}, perdidos=self.conector.perdidos)
        self.conector.signal_cls = Signal
        self.conector._sink = nucleo.ingest
        self.out.enviar()
        self.back.enviar()
        self.assertTrue(esperar(lambda: len(nucleo.snapshot()) == 5))
        self.assertEqual(nucleo.get("cplab/backcover/tiempo").value, 12.5)
        self.assertEqual(set(nucleo.health()["plc"]), {"out", "backcover"})


class TestConfig(unittest.TestCase):
    def test_csv_de_plcs(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "plcs.csv")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write("# comentario\nestacion,plc_id,ip,variables\nout,4,172.21.10.1,variables/out.txt\n"
                    "backcover,2,172.21.6.1\n")
        plcs = cargar_plcs(ruta)
        self.assertEqual(plcs[0], ConfigPlc("out", 4, "172.21.10.1", os.path.join(d, "variables", "out.txt")))
        self.assertEqual(plcs[1], ConfigPlc("backcover", 2, "172.21.6.1", None))

    def test_plcs_de_la_pasarela(self):
        plcs = cargar_plcs(os.path.join(AQUI, "..", "config", "plcs.csv"))
        self.assertEqual({p.estacion for p in plcs}, {"out", "backcover"})

    def test_repetidos(self):
        for malos in ([ConfigPlc("a", 1, "1.1.1.1"), ConfigPlc("b", 2, "1.1.1.1")],
                      [ConfigPlc("a", 1, "1.1.1.1"), ConfigPlc("a", 2, "1.1.1.2")],
                      [ConfigPlc("a", 1, "1.1.1.1"), ConfigPlc("b", 1, "1.1.1.2")], []):
            with self.assertRaises(ValueError):
                ConectorUdpMulti(malos, credenciales={})

    def test_fichero_de_variables(self):
        f = fichero("# x\nIB0\nDB8.DBB0=200\nmarcha = DB8.DBX2.1 = \nnivel = DB_App.Nivel = 500 [mm] # y\nMW4 [°C]\n")
        try:
            self.assertEqual(leer_variables(f, 100), [(None, "IB0", 100, ""), (None, "DB8.DBB0", 200, ""),
                                                      ("marcha", "DB8.DBX2.1", 100, ""),
                                                      ("nivel", "DB_App.Nivel", 500, "mm"), (None, "MW4", 100, "°C")])
        finally:
            os.unlink(f)

    def test_path_igual_que_puente_nucleo(self):
        self.assertEqual(path_de("out", "DB_App_out.Etapa_app"), "cplab/out/db_app_out/etapa_app")
        self.assertEqual(path_de("out", "DB2.DBD2:real"), "cplab/out/db2/dbd2_real")
        try:
            from acq.puente_nucleo import path_de as original
        except ImportError:
            return
        for nombre in ("IB0", "%DB8.DBB0", '"DB_App".Nivel', "DB2.DBD2:real"):
            self.assertEqual(path_de("out", nombre), original("out", nombre))

    def test_credenciales(self):
        entorno = {"PLC_USUARIO": "u", "PLC_CLAVE": "c", "PLC_CLAVE_OUT": "otra"}
        self.assertEqual(credenciales_de_entorno(["out", "backcover"], entorno),
                         {"out": ("u", "otra"), "backcover": ("u", "c")})
        self.assertEqual(credenciales_de_entorno(["out"], {}), {})


if __name__ == "__main__":
    unittest.main()
