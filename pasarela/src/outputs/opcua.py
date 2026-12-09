"""Salida OPC UA: publica cada `Signal` del núcleo como una variable de solo lectura.

Implementa `OutputConnector` (docs/contratos.md §2): solo usa `subscribe()` y
`snapshot()` del núcleo, así que funciona igual con el núcleo en el mismo proceso
o con el núcleo remoto del broker (`nucleo_mqtt.py`).

Espacio de direcciones (ns = `uri_espacio`):
  Objects/Pasarela/<planta>/<estacion>/<senal>   NodeId  ns=<i>;s=<path>
  Objects/Pasarela/_estado/...                    contadores de la salida
Cada variable lleva las propiedades `Unidad` y `PlcId`. La calidad del `Signal`
se copia en el StatusCode (GOOD -> Good, BAD -> Bad, contratos.md §4) y
`ts_origin` en SourceTimestamp.

Ejecución como servicio aislado, desde la carpeta `pasarela/`:
  python src/outputs/opcua.py --config config/pasarela.ini
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
import logging
import signal as senales_so
import threading
from datetime import datetime, timezone
from typing import Any, Mapping

from asyncua import Server, ua

log = logging.getLogger("salida_opcua")

_INT32 = (-(2**31), 2**31 - 1)


def _tipo_variant(valor: bool | int | float) -> ua.VariantType:
    """Tipo OPC UA de la variable, fijado con el primer valor que llega."""
    if isinstance(valor, bool):  # antes que int: bool es subclase de int
        return ua.VariantType.Boolean
    if isinstance(valor, int):
        return ua.VariantType.Int32 if _INT32[0] <= valor <= _INT32[1] else ua.VariantType.Int64
    return ua.VariantType.Double


def _convertir(valor: Any, tipo: ua.VariantType) -> bool | int | float:
    """Adapta el valor al tipo ya fijado del nodo. Lanza ValueError si no encaja."""
    if tipo == ua.VariantType.Boolean:
        if isinstance(valor, bool):
            return valor
    elif tipo == ua.VariantType.Double:
        if isinstance(valor, (int, float)) and not isinstance(valor, bool):
            return float(valor)
    elif isinstance(valor, int) and not isinstance(valor, bool):
        if tipo == ua.VariantType.Int64 or _INT32[0] <= valor <= _INT32[1]:
            return valor
    elif isinstance(valor, float) and valor.is_integer():
        return _convertir(int(valor), tipo)
    raise ValueError(f"{valor!r} no encaja en {tipo.name}")


def _fecha_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


class SalidaOpcua:
    """OutputConnector OPC UA. El servidor asyncua corre en un hilo con su propio bucle."""

    def __init__(self, conf: Mapping[str, str] | None = None) -> None:
        conf = dict(conf or {})
        self.endpoint = conf.get("endpoint", "opc.tcp://0.0.0.0:4840/pasarela/")
        self.nombre = conf.get("nombre", "Pasarela PBL2 Grupo 4")
        self.uri_espacio = conf.get("uri_espacio", "urn:muaeci-grupo4:pasarela")
        self.periodo_estado_s = float(conf.get("periodo_estado_s", "1"))

        self._core = None
        self._hilo: threading.Thread | None = None
        self._bucle: asyncio.AbstractEventLoop | None = None
        self._listo = threading.Event()
        self._error: BaseException | None = None
        self._activo = False
        self._parar: asyncio.Event | None = None
        self._hay_cambios: asyncio.Event | None = None

        # Último Signal pendiente por path. Se escribe desde el hilo del núcleo y se vacía
        # en el bucle de asyncua: si llegan varios valores seguidos solo se escribe el último.
        self._lock = threading.Lock()
        self._pendientes: dict[str, Any] = {}

        self._servidor: Server | None = None
        self._idx = 0
        self._raiz = None
        self._carpetas: dict[str, Any] = {}
        self._nodos: dict[str, tuple[ua.NodeId, ua.VariantType]] = {}
        self._estado: dict[str, Any] = {}
        self._cont = {"actualizaciones": 0, "descartadas": 0, "pendientes_max": 0}

    # --- OutputConnector -----------------------------------------------------
    def start(self, core) -> None:
        if self._hilo is not None:
            raise RuntimeError("la salida OPC UA ya está arrancada")
        self._core = core
        self._hilo = threading.Thread(target=self._hilo_servidor, name="salida-opcua", daemon=True)
        self._hilo.start()
        if not self._listo.wait(timeout=30):
            raise TimeoutError("el servidor OPC UA no arrancó en 30 s")
        if self._error is not None:
            raise RuntimeError("no se pudo arrancar el servidor OPC UA") from self._error

    def stop(self) -> None:
        self._activo = False
        if self._bucle is not None and self._parar is not None:
            self._bucle.call_soon_threadsafe(self._parar.set)
        if self._hilo is not None:
            self._hilo.join(timeout=10)
            self._hilo = None

    def health(self) -> dict:
        with self._lock:
            return {"nodos": len(self._nodos), "pendientes": len(self._pendientes), **self._cont}

    # --- entrada desde el núcleo (cualquier hilo) ------------------------------
    def _al_recibir(self, s) -> None:
        if not self._activo:
            return
        with self._lock:
            self._pendientes[s.path] = s
            n = len(self._pendientes)
            if n > self._cont["pendientes_max"]:
                self._cont["pendientes_max"] = n
        self._bucle.call_soon_threadsafe(self._hay_cambios.set)

    # --- hilo del servidor ------------------------------------------------------
    def _hilo_servidor(self) -> None:
        try:
            asyncio.run(self._principal())
        except BaseException as e:  # noqa: BLE001 - se informa a start()
            self._error = e
            log.exception("el servidor OPC UA se ha detenido por un error")
        finally:
            self._listo.set()

    async def _principal(self) -> None:
        self._bucle = asyncio.get_running_loop()
        self._parar = asyncio.Event()
        self._hay_cambios = asyncio.Event()

        servidor = Server()
        await servidor.init()
        servidor.set_endpoint(self.endpoint)
        servidor.set_server_name(self.nombre)
        # La URI de la aplicación ocupa ns=1; la del espacio de señales tiene que ser otra.
        await servidor.set_application_uri(self.uri_espacio + ":servidor")
        # Demo en red aislada: sin cifrado y acceso anónimo; las variables son de solo lectura.
        servidor.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        self._idx = await servidor.register_namespace(self.uri_espacio)
        objetos = servidor.get_objects_node()
        self._raiz = await objetos.add_object(ua.NodeId("pasarela", self._idx), ua.QualifiedName("Pasarela", self._idx))
        await self._crear_estado()

        async with servidor:
            self._servidor = servidor
            self._activo = True
            # Primero suscribirse y después leer el snapshot, para no perder cambios entre medias.
            self._core.subscribe(self._al_recibir)
            with self._lock:
                for path, s in self._core.snapshot().items():
                    self._pendientes.setdefault(path, s)
            self._hay_cambios.set()
            log.info("servidor OPC UA en %s (ns=%d %s)", self.endpoint, self._idx, self.uri_espacio)
            self._listo.set()

            tareas = [asyncio.create_task(self._escritor()), asyncio.create_task(self._actualizar_estado())]
            await self._parar.wait()
            self._activo = False
            for t in tareas:
                t.cancel()
            await asyncio.gather(*tareas, return_exceptions=True)
        log.info("servidor OPC UA detenido")

    async def _escritor(self) -> None:
        while True:
            await self._hay_cambios.wait()
            self._hay_cambios.clear()
            with self._lock:
                lote, self._pendientes = self._pendientes, {}
            for s in lote.values():
                try:
                    await self._escribir(s)
                except Exception:
                    self._cont["descartadas"] += 1
                    log.exception("no se pudo escribir %s", getattr(s, "path", "?"))

    async def _escribir(self, s) -> None:
        nodo = self._nodos.get(s.path)
        if nodo is None:
            nodo = await self._crear_variable(s)
        nodeid, tipo = nodo
        try:
            valor = _convertir(s.value, tipo)
        except ValueError as e:
            self._cont["descartadas"] += 1
            log.warning("%s: %s; se descarta", s.path, e)
            return
        estado = ua.StatusCodes.Good if s.quality == "GOOD" else ua.StatusCodes.Bad
        await self._servidor.write_attribute_value(nodeid, ua.DataValue(
            Value=ua.Variant(valor, tipo),
            StatusCode=ua.StatusCode(estado),
            SourceTimestamp=_fecha_ms(s.ts_origin),
            ServerTimestamp=datetime.now(timezone.utc),
        ))
        self._cont["actualizaciones"] += 1

    # --- espacio de direcciones ---------------------------------------------------
    async def _carpeta(self, ruta: str):
        """Carpeta para `planta` o `planta/estacion`, creada al primer uso."""
        if not ruta:
            return self._raiz
        nodo = self._carpetas.get(ruta)
        if nodo is None:
            padre_ruta, _, nombre = ruta.rpartition("/")
            padre = await self._carpeta(padre_ruta)
            nodo = await padre.add_folder(ua.NodeId(ruta + "/", self._idx), ua.QualifiedName(nombre, self._idx))
            self._carpetas[ruta] = nodo
        return nodo

    async def _crear_variable(self, s) -> tuple[ua.NodeId, ua.VariantType]:
        carpeta_ruta, _, nombre = s.path.rpartition("/")
        padre = await self._carpeta(carpeta_ruta)
        tipo = _tipo_variant(s.value)
        var = await padre.add_variable(ua.NodeId(s.path, self._idx), ua.QualifiedName(nombre, self._idx),
                                       ua.Variant(_convertir(s.value, tipo), tipo), varianttype=tipo)
        # Sin set_writable(): los clientes solo pueden leer (O1).
        await var.add_property(ua.NodeId(s.path + "#unidad", self._idx), ua.QualifiedName("Unidad", self._idx),
                               s.unit, varianttype=ua.VariantType.String)
        await var.add_property(ua.NodeId(s.path + "#plc_id", self._idx), ua.QualifiedName("PlcId", self._idx),
                               s.plc_id, varianttype=ua.VariantType.Int32)
        self._nodos[s.path] = (var.nodeid, tipo)
        log.info("nuevo nodo %s (%s)", s.path, tipo.name)
        return self._nodos[s.path]

    async def _crear_estado(self) -> None:
        obj = await self._raiz.add_object(ua.NodeId("_estado", self._idx), ua.QualifiedName("_estado", self._idx))
        for nombre, tipo, inicial in (("Nodos", ua.VariantType.UInt32, 0),
                                      ("Actualizaciones", ua.VariantType.UInt64, 0),
                                      ("Descartadas", ua.VariantType.UInt64, 0),
                                      ("BusConectado", ua.VariantType.Boolean, False)):
            var = await obj.add_variable(ua.NodeId(f"_estado/{nombre}", self._idx),
                                         ua.QualifiedName(nombre, self._idx), ua.Variant(inicial, tipo), varianttype=tipo)
            self._estado[nombre] = (var.nodeid, tipo)

    async def _actualizar_estado(self) -> None:
        while True:
            salud = self._core.health() if self._core is not None else {}
            valores = {"Nodos": len(self._nodos),
                       "Actualizaciones": self._cont["actualizaciones"],
                       "Descartadas": self._cont["descartadas"],
                       # Un núcleo en el mismo proceso no informa de bus: se da por conectado.
                       "BusConectado": bool(salud.get("bus_conectado", True))}
            for nombre, valor in valores.items():
                nodeid, tipo = self._estado[nombre]
                await self._servidor.write_attribute_value(nodeid, ua.DataValue(ua.Variant(valor, tipo)))
            await asyncio.sleep(self.periodo_estado_s)


# --- servicio aislado (contenedor salida-opcua) -------------------------------------
def _leer_config(ruta: str | None) -> configparser.ConfigParser:
    cp = configparser.ConfigParser()
    if ruta:
        if not cp.read(ruta, encoding="utf-8"):
            raise SystemExit(f"no se puede leer {ruta}")
    return cp


def main() -> None:
    ap = argparse.ArgumentParser(description="Salida OPC UA de la pasarela, alimentada desde el broker MQTT")
    ap.add_argument("--config", help="fichero INI (p. ej. config/pasarela.ini); sin él se usan valores por defecto")
    args = ap.parse_args()
    cp = _leer_config(args.config)

    nivel = cp.get("gateway", "log_level", fallback="INFO")
    logging.basicConfig(level=nivel, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)

    try:
        from nucleo_mqtt import NucleoMqtt  # ejecutado como script desde src/outputs
    except ImportError:
        from outputs.nucleo_mqtt import NucleoMqtt

    conf_bus = dict(cp["bus.mqtt"]) if cp.has_section("bus.mqtt") else {}
    conf_bus.setdefault("client_id", "salida-opcua")
    nucleo = NucleoMqtt(conf_bus)
    salida = SalidaOpcua(dict(cp["outputs.opcua"]) if cp.has_section("outputs.opcua") else {})

    fin = threading.Event()
    senales_so.signal(senales_so.SIGINT, lambda *_: fin.set())
    senales_so.signal(senales_so.SIGTERM, lambda *_: fin.set())

    nucleo.start()
    salida.start(nucleo)
    try:
        while not fin.wait(30):
            log.info("salud: núcleo %s, salida %s", nucleo.health(), salida.health())
    finally:
        salida.stop()
        nucleo.stop()


if __name__ == "__main__":
    main()
