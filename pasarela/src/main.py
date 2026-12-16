#!/usr/bin/env python3
"""Programa principal de la pasarela: núcleo + entrada (puente_nucleo) + las salidas elegidas.

    PLC ─UDP 5000─► acq/puente_nucleo.py ─ingest─► núcleo ─┬─► outputs/mqtt.py  ─► Mosquitto
                                                           └─► (otras salidas: OPC UA, Modbus...)

Una sola instancia por PC: el PLC envía siempre al UDP 5000 y solo un programa puede tenerlo abierto. Por eso
todas las salidas se arrancan aquí, cada una con su hilo (docs/contrato_nucleo.md, apartado 7).
Hoy atiende 1 PLC por instancia; el conector de los 4 PLC es la tarea 2.3.

Uso, desde pasarela/ (Python 3.10+; paho-mqtt solo si se usa la salida mqtt):
    $env:MQTT_CLAVE = <clave del usuario pasarela de Mosquitto>      (solo con la salida mqtt)
    python src/main.py --plc 172.21.6.1 --estacion backcover --plc-id 2 --subs config/variables/variables_backcover_db8.txt
    python src/main.py --salidas mqtt,opcua ...                       (cuando exista la salida OPC UA)

Interfaz web de DL en http://127.0.0.1:8080 para cargar el catálogo y marcar variables.

Para añadir una salida nueva: escribir src/outputs/<protocolo>.py según el contrato, añadirla a crear_salida()
y, si necesita opciones, a argumentos(). La entrada y el núcleo no se tocan.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from acq.puente_nucleo import (PUERTO, PUERTO_WEB, NucleoPuente, PuenteNucleo,  # noqa: E402
                               cargar_subs, crear_servidor_http)

log = logging.getLogger("pasarela")

SALIDAS = ("mqtt", "tcp")   # las que existen hoy; añadir aquí "opcua", "modbus"...


def argumentos(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--plc", default="172.21.10.1", help="IP del PLC")
    ap.add_argument("--estacion", default="out", help="camara, backcover, prensa u out")
    ap.add_argument("--plc-id", type=int, default=4, help="camara 1, backcover 2, prensa 3, out 4")
    ap.add_argument("--subs", help="fichero con las variables a pedir al arrancar (config/variables/)")
    ap.add_argument("--periodo", type=int, default=100, help="periodo por defecto de --subs, en ms")
    ap.add_argument("--tiempo-max", type=int, default=1000, help="ms sin datos para pasar a BAD (D3)")
    ap.add_argument("--salidas", default="mqtt", help=f"salidas separadas por comas: {', '.join(SALIDAS)}")
    ap.add_argument("--sin-navegador", action="store_true", help="no abrir la web de DL al arrancar")
    g = ap.add_argument_group("salida mqtt (la clave va en la variable de entorno MQTT_CLAVE)")
    g.add_argument("--broker", default="127.0.0.1")
    g.add_argument("--puerto-mqtt", type=int, default=1883)
    g.add_argument("--usuario", default="pasarela")
    g = ap.add_argument_group("salida tcp propia (docs/salida_tcp.md)")
    g.add_argument("--bind-tcp", default="0.0.0.0", help="interfaz donde escucha (la de la red IT, O5)")
    g.add_argument("--puerto-tcp", type=int, default=5050)
    a = ap.parse_args(argv)
    a.salidas = [s.strip() for s in a.salidas.split(",") if s.strip()]
    desconocidas = [s for s in a.salidas if s not in SALIDAS]
    if desconocidas:
        ap.error(f"salida desconocida: {', '.join(desconocidas)} (hay: {', '.join(SALIDAS)})")
    return a


def crear_salida(nombre: str, a):
    """Crea una salida por su nombre. Los imports van aquí: quien no use MQTT no necesita paho."""
    if nombre == "mqtt":
        from outputs.mqtt import SalidaMqtt
        clave = os.environ.get("MQTT_CLAVE")
        if clave is None:
            sys.exit("Falta la variable de entorno MQTT_CLAVE (clave del usuario de Mosquitto).")
        return SalidaMqtt(host=a.broker, puerto=a.puerto_mqtt, usuario=a.usuario, clave=clave,
                          id_cliente=f"pasarela-{a.estacion}")
    if nombre == "tcp":
        from outputs.tcp import SalidaTcp
        return SalidaTcp({"bind": a.bind_tcp, "port": str(a.puerto_tcp)})
    raise ValueError(nombre)


def puerto_udp_libre() -> bool:
    prueba = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        prueba.bind(("0.0.0.0", PUERTO))
        return True
    except OSError:
        return False
    finally:
        prueba.close()


def main(argv=None) -> None:
    a = argumentos(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    nucleo = NucleoPuente(a.estacion, a.plc_id, tiempo_max_ms=a.tiempo_max)       # 1. el núcleo
    puente = PuenteNucleo(a.plc, a.estacion, a.plc_id, nucleo)
    nucleo._perdidos = lambda: {a.estacion: puente.perdidos}
    if a.subs:
        cargar_subs(puente, a.subs, a.periodo)

    salidas = [crear_salida(n, a) for n in a.salidas]
    for s in salidas:                                                           # 2. las salidas, ya escuchando
        s.start(nucleo)
    nucleo.start()                                                              # 3. el vigilante de tiempo
    if not puerto_udp_libre():                  # el FB del PLC manda siempre al 5000: tiene que estar libre
        for s in salidas:
            s.stop()
        nucleo.stop()
        sys.exit(f"El puerto UDP {PUERTO} está ocupado por otro programa (otra pasarela, o lkcitdl de NI/LabVIEW). "
                 "Páralo: el PLC solo envía a ese puerto.")
    puente.iniciar_udp()                                                        # 4. la entrada
    http = crear_servidor_http(puente)
    url = f"http://127.0.0.1:{PUERTO_WEB}"
    print(f"PLC {a.plc} ({a.estacion}) -> núcleo -> salidas: {', '.join(a.salidas) or 'ninguna'}. "
          f"Selector en {url}. Ctrl+C para salir.")
    if puente.pendientes:
        print(f"{len(puente.pendientes)} variables de --subs esperan al catálogo: pulsa 'Cargar catálogo'.")
    if not a.sin_navegador:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:                                                                    # al parar, al revés
        http.server_close()
        puente.detener()
        for s in salidas:
            s.stop()
        nucleo.stop()
        time.sleep(0.2)


if __name__ == "__main__":
    main()
