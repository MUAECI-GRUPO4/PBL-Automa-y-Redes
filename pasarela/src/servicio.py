#!/usr/bin/env python3
"""Pasarela como servicio: núcleo + conector de varios PLC + las salidas que diga el fichero de configuración.

    PLC 1..4 ─UDP 5000─► acq/udp_multi.py ─ingest─► núcleo ─┬─► outputs/mqtt.py   ─► Mosquitto ─► alimentador
                                                            ├─► outputs/opcua.py  (4840)
                                                            └─► outputs/modbus.py (502)

Todo lo decide un fichero INI (A4), sin opciones en la línea de órdenes salvo su ruta:
  - [adquisicion]  qué conector y qué PLC (plcs.csv, con el fichero de variables de cada uno)
  - [salidas]      qué salidas están activas, y cada [salida.<nombre>] con sus opciones
Cambios en directo (A2, A3): cada `revisar_config_s` se miran las fechas del INI, de plcs.csv y de los ficheros
de variables. Si cambian, se aplica solo lo que ha cambiado, sin parar el servicio ni el núcleo:
  - una salida que se añade se arranca; la que se quita, se para; la que cambia de opciones, se reinicia
  - si cambia la lista de PLC o sus variables, se cambia el conector (unos ms sin recibir) y se olvidan las
    señales de los PLC que ya no están (si no, saldrían para siempre como alarma)
Si el fichero nuevo tiene un error, se registra y se sigue con la configuración anterior.

Dónde corre cada salida: las de [salidas] en_contenedor, en su propio contenedor (src/servicio_salida.py), con los datos
del núcleo por el bus MQTT interno (src/core/bus.py); las demás, aquí, en hilos. En despliegue/ solo se queda aquí la
salida MQTT. Sin `en_contenedor`, todo corre en este proceso y no hace falta broker (pruebas, uso sin Docker).

Una salida que falla no arrastra a las demás: si al arrancar el servicio no se puede cargar (error de sintaxis,
librería que falta), da un error o no termina de arrancar en `arranque_salida_max_s`, se deja fuera, se apunta en
`errores_salida` de /salud y el resto sigue. Lo que no se puede aislar dentro de un proceso es una salida que lo
termine entero: para eso está `en_contenedor`.

Secretos solo por variables de entorno (MQTT_CLAVE, PLC_USUARIO, PLC_CLAVE); en el INI se puede usar ${VAR}.
Salud en HTTP (GET /salud, JSON): la usa la comprobación de salud del contenedor y sirve para diagnosticar.

Uso, desde pasarela/:   python src/servicio.py --config config/pasarela.ini
Para añadir una salida: src/outputs/<protocolo>.py con una función crear(opciones, base), por ejemplo a partir
de src/outputs/plantilla.py, y su nombre en [salidas] activas. Este fichero no se toca (docs/nueva_salida.md).
"""
from __future__ import annotations

import argparse
import configparser
import importlib
import json
import logging
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from acq.udp_multi import ConectorUdpMulti, cargar_plcs  # noqa: E402
from core.bus import PublicadorBus  # noqa: E402
from core.nucleo import Nucleo, estacion_de  # noqa: E402

log = logging.getLogger("pasarela.servicio")


# ---------------------------------------------------------------- salidas
def _salida_mqtt(o: dict, _base: str):
    from outputs.mqtt import SalidaMqtt
    clave = os.environ.get("MQTT_CLAVE")
    if clave is None:
        raise ValueError("falta la variable de entorno MQTT_CLAVE (clave del usuario de Mosquitto)")
    return SalidaMqtt(host=o.get("host", "127.0.0.1"), puerto=int(o.get("puerto", 1883)),
                      usuario=o.get("usuario", "pasarela"), clave=clave,
                      id_cliente=o.get("id_cliente", "pasarela"),
                      periodo_salud_s=float(o.get("periodo_salud_s", 5)))


def _salida_opcua(o: dict, base: str):
    from outputs.opcua import SalidaOpcua
    return SalidaOpcua({**o, **{k: _ruta(base, o[k]) for k in ("pki", "clientes") if k in o}})


def _salida_modbus(o: dict, base: str):
    from outputs.modbus import SalidaModbus
    return SalidaModbus(_ruta(base, o.get("mapa", "modbus_mapa.csv")), host=o.get("host", "0.0.0.0"),
                        puerto=int(o.get("puerto", 502)), max_clientes=int(o.get("max_clientes", 8)),
                        orden_palabras=o.get("orden_palabras", "alta_primero"))


def _salida_tcp(o: dict, _base: str):
    from outputs.tcp import SalidaTcp            # tarea 2.8 (PR #10)
    return SalidaTcp(o)


# Las salidas hechas antes de la plantilla, que no tienen crear(). Las nuevas se encuentran solas (fabrica()).
FABRICAS = {"mqtt": _salida_mqtt, "opcua": _salida_opcua, "modbus": _salida_modbus, "tcp": _salida_tcp}


def fabrica(nombre: str):
    """Función que crea la salida `nombre`: la de FABRICAS o crear() de src/outputs/<nombre>.py.
    ValueError si no existe ese módulo o no tiene crear()."""
    if nombre in FABRICAS:
        return FABRICAS[nombre]
    if not nombre.isidentifier():
        raise ValueError(f"nombre de salida no válido: {nombre!r}")
    try:
        modulo = importlib.import_module(f"outputs.{nombre}")
    except ModuleNotFoundError as e:
        if e.name != f"outputs.{nombre}":
            raise ValueError(f"la salida {nombre} necesita {e.name}, que no está instalado") from None
        raise ValueError(f"salida desconocida: {nombre} (no existe src/outputs/{nombre}.py)") from None
    except (Exception, SystemExit) as e:        # error de sintaxis, fallo o sys.exit() al importar
        raise ValueError(f"la salida {nombre} no se puede cargar: {type(e).__name__}: {e}") from e
    if not callable(getattr(modulo, "crear", None)):
        raise ValueError(f"src/outputs/{nombre}.py no tiene la función crear(opciones, base)")
    return modulo.crear


# ---------------------------------------------------------------- configuración
def _ruta(base: str, ruta: str) -> str:
    return ruta if os.path.isabs(ruta) else os.path.normpath(os.path.join(base, ruta))


def con_limite(fn, segundos: float, cancelar: threading.Event | None = None, al_llegar_tarde=None):
    """Ejecuta fn() y devuelve su resultado, sin esperar más de `segundos` (ni más allá de `cancelar`).
    Python no puede matar un hilo: si fn() se queda colgada, su hilo se abandona. Si termina después, se llama a
    al_llegar_tarde(resultado) para deshacer lo que haya hecho."""
    resultado: dict = {}
    hecho, abandonado, lock = threading.Event(), threading.Event(), threading.Lock()

    def ejecutar():
        try:
            resultado["valor"] = fn()
        except (Exception, SystemExit) as e:
            resultado["error"] = e
        with lock:
            hecho.set()
            tarde = abandonado.is_set()
        if tarde and "valor" in resultado and al_llegar_tarde:
            try:
                al_llegar_tarde(resultado["valor"])
            except Exception:
                log.exception("fallo deshaciendo una operación que terminó tarde")

    threading.Thread(target=ejecutar, name="con_limite", daemon=True).start()
    fin = time.monotonic() + segundos
    while not hecho.wait(0.1):
        if time.monotonic() >= fin or (cancelar is not None and cancelar.is_set()):
            with lock:
                if not hecho.is_set():
                    abandonado.set()
                    raise TimeoutError(f"no ha terminado en {segundos:g} s")
    if "error" in resultado:
        raise resultado["error"]
    return resultado["valor"]


def leer_config(ruta: str, estricta: bool = True, solo: str | None = None) -> dict:
    """INI -> dict con lo que usa el servicio. Lanza ValueError con un mensaje claro si algo falta o no vale.
    `estricta` (cambios en directo): también si alguna salida no se puede cargar, y así se mantiene la configuración
    anterior. Al arrancar no hay anterior: esa salida se queda fuera y las demás arrancan.
    `solo`: la única salida que interesa, en el contenedor de una salida (servicio_salida.py)."""
    cp = configparser.ConfigParser(interpolation=None)
    if not cp.read(ruta, encoding="utf-8"):
        raise ValueError(f"no se puede leer {ruta}")
    base = os.path.dirname(os.path.abspath(ruta))

    def seccion(nombre):
        return {k: os.path.expandvars(v) for k, v in cp[nombre].items()} if cp.has_section(nombre) else {}

    general, adq = seccion("pasarela"), seccion("adquisicion")
    if adq.get("conector", "udp_multi") != "udp_multi":
        raise ValueError(f"conector de adquisición desconocido: {adq.get('conector')!r} (hay: udp_multi)")
    def lista(clave):
        return [s.strip() for s in seccion("salidas").get(clave, "").split(",") if s.strip()]

    activas, aparte = lista("activas"), lista("en_contenedor")
    # La pasarela ejecuta las que no tienen contenedor propio; el contenedor de una salida, solo la suya
    propias = [n for n in activas if (n == solo if solo else n not in aparte)]
    limite = float(general.get("arranque_salida_max_s", 20))
    if estricta:
        for nombre in propias:
            try:
                con_limite(lambda n=nombre: fabrica(n), limite)
            except TimeoutError as e:
                raise ValueError(f"la salida {nombre} no se puede cargar: {e}") from None
    plcs = _ruta(base, adq.get("plcs", "plcs.csv"))
    confs = cargar_plcs(plcs)
    return {
        "base": base,
        "log_level": general.get("log_level", "INFO").upper(),
        "tiempo_max_ms": int(general.get("tiempo_max_ms", 1000)),
        "puerto_salud": int(general.get("puerto_salud", 8000)),
        "revisar_s": float(general.get("revisar_config_s", 2)),
        "arranque_salida_max_s": limite,
        "adquisicion": {"plcs": plcs, "host": adq.get("host", "0.0.0.0"), "puerto": int(adq.get("puerto", 5000)),
                        "periodo_ms": int(adq.get("periodo_ms", 100))},
        "confs_plc": confs,
        "salidas": {n: seccion(f"salida.{n}") for n in propias},
        "en_contenedor": [n for n in activas if n in aparte],
        "bus": seccion("bus") if aparte else None,
    }


def ficheros_vigilados(ruta_ini: str, conf: dict | None) -> list[str]:
    rutas = [ruta_ini]
    if conf:
        rutas.append(conf["adquisicion"]["plcs"])
        rutas += [c.variables for c in conf["confs_plc"] if c.variables]
        rutas += [_ruta(conf["base"], o["mapa"]) for o in conf["salidas"].values() if "mapa" in o]
    return rutas


def huella(rutas: list[str]) -> tuple:
    def fecha(r):
        try:
            return os.stat(r).st_mtime_ns
        except OSError:
            return None
    return tuple((r, fecha(r)) for r in rutas)


# ---------------------------------------------------------------- servicio
class ErrorFatal(Exception):
    """Error al aplicar un cambio que termina el servicio, en vez de seguir con la configuración anterior."""


class Servicio:
    def __init__(self, ruta_ini: str):
        self.ruta_ini = ruta_ini
        self.conf: dict | None = None
        self.nucleo: Nucleo | None = None
        self.conector: ConectorUdpMulti | None = None
        self._clave_adq = None
        self.bus: PublicadorBus | None = None                 # si hay salidas en otros contenedores
        self.salidas: dict[str, tuple[object, tuple]] = {}    # nombre -> (salida, opciones con que arrancó)
        self.errores_salida: dict[str, str] = {}
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self.inicio = time.time()
        self.recargas = 0
        self.error_config: str | None = None

    def _leer(self, estricta: bool = True) -> dict:
        return leer_config(self.ruta_ini, estricta)

    # --- ciclo de vida ---
    def arrancar(self) -> None:
        conf = self._leer(estricta=False)    # sin INI o sin PLC válidos no hay nada que arrancar
        # antes de arrancar nada: un cambio hecho mientras arrancan las salidas también se aplica
        self._vista = huella(ficheros_vigilados(self.ruta_ini, conf))
        logging.getLogger().setLevel(conf["log_level"])
        self.nucleo = Nucleo(tiempo_max_ms=conf["tiempo_max_ms"], perdidos=self._perdidos)
        self.nucleo.start()
        self._http = crear_http(self, conf["puerto_salud"])      # antes que las salidas: /salud dice cuál falla
        threading.Thread(target=self._http.serve_forever, name="salud_http", daemon=True).start()
        if conf["bus"] is not None:
            b = conf["bus"]
            self.bus = PublicadorBus(self.nucleo, b.get("host", "127.0.0.1"), int(b.get("puerto", 1883)),
                                     b.get("usuario", "pasarela"), os.environ.get("MQTT_CLAVE", ""))
            self.bus.start()
        self._aplicar(conf)
        log.info("servicio en marcha: salud en http://0.0.0.0:%d/salud", conf["puerto_salud"])

    def ejecutar(self) -> None:
        vista = self._vista
        while not self._parar.wait(self.conf["revisar_s"] if self.conf else 2):
            ahora = huella(ficheros_vigilados(self.ruta_ini, self.conf))
            if ahora == vista:
                continue
            vista = ahora
            log.info("la configuración ha cambiado: se aplica en directo")
            try:
                self._aplicar(self._leer())
                self.error_config = None
                self.recargas += 1
            except ErrorFatal:
                raise
            except Exception as e:                  # se sigue con la configuración anterior
                self.error_config = str(e)
                log.error("configuración nueva no válida, se mantiene la anterior: %s", e)
            vista = huella(ficheros_vigilados(self.ruta_ini, self.conf))

    def parar(self, *_):
        self._parar.set()

    def detener(self) -> None:
        log.info("parando el servicio")
        if getattr(self, "_http", None):
            self._http.shutdown()
            self._http.server_close()
        if self.conector:
            self.conector.stop()
        for nombre in list(self.salidas):
            self._parar_salida(nombre)
        if self.bus:
            self.bus.stop()
        if self.nucleo:
            self.nucleo.stop()

    # --- aplicar una configuración ---
    def _aplicar(self, conf: dict) -> None:
        logging.getLogger().setLevel(conf["log_level"])
        self.nucleo.tiempo_max_ms = conf["tiempo_max_ms"]
        self._aplicar_adquisicion(conf)
        self._aplicar_salidas(conf)
        self.conf = conf

    def _aplicar_adquisicion(self, conf: dict) -> None:
        clave = (tuple(conf["confs_plc"]), tuple(sorted(conf["adquisicion"].items())),
                 huella([c.variables for c in conf["confs_plc"] if c.variables]))
        if clave == self._clave_adq:
            return
        nuevo = crear_conector(conf)
        antes = {c.estacion for c in self.conf["confs_plc"]} if self.conf else set()
        ahora = {c.estacion for c in conf["confs_plc"]}
        if self.conector:
            self.conector.stop()                    # libera el puerto 5000 para el nuevo
        try:
            nuevo.start(self.nucleo.ingest)
        except Exception:
            if self.conector:                       # vuelve a arrancar el anterior: mejor eso que nada
                viejo = crear_conector(self.conf)
                viejo.start(self.nucleo.ingest)
                self.conector = viejo
            raise
        with self._lock:
            self.conector = nuevo
        self._clave_adq = clave
        for estacion in antes - ahora:
            olvidar_estacion(self.nucleo, estacion)
        for ses in nuevo.sesiones.values():         # señales quitadas o renombradas: no pueden quedar en alarma
            olvidar_senales(self.nucleo, ses.estacion, conservar=ses.paths())
        for c in conf["confs_plc"]:
            declarar_plc(self.nucleo, c.estacion, c.plc_id)
        if antes:
            log.info("PLC: %s (añadidos: %s; quitados: %s)", ", ".join(sorted(ahora)),
                     ", ".join(sorted(ahora - antes)) or "ninguno", ", ".join(sorted(antes - ahora)) or "ninguno")

    def _aplicar_salidas(self, conf: dict) -> None:
        for nombre in [n for n in self.errores_salida if n not in conf["salidas"]]:
            del self.errores_salida[nombre]
        for nombre in [n for n in self.salidas if n not in conf["salidas"]]:
            self._parar_salida(nombre)
            log.info("salida %s desactivada", nombre)
        for nombre, opciones in conf["salidas"].items():
            actual = self.salidas.get(nombre)
            # con la fecha de su tabla: un cambio dentro del mapa de Modbus también la reinicia
            clave = (opciones, huella([_ruta(conf["base"], opciones["mapa"])] if "mapa" in opciones else []))
            if actual and actual[1] == clave:
                continue
            if actual:
                self._parar_salida(nombre)
                log.info("salida %s: opciones cambiadas, se reinicia", nombre)

            def crear_y_arrancar(nombre=nombre, opciones=opciones):
                salida = fabrica(nombre)(opciones, conf["base"])
                salida.start(self.nucleo)
                return salida

            try:
                salida = con_limite(crear_y_arrancar, conf["arranque_salida_max_s"], self._parar,
                                    al_llegar_tarde=lambda s: s.stop())
            except (Exception, SystemExit) as e:     # una salida que no arranca no tumba a las demás
                self.errores_salida[nombre] = str(e)
                log.error("la salida %s no arranca: %s", nombre, e)
                continue
            self.errores_salida.pop(nombre, None)
            self.salidas[nombre] = (salida, clave)
            log.info("salida %s activa", nombre)

    def _parar_salida(self, nombre: str) -> None:
        salida, _ = self.salidas.pop(nombre)
        try:
            con_limite(salida.stop, 15)
        except TimeoutError:
            log.error("la salida %s no termina de parar: se abandona", nombre)
        except (Exception, SystemExit):
            log.exception("fallo parando la salida %s", nombre)

    # --- salud ---
    def _perdidos(self) -> dict:
        with self._lock:
            return self.conector.perdidos() if self.conector else {}

    def salud(self) -> dict:
        with self._lock:
            conector = self.conector
        salud = self.nucleo.health() if self.nucleo else {}
        cont_salidas = {nombre: contadores_de(salida) for nombre, (salida, _) in list(self.salidas.items())}
        errores = dict(self.errores_salida)
        vistas = self.bus.salidas() if self.bus else {}
        for nombre in (self.conf or {}).get("en_contenedor", []):      # lo que cuenta cada contenedor por el bus
            d = vistas.get(nombre, {})
            if d.get("conectada") and d.get("activa"):
                cont_salidas[nombre] = d.get("contadores") or {}
            if d.get("error"):
                errores[nombre] = d["error"]
            elif not d.get("conectada"):
                errores[nombre] = f"sin conexión con su contenedor (salida-{nombre})"
            elif not d.get("activa"):
                errores[nombre] = "arrancando"
        return {
            "activo_desde": int(self.inicio), "recargas_config": self.recargas, "error_config": self.error_config,
            "adquisicion": conector.contadores() if conector else None,
            "salidas_activas": sorted(cont_salidas), "errores_salida": errores,
            "contadores_salidas": cont_salidas, **salud,
        }


def contadores_de(salida) -> dict:
    fn = getattr(salida, "contadores", None) or getattr(salida, "health", None)
    try:
        return fn() if fn else {}
    except Exception as e:
        return {"error": str(e)}


def crear_conector(conf: dict) -> ConectorUdpMulti:
    a = conf["adquisicion"]
    return ConectorUdpMulti(conf["confs_plc"], puerto=a["puerto"], host=a["host"], periodo_ms=a["periodo_ms"])


def olvidar_estacion(nucleo: Nucleo, estacion: str) -> None:
    """Borra del núcleo las señales de un PLC que ya no está configurado. Usa atributos internos del núcleo:
    pendiente de proponer un método en el contrato (docs/contrato_nucleo.md)."""
    with nucleo._lock:
        for p in [p for p in nucleo._ultimo if estacion_de(p) == estacion]:
            for d in (nucleo._ultimo, nucleo._intervalo, nucleo._maximo):
                d.pop(p, None)
            nucleo._caducadas.discard(p)
        nucleo._plc_id.pop(estacion, None)
        nucleo._recibidos.pop(estacion, None)
    log.info("señales de %s olvidadas", estacion)


def olvidar_senales(nucleo: Nucleo, estacion: str, conservar: set) -> None:
    """Borra del núcleo las señales de `estacion` que ya no se piden al PLC. Mismo aviso que olvidar_estacion."""
    with nucleo._lock:
        sobran = [p for p in nucleo._ultimo if estacion_de(p) == estacion and p not in conservar]
        for p in sobran:
            for d in (nucleo._ultimo, nucleo._intervalo, nucleo._maximo):
                d.pop(p, None)
            nucleo._caducadas.discard(p)
    if sobran:
        log.info("%s: %d señales que ya no se piden, olvidadas", estacion, len(sobran))


def declarar_plc(nucleo: Nucleo, estacion: str, plc_id: int) -> None:
    """Para que un PLC configurado que aún no envía nada salga en health() como fuera de línea."""
    with nucleo._lock:
        nucleo._plc_id.setdefault(estacion, plc_id)


def crear_http(servicio: Servicio, puerto: int) -> ThreadingHTTPServer:
    class Manejador(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.rstrip("/") not in ("/salud", ""):
                self.send_error(404)
                return
            cuerpo = json.dumps(servicio.salud(), default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *_):
            pass                                    # la comprobación de salud llama cada pocos segundos

    srv = ThreadingHTTPServer(("0.0.0.0", puerto), Manejador)
    srv.daemon_threads = True
    return srv


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("PASARELA_CONFIG", "config/pasarela.ini"),
                    help="fichero INI (env PASARELA_CONFIG)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    servicio = Servicio(a.config)
    signal.signal(signal.SIGTERM, servicio.parar)
    signal.signal(signal.SIGINT, servicio.parar)
    try:
        servicio.arrancar()
    except Exception as e:
        log.error("no se puede arrancar: %s", e)
        servicio.detener()
        sys.exit(1)
    try:
        servicio.ejecutar()
    finally:
        servicio.detener()


if __name__ == "__main__":
    main()
