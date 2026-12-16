"""Cliente de la salida TCP propia (2.8), para probarla a mano y para las capturas de Wireshark.

    python tools/tcp/cliente.py get cplab/out/db8/dbb0
    python tools/tcp/cliente.py list cplab/out/
    python tools/tcp/cliente.py ping --host 192.168.0.10 --port 5050
    python tools/tcp/cliente.py get cplab/out/ib0 --cada 1        # repite cada segundo (Ctrl+C para salir)

Protocolo en docs/salida_tcp.md.
"""
import argparse
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))

from outputs.tcp import CABECERA, enviar_trama  # noqa: E402


def leer(sock) -> dict:
    def exacto(n):
        datos = b""
        while len(datos) < n:
            trozo = sock.recv(n - len(datos))
            if not trozo:
                raise ConnectionError("la pasarela cerró la conexión")
            datos += trozo
        return datos
    (n,) = CABECERA.unpack(exacto(CABECERA.size))
    return json.loads(exacto(n))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("op", choices=("get", "list", "ping"))
    ap.add_argument("arg", nargs="?", default="", help="path para get; prefijo para list")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5050)
    ap.add_argument("--cada", type=float, help="repetir la petición cada N segundos por la misma conexión")
    a = ap.parse_args(argv)

    peticion = {"op": a.op}
    if a.op == "get":
        if not a.arg:
            ap.error("get necesita el path de la señal")
        peticion["path"] = a.arg
    elif a.op == "list":
        peticion["prefix"] = a.arg

    with socket.create_connection((a.host, a.port), timeout=5) as s:
        n = 0
        try:
            while True:
                n += 1
                enviar_trama(s, {"id": n, **peticion})
                print(json.dumps(leer(s), ensure_ascii=False))
                if not a.cada:
                    break
                time.sleep(a.cada)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
