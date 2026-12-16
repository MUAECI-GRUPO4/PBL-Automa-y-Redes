"""Una sola salida en su propio contenedor. Los datos del núcleo le llegan por el bus MQTT interno.

    python src/servicio_salida.py opcua --config /config/pasarela.ini

Usa el mismo pasarela.ini que la pasarela y lo revisa igual, en directo (A3): si la salida no está en `activas`, se para
y el contenedor espera; al volver a ponerla, arranca. Si no puede arrancar, informa del error (sale en /salud de la
pasarela) y el proceso termina: Docker lo vuelve a intentar. Un fallo aquí no afecta ni a la pasarela ni a las demás.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import servicio  # noqa: E402
from core.bus import NucleoRemoto  # noqa: E402

log = logging.getLogger("pasarela.servicio_salida")


class ServicioSalida(servicio.Servicio):
    """Servicio con una sola salida, sin adquisición y con el núcleo de la pasarela al otro lado del bus."""

    def __init__(self, nombre: str, ruta_ini: str):
        super().__init__(ruta_ini)
        self.nombre = nombre

    def _leer(self, estricta: bool = True) -> dict:
        return servicio.leer_config(self.ruta_ini, estricta, solo=self.nombre)

    def arrancar(self) -> None:
        conf = self._leer(estricta=False)
        self._vista = servicio.huella(servicio.ficheros_vigilados(self.ruta_ini, conf))
        logging.getLogger().setLevel(conf["log_level"])
        bus = conf["bus"] or {}
        self.nucleo = NucleoRemoto(self.nombre, bus.get("host", "127.0.0.1"), int(bus.get("puerto", 1883)),
                                   os.environ.get("MQTT_CLAVE", ""), informe=self.informe)
        self.nucleo.start()
        self._http = servicio.crear_http(self, conf["puerto_salud"])
        threading.Thread(target=self._http.serve_forever, name="salud_http", daemon=True).start()
        self._aplicar(conf)

    def _aplicar(self, conf: dict) -> None:
        logging.getLogger().setLevel(conf["log_level"])
        self._aplicar_salidas(conf)
        self.conf = conf
        if self.errores_salida:
            raise ErrorSalida(self.errores_salida[self.nombre])
        if not conf["salidas"]:
            log.info("la salida %s no está en `activas`: en espera", self.nombre)

    def informe(self) -> dict:
        activa = self.salidas.get(self.nombre)
        return {"nombre": self.nombre, "activa": activa is not None, "error": self.errores_salida.get(self.nombre) or self.error_config,
                "contadores": servicio.contadores_de(activa[0]) if activa else {}}

    def salud(self) -> dict:
        return {"activo_desde": int(self.inicio), "recargas_config": self.recargas, "error_config": self.error_config,
                "pasarela_viva": bool(self.nucleo and self.nucleo.vivo), **self.informe()}


class ErrorSalida(servicio.ErrorFatal):
    """La salida no arranca. Termina el proceso, para que Docker lo reintente."""


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("nombre", help="salida: opcua, modbus, tcp o un módulo de src/outputs/")
    ap.add_argument("--config", default=os.environ.get("PASARELA_CONFIG", "config/pasarela.ini"),
                    help="fichero INI (env PASARELA_CONFIG)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = ServicioSalida(a.nombre, a.config)
    signal.signal(signal.SIGTERM, s.parar)
    signal.signal(signal.SIGINT, s.parar)
    codigo = 0
    try:
        s.arrancar()
        s.ejecutar()
    except Exception as e:
        log.error("la salida %s termina: %s", a.nombre, e)
        codigo = 1
    finally:
        s.detener()
    logging.shutdown()
    os._exit(codigo)          # sin esperar a un hilo de la salida que se haya quedado colgado


if __name__ == "__main__":
    main()
