#!/usr/bin/env python3
"""Cliente OPC UA de prueba: lee o sigue señales de la pasarela con un canal firmado y cifrado.

La primera vez crea su propio certificado en --pki. Hasta que ese certificado no esté entre los clientes admitidos de
la pasarela, el servidor lo rechaza (docs/salida_opcua.md, apartado Seguridad).

    python tools/opcua/cliente_opcua.py cplab/prensa/fuerza                    lee una vez
    python tools/opcua/cliente_opcua.py cplab/prensa/fuerza --seguir 10        suscripción durante 10 s
    python tools/opcua/cliente_opcua.py cplab/prensa/fuerza --escribir 0       comprueba que se rechaza (O1)
    python tools/opcua/cliente_opcua.py cplab/prensa/fuerza --sin-seguridad    comprueba que se rechaza
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "outputs"))

from asyncua import Client, ua  # noqa: E402
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256  # noqa: E402
from opcua_seguridad import asegurar_certificado  # noqa: E402

URI_CLIENTE = "urn:muaeci-grupo4:cliente-prueba"
URI_ESPACIO = "urn:muaeci-grupo4:pasarela"


def texto(d: ua.DataValue, unidad: str = "") -> str:
    hora = d.SourceTimestamp.strftime("%H:%M:%S.%f")[:-3] if d.SourceTimestamp else "-"
    return f"{d.Value.Value if d.Value else None} {unidad} {d.StatusCode.name} origen={hora}"


class Aviso:
    def __init__(self, nombres):
        self.nombres = nombres

    def datachange_notification(self, nodo, _valor, datos):
        print(self.nombres[nodo.nodeid], texto(datos.monitored_item.Value), flush=True)


async def ejecutar(a) -> None:
    cliente = Client(a.url)
    cliente.application_uri = URI_CLIENTE
    if not a.sin_seguridad:
        cert, clave = Path(a.pki) / "cliente.der", Path(a.pki) / "cliente_clave.pem"
        asegurar_certificado(cert, clave, URI_CLIENTE, "Cliente de prueba", ["localhost"], servidor=False)
        await cliente.set_security(SecurityPolicyBasic256Sha256, str(cert), str(clave),
                                   mode=ua.MessageSecurityMode.SignAndEncrypt)
    async with cliente:
        idx = await cliente.get_namespace_index(URI_ESPACIO)
        nodos = {s: cliente.get_node(ua.NodeId(s, idx)) for s in a.senales}
        for s, nodo in nodos.items():
            unidad = await cliente.get_node(ua.NodeId(s + "#unidad", idx)).read_value()
            print(s, texto(await nodo.read_data_value(raise_on_bad_status=False), unidad))
            if a.escribir is not None:
                tipo = await nodo.read_data_type_as_variant_type()
                valor = a.escribir != 0 if tipo == ua.VariantType.Boolean else \
                    a.escribir if tipo == ua.VariantType.Double else int(a.escribir)
                await nodo.write_value(ua.DataValue(ua.Variant(valor, tipo)))
                raise SystemExit("ERROR: el servidor ha aceptado la escritura (O1)")
        if a.seguir:
            sub = await cliente.create_subscription(100, Aviso({n.nodeid: s for s, n in nodos.items()}))
            await sub.subscribe_data_change(list(nodos.values()))
            await asyncio.sleep(a.seguir)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("senales", nargs="+", help="path de cada señal, p. ej. cplab/prensa/fuerza")
    ap.add_argument("--url", default="opc.tcp://127.0.0.1:4840/pasarela/")
    ap.add_argument("--pki", default="pki/cliente_prueba", help="carpeta del certificado y la clave del cliente")
    ap.add_argument("--seguir", type=float, default=0, metavar="S", help="suscribirse durante S segundos")
    ap.add_argument("--escribir", type=float, metavar="V", help="intentar escribir V")
    ap.add_argument("--sin-seguridad", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.CRITICAL)
    try:
        asyncio.run(ejecutar(a))
    except ua.UaError as e:
        sys.exit(f"RECHAZADO por el servidor: {type(e).__name__}: {e}")
    except (OSError, asyncio.TimeoutError, ConnectionError) as e:
        sys.exit(f"sin conexión: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
