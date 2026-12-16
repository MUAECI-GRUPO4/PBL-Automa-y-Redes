#!/usr/bin/env bash
# Resumen de si llegan datos de cada PLC y de las salidas. Uso: bash estado.sh
# Espera hasta 20 s a que estén todos los PLC. Termina con error si falta alguno o hay una salida con fallo.
set -euo pipefail
cd "$(dirname "$0")"
docker compose exec -T pasarela python - <<'PY'
import json, sys, time, urllib.request
fin = time.monotonic() + 20
while True:
    d = json.load(urllib.request.urlopen("http://127.0.0.1:8000/salud", timeout=5))
    plcs = d["adquisicion"]["plcs"]
    listo = all(p["en_linea"] for p in d["plc"].values()) and not any(c["pendientes_catalogo"] for c in plcs.values())
    listo = listo and not d["errores_salida"]
    if listo or time.monotonic() > fin:
        break
    time.sleep(1)
print(f"{'PLC':<11}{'IP':<14}{'estado':<15}{'señales':>8}{'perdidos':>10}  sin resolver")
for nombre, c in plcs.items():
    p = d["plc"][nombre]
    estado = "en línea" if p["en_linea"] else "SIN CONEXIÓN"
    print(f"{nombre:<11}{c['ip']:<14}{estado:<15}{c['ranuras']:>8}{c['perdidos']:>10}  {c['pendientes_catalogo'] or '-'}")
print("Salidas:", ", ".join(d["salidas_activas"]) or "ninguna")
for nombre, error in d["errores_salida"].items():
    print(f"  ERROR en la salida {nombre}: {error}")
if d["error_config"]:
    print("  ERROR en la configuración (sigue la anterior):", d["error_config"])
if any(c["pendientes_catalogo"] for c in plcs.values()):
    print("Sin resolver: variables por nombre que no se han encontrado en el PLC. Revisar PLC_USUARIO, PLC_CLAVE y")
    print("su servidor web: docker compose logs pasarela | grep -i cat")
sys.exit(0 if listo and not d["errores_salida"] and not d["error_config"] else 1)
PY
