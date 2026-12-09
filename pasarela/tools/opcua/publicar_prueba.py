"""Publica señales simuladas en el broker con el formato provisional del bus.

Sirve para probar la salida OPC UA (y cualquier otra salida) sin PLC ni adquisición:
  python publicar_prueba.py --host localhost --hz 2
Al pararlo (Ctrl+C) o si muere, el broker publica `offline` en el tema de estado
(Last Will) y las salidas deben poner todas las señales en Bad.
"""
import argparse
import json
import math
import random
import time

import paho.mqtt.client as mqtt

# path, unidad, plc_id, tipo
SENALES = [
    ("planta/estacion_a/nivel", "m", 1, float),
    ("planta/estacion_a/temperatura", "degC", 1, float),
    ("planta/estacion_a/marcha", "", 1, bool),
    ("planta/estacion_b/caudal", "l/min", 2, float),
    ("planta/estacion_b/piezas", "", 2, int),
    ("planta/estacion_b/alarma", "", 2, bool),
]


def valor(tipo, t, i):
    if tipo is bool:
        return int(t / 5 + i) % 2 == 0
    if tipo is int:
        return int(t)
    return round(50 + 20 * math.sin(t / 10 + i) + random.uniform(-0.5, 0.5), 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--prefijo", default="pasarela/senal")
    ap.add_argument("--tema-estado", default="pasarela/estado/adquisicion")
    ap.add_argument("--hz", type=float, default=2.0, help="publicaciones por segundo de cada señal")
    ap.add_argument("--malas", type=float, default=0.05, help="fracción de muestras con quality BAD")
    args = ap.parse_args()

    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="publicar-prueba")
    cli.will_set(args.tema_estado, "offline", qos=1, retain=True)
    cli.connect(args.host, args.port, keepalive=10)
    cli.loop_start()
    cli.publish(args.tema_estado, "online", qos=1, retain=True)
    print(f"publicando {len(SENALES)} señales a {args.hz} Hz en {args.prefijo}/# (Ctrl+C para parar)")

    inicio = time.time()
    try:
        while True:
            ahora_ms = int(time.time() * 1000)
            for i, (path, unidad, plc, tipo) in enumerate(SENALES):
                s = {"path": path, "value": valor(tipo, time.time() - inicio, i), "ts_origin": ahora_ms - 3,
                     "ts_rx": ahora_ms, "quality": "BAD" if random.random() < args.malas else "GOOD",
                     "unit": unidad, "plc_id": plc}
                cli.publish(f"{args.prefijo}/{path}", json.dumps(s), qos=0, retain=True)
            time.sleep(1 / args.hz)
    except KeyboardInterrupt:
        pass
    finally:
        cli.publish(args.tema_estado, "offline", qos=1, retain=True).wait_for_publish(2)
        cli.disconnect()
        cli.loop_stop()


if __name__ == "__main__":
    main()
