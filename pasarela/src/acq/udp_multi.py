"""Conector de adquisición de varios PLC por un solo socket UDP (tarea 2.3).

Todos los PLC envían a la misma IP y puerto de la pasarela (Ip_pasarela y Puerto de FB_Telemetria, por defecto
172.21.0.200:5000) y el datagrama 'PD' no dice de qué PLC viene. Por eso hay UN socket en ese puerto y cada
datagrama se reparte por su IP de origen a la sesión de su PLC:

    PLC out       ──PD──┐                                     ┌─► sesión out       ─┐
    PLC backcover ──PD──┼─► socket UDP 5000 ── IP de origen ──┼─► sesión backcover ─┼─► sink(Signal) (núcleo)
    PLC ...       ──PD──┘     ▲                               └─► IP desconocida: se descarta y se cuenta
                              └── cada 2 s, 'PS' a cada PLC con sus suscripciones

- Reutiliza el protocolo de DL sin tocarlo (tools/telemetria/servidor.py): `peticiones()` arma los 'PS',
  `leer_datos()` y `valor()` leen los 'PD', y cada sesión es una `Pasarela` de DL (suscripciones, ranuras,
  secuencia, catálogo por HTTPS). Lo único nuevo es el bucle: un socket para todos los PLC.
- Cumple AcquisitionConnector (contratos.md §2): `start(sink)` y `stop()`. Solo entrega datos; la calidad por
  tiempo la decide el núcleo. Un error de lectura del PLC llega como el último valor con calidad BAD.
- Los datagramas duplicados o desordenados se descartan (contratos.md §3) y se cuentan.
- No escribe nada en los PLC: los 'PS' solo dicen qué direcciones leer (FB_Telemetria lee con PEEK).

La lista de PLC está en un CSV (`cargar_plcs()`), por ejemplo config/plcs.csv:

    estacion,plc_id,ip,variables
    out,4,172.21.10.1,variables/variables_out.txt

`variables` es un fichero con una variable por línea, con el formato de puente_nucleo: "Nombre",
"Nombre=periodo_ms" o "alias = Nombre = periodo_ms", y al final, si la señal la tiene, su unidad entre corchetes:
"fuerza = DB40.DBD0:real = 50 [kN]". La unidad va en Signal.unit y la aprovecha cada salida. Las direcciones directas (IB0, DB8.DBB0) se piden al
arrancar; los nombres simbólicos, cuando se carga el catálogo del PLC por HTTPS (credenciales en el entorno:
PLC_USUARIO y PLC_CLAVE, o PLC_USUARIO_<ESTACION> y PLC_CLAVE_<ESTACION> para un PLC concreto).

Prueba a mano sin núcleo, desde pasarela/:  python src/acq/udp_multi.py --plcs config/plcs.csv
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Tuple

_TELEMETRIA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools", "telemetria")
if _TELEMETRIA not in sys.path:
    sys.path.insert(0, _TELEMETRIA)

from servidor import PUERTO, Pasarela, leer_datos, peticiones  # noqa: E402  (protocolo de DL)

log = logging.getLogger("pasarela.udp_multi")

PLANTA = "cplab"
TAM_BUFFER_RX = 1 << 20     # 1 MB de cola en el sistema: cientos de 'PD' aunque el bucle se retrase


def ahora_ms() -> int:
    return time.time_ns() // 1_000_000


def path_de(estacion: str, nombre: str) -> str:
    """Misma regla que puente_nucleo.path_de: 'DB_App_out.Etapa_app' -> 'cplab/out/db_app_out/etapa_app'."""
    senal = nombre.strip().lstrip("%").lower().replace('"', "").replace(".", "/").replace(":", "_")
    return f"{PLANTA}/{estacion}/{senal}"


def separar_unidad(linea: str) -> Tuple[str, str]:
    """'fuerza = DB40.DBD0:real = 50 [kN]' -> ('fuerza = DB40.DBD0:real = 50', 'kN'). Sin corchetes, unidad ''."""
    if linea.endswith("]") and "[" in linea:
        resto, _, unidad = linea[:-1].rpartition("[")
        return resto.strip(), unidad.strip()
    return linea, ""


def leer_variables(ruta: str, periodo: int) -> List[Tuple[Optional[str], str, int, str]]:
    """(alias o None, nombre, periodo_ms, unidad) por línea. Es el formato de los ficheros --subs de puente_nucleo
    más la unidad opcional entre corchetes."""
    filas = []
    with open(ruta, encoding="utf-8") as f:
        for n, linea in enumerate(f, 1):
            linea = linea.split("#", 1)[0].strip()
            if not linea:
                continue
            linea, unidad = separar_unidad(linea)
            partes = [p.strip() for p in linea.split("=")]
            if len(partes) > 3:
                raise ValueError(f"{ruta}:{n}: línea no válida: {linea!r}")
            alias = partes.pop(0) if len(partes) == 3 else None
            nombre, per = partes[0], (partes[1] if len(partes) == 2 else "")
            filas.append((alias, nombre, int(per) if per else periodo, unidad))
    return filas


@dataclass(frozen=True)
class ConfigPlc:
    estacion: str
    plc_id: int
    ip: str
    variables: Optional[str] = None   # ruta del fichero de variables, o None


def cargar_plcs(ruta: str) -> List[ConfigPlc]:
    """Lee el CSV estacion,plc_id,ip,variables. Rutas de variables relativas al CSV. # para comentarios."""
    base = os.path.dirname(os.path.abspath(ruta))
    plcs = []
    with open(ruta, encoding="utf-8", newline="") as f:
        filas = [linea for linea in f if linea.strip() and not linea.lstrip().startswith("#")]
    for n, fila in enumerate(csv.reader(filas), 1):
        campos = [c.strip() for c in fila]
        if campos[:1] == ["estacion"]:
            continue
        if len(campos) not in (3, 4):
            raise ValueError(f"{ruta}: fila {n}: se esperan estacion,plc_id,ip[,variables]: {fila}")
        variables = campos[3] if len(campos) == 4 and campos[3] else None
        if variables and not os.path.isabs(variables):
            variables = os.path.normpath(os.path.join(base, variables))
        plcs.append(ConfigPlc(campos[0], int(campos[1]), campos[2], variables))
    return plcs


def credenciales_de_entorno(estaciones: Iterable[str], entorno=os.environ) -> Dict[str, Tuple[str, str]]:
    """Usuario y clave del servidor web de cada PLC: PLC_USUARIO_<EST>/PLC_CLAVE_<EST> o los comunes."""
    cred = {}
    for e in estaciones:
        usuario = entorno.get(f"PLC_USUARIO_{e.upper()}", entorno.get("PLC_USUARIO"))
        clave = entorno.get(f"PLC_CLAVE_{e.upper()}", entorno.get("PLC_CLAVE"))
        if usuario and clave is not None:
            cred[e] = (usuario, clave)
    return cred


class SesionPlc(Pasarela):
    """Estado de UN PLC: suscripciones, secuencia y catálogo (Pasarela de DL) sin socket propio."""

    def __init__(self, conf: ConfigPlc, puerto: int, periodo_ms: int = 100):
        super().__init__(ip=conf.ip, puerto=puerto)
        self.estacion, self.plc_id = conf.estacion, conf.plc_id
        self.alias: Dict[str, str] = {}
        self.unidades: Dict[str, str] = {}         # path -> unidad
        self.pendientes: Dict[str, int] = {}       # simbólicas a la espera del catálogo
        self._ultimo: Dict[str, object] = {}       # path -> último valor bueno (para repetirlo con BAD)
        self.descartados = 0                       # duplicados o desordenados: no se entregan
        self.no_soportados = 0                     # valores que no son bool, int ni float (char)
        self.ultimo_rx: Optional[int] = None
        self.reinicios = 0                         # veces que el PLC ha vuelto a empezar la secuencia
        self._ultima_marca: Optional[int] = None   # hora del PLC más reciente recibida
        if conf.variables:
            self.cargar_variables(conf.variables, periodo_ms)

    def path(self, nombre: str) -> str:
        alias = self.alias.get(nombre) or self.alias.get(nombre.lower())
        return path_de(self.estacion, alias or nombre)

    def cargar_variables(self, ruta: str, periodo_ms: int) -> None:
        for alias, nombre, periodo, unidad in leer_variables(ruta, periodo_ms):
            if alias:
                self.alias[nombre] = alias
            if unidad:
                self.unidades[self.path(nombre)] = unidad
            try:
                self.poner(nombre, periodo)            # dirección directa: ya
            except RuntimeError:
                self.pendientes[nombre] = periodo      # simbólica: al cargar el catálogo

    def paths(self) -> set:
        """Path de todas las señales que se piden, también de las que esperan al catálogo."""
        with self._lock:
            return {self.path(n) for n in (*self.subs, *self.pendientes)}

    def aplicar_catalogo(self, usuario: str, clave: str) -> int:
        """Carga el catálogo por HTTPS y pide las simbólicas pendientes. Devuelve cuántas entradas tiene."""
        total = self.cargar_catalogo(self.ip, usuario, clave)
        for nombre, periodo in list(self.pendientes.items()):
            try:
                self.poner(nombre, periodo)
                del self.pendientes[nombre]
            except RuntimeError as e:
                log.warning("%s: %s", self.estacion, e)
        return total

    def datagramas_ps(self) -> List[bytes]:
        with self._lock:
            return peticiones(self.subs.values()) if self.subs else []

    def _detectar_reinicio(self, datagrama: bytes) -> None:
        """Un PLC que se reinicia empieza la secuencia en 0. `recibir` solo lo reconoce si ya iba por más de 10000;
        antes daría todo por duplicado hasta alcanzar el número anterior. Se distingue por la hora del PLC: un
        duplicado o un desordenado nunca la trae más nueva que la última recibida."""
        leido = leer_datos(datagrama)
        if not leido:
            return
        seq, marca, _ = leido
        with self._lock:
            atrasada = self.seq_esperada is not None and 0 < (self.seq_esperada - seq) & 0xFFFFFFFF < 0x80000000
            if atrasada and self._ultima_marca is not None and marca > self._ultima_marca:
                log.info("%s: secuencia de %d a %d: el PLC se ha reiniciado", self.estacion, self.seq_esperada, seq)
                self.reinicios += 1
                self.seq_esperada = None           # `recibir` empieza de nuevo con este datagrama
            if self._ultima_marca is None or marca > self._ultima_marca:
                self._ultima_marca = marca

    def procesar(self, datagrama: bytes, ts_rx: int) -> List[Tuple[str, object, str, int]]:
        """'PD' -> [(path, valor, calidad, ts_origin)]. Vacía si el datagrama no vale o es duplicado."""
        self._detectar_reinicio(datagrama)
        duplicados_antes = self.duplicados
        self.recibir(datagrama)                    # DL: secuencia, pérdidas, duplicados y valores
        if self.duplicados != duplicados_antes:
            self.descartados += 1
            return []
        leido = leer_datos(datagrama)
        if not leido:
            return []
        _, marca, filas = leido
        self.ultimo_rx = ts_rx
        salida = []
        with self._lock:
            por_id = {s["id"]: (n, s) for n, s in self.subs.items()}
            for ident, error, _dato in filas:
                if ident not in por_id:
                    continue
                nombre, s = por_id[ident]
                if s["marca"] != marca:            # DL lo descartó (longitud que no cuadra)
                    continue
                path = self.path(nombre)
                if error:
                    if path not in self._ultimo:   # sin valor previo no hay nada que repetir
                        continue
                    salida.append((path, self._ultimo[path], "BAD", marca))
                    continue
                v = s["valor"]
                if isinstance(v, (int, float)):   # bool es int: entra aquí; char (texto) no
                    self._ultimo[path] = v
                    salida.append((path, v, "GOOD", marca))
                else:
                    self.no_soportados += 1
        return salida

    def contadores(self) -> dict:
        with self._lock:
            return {"ip": self.ip, "plc_id": self.plc_id, "paquetes": self.paquetes, "perdidos": self.perdidos,
                    "duplicados": self.duplicados, "descartados": self.descartados, "reinicios": self.reinicios,
                    "no_soportados": self.no_soportados, "ranuras": len(self.subs),
                    "pendientes_catalogo": len(self.pendientes), "catalogo": len(self.catalogo),
                    "ultimo_rx": self.ultimo_rx}


class ConectorUdpMulti:
    """AcquisitionConnector de varios PLC por un solo socket UDP."""

    def __init__(self, plcs, puerto: int = PUERTO, host: str = "0.0.0.0", puerto_plc: Optional[int] = None,
                 periodo_ms: int = 100, renovar_s: float = 2.0, signal_cls=None,
                 reloj: Callable[[], int] = ahora_ms, credenciales: Optional[Dict[str, Tuple[str, str]]] = None,
                 reintento_catalogo_s: float = 30.0):
        """`plcs`: ruta del CSV o lista de ConfigPlc. `puerto`: donde escucha la pasarela (el Puerto del FB).
        `puerto_plc`: adonde se envían los 'PS' (el FB usa el mismo Puerto como local; por defecto, `puerto`).
        `signal_cls`: clase Signal del contrato; por defecto core.nucleo.Signal, importada al arrancar."""
        confs = cargar_plcs(plcs) if isinstance(plcs, str) else list(plcs)
        self._validar(confs)
        self.host, self.puerto = host, puerto
        self.puerto_plc = puerto_plc if puerto_plc is not None else puerto
        self.renovar_s = renovar_s
        self.signal_cls = signal_cls
        self.reloj = reloj
        self.credenciales = credenciales if credenciales is not None else \
            credenciales_de_entorno(c.estacion for c in confs)
        self.reintento_catalogo_s = reintento_catalogo_s
        self.sesiones: Dict[str, SesionPlc] = {c.ip: SesionPlc(c, self.puerto_plc, periodo_ms) for c in confs}
        self._sink = None
        self._sock: Optional[socket.socket] = None
        self._parar = threading.Event()
        self._hilos: List[threading.Thread] = []
        self._lock = threading.Lock()
        self._ips_avisadas: set = set()
        self.rechazados_ip = 0      # datagramas de una IP que no es ningún PLC configurado
        self.errores_sink = 0

    @staticmethod
    def _validar(confs: List[ConfigPlc]) -> None:
        if not confs:
            raise ValueError("no hay ningún PLC configurado")
        for campo in ("ip", "estacion", "plc_id"):
            vistos = [getattr(c, campo) for c in confs]
            repetidos = sorted({v for v in vistos if vistos.count(v) > 1}, key=str)
            if repetidos:
                raise ValueError(f"{campo} repetido en la lista de PLC: {repetidos}")

    # --- AcquisitionConnector ---
    def start(self, sink: Callable) -> None:
        """Abre el socket (falla aquí si el puerto está ocupado) y arranca el bucle y la carga de catálogos."""
        if self._sock is not None:
            raise RuntimeError("el conector ya está arrancado")
        if self.signal_cls is None:
            from core.nucleo import Signal
            self.signal_cls = Signal
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, TAM_BUFFER_RX)
            if hasattr(socket, "SIO_UDP_CONNRESET"):
                # Windows: un 'PS' a un PLC apagado devuelve ICMP y el siguiente recvfrom fallaría con 10054
                sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            sock.bind((self.host, self.puerto))
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.05)
        self._sock, self._sink = sock, sink
        self.puerto = sock.getsockname()[1]
        self._parar.clear()
        self._hilos = [threading.Thread(target=self._bucle, name="udp_multi", daemon=True)]
        for ses in self.sesiones.values():
            if ses.pendientes and ses.estacion in self.credenciales:
                self._hilos.append(threading.Thread(target=self._catalogo, args=(ses,),
                                                    name=f"catalogo_{ses.estacion}", daemon=True))
            elif ses.pendientes:
                log.warning("%s: %d variables simbólicas sin credenciales del PLC (PLC_USUARIO, PLC_CLAVE)",
                            ses.estacion, len(ses.pendientes))
        for h in self._hilos:
            h.start()
        log.info("UDP %s:%d, %d PLC: %s", self.host, self.puerto, len(self.sesiones),
                 ", ".join(f"{s.estacion}={ip}" for ip, s in self.sesiones.items()))

    def stop(self) -> None:
        self._parar.set()
        for h in self._hilos:
            h.join(timeout=2)
        self._hilos = []
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    # --- salud ---
    def perdidos(self) -> Dict[str, int]:
        """Pérdidas por estación, para Nucleo(perdidos=conector.perdidos)."""
        return {s.estacion: s.perdidos for s in self.sesiones.values()}

    def contadores(self) -> dict:
        with self._lock:
            generales = {"puerto": self.puerto, "rechazados_ip": self.rechazados_ip, "errores_sink": self.errores_sink}
        return {**generales, "plcs": {s.estacion: s.contadores() for s in self.sesiones.values()}}

    # --- hilos ---
    def _bucle(self) -> None:
        proxima = {ip: 0.0 for ip in self.sesiones}
        while not self._parar.is_set():
            ahora = time.monotonic()
            for ip, ses in self.sesiones.items():
                if ses._renovar.is_set() or ahora >= proxima[ip]:
                    ses._renovar.clear()
                    for d in ses.datagramas_ps():
                        try:
                            self._sock.sendto(d, (ip, self.puerto_plc))
                        except OSError as e:     # red caída o PLC inalcanzable: se reintenta en la próxima
                            log.debug("PS a %s: %s", ip, e)
                    proxima[ip] = ahora + self.renovar_s
            try:
                datagrama, origen = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if self._parar.is_set():
                    break
                continue
            self._despachar(datagrama, origen[0])

    def _despachar(self, datagrama: bytes, ip: str) -> None:
        ses = self.sesiones.get(ip)
        if ses is None:
            with self._lock:
                self.rechazados_ip += 1
                nueva = ip not in self._ips_avisadas
                self._ips_avisadas.add(ip)
            if nueva:
                log.warning("datagrama de %s, que no es ningún PLC configurado: se descarta", ip)
            return
        ts_rx = self.reloj()
        try:
            senales = ses.procesar(datagrama, ts_rx)
        except Exception:
            log.exception("datagrama no válido de %s", ses.estacion)
            return
        for path, valor, calidad, ts_origin in senales:
            try:
                self._sink(self.signal_cls(path, valor, ts_origin, ts_rx, calidad, ses.unidades.get(path, ""),
                                           ses.plc_id))
            except Exception:
                with self._lock:
                    self.errores_sink += 1
                log.exception("el núcleo rechazó %s", path)

    def _catalogo(self, ses: SesionPlc) -> None:
        usuario, clave = self.credenciales[ses.estacion]
        while not self._parar.is_set() and ses.pendientes:
            try:
                total = ses.aplicar_catalogo(usuario, clave)
                log.info("%s: catálogo con %d variables; quedan %d sin encontrar",
                         ses.estacion, total, len(ses.pendientes))
                return
            except Exception as e:     # PLC apagado, credenciales malas, certificado...
                log.warning("%s: no se pudo cargar el catálogo (%s); reintento en %.0f s",
                            ses.estacion, e, self.reintento_catalogo_s)
            self._parar.wait(self.reintento_catalogo_s)


# --- prueba a mano, sin núcleo ---
def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Recibe de varios PLC por un socket y muestra las señales")
    ap.add_argument("--plcs", required=True, help="CSV estacion,plc_id,ip,variables (p. ej. config/plcs.csv)")
    ap.add_argument("--puerto", type=int, default=PUERTO)
    ap.add_argument("--segundos", type=float, default=0, help="parar tras N segundos (0: hasta Ctrl+C)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    @dataclass(frozen=True)
    class SenalImpresa:
        path: str
        value: object
        ts_origin: int
        ts_rx: int
        quality: str
        unit: str
        plc_id: int

    conector = ConectorUdpMulti(a.plcs, puerto=a.puerto, signal_cls=SenalImpresa)
    conector.start(lambda s: print(f"{s.path} = {s.value!r} {s.quality} (plc {s.plc_id})"))
    try:
        fin = time.monotonic() + a.segundos if a.segundos else None
        while fin is None or time.monotonic() < fin:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        conector.stop()
        print(conector.contadores())


if __name__ == "__main__":
    main()
