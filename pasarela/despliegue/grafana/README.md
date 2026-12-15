# Paneles de la maqueta, monitorización de contenedores y capturas

Rama de pruebas con la maqueta real (sale de `pbl2/despliegue-maqueta`, PR #12). Sin PR: sirve para probar y comparar.

## Qué añade

| Fichero | Qué es |
|---|---|
| `../config/plcs.csv` | Los 4 PLC reales: Cámara 172.21.5.1, BackCover 172.21.6.1, Prensa 172.21.7.1, Out 172.21.10.1 |
| `../config/variables/variables_<estación>.txt` | Señales con los nombres que esperan los paneles (`estado/*`, `palet/*`, `proceso/*`, `alarmas/*`, `es/*`), resueltas por el catálogo del servidor web del PLC. El DB910 era de prueba: no se usa |
| `generar_maqueta.py` → `maqueta.json` | Panel «CP Lab · Maqueta en vivo»: estado de la línea, recorrido del palet, comunicaciones y, por estación, etapas, estancia y E/S bit a bit |
| `generar_seguimiento.py` → `seguimiento.json` | Panel «CP Lab · Seguimiento de la pieza»: historial de estados, palet dentro de cada estación y tabla de paso de cada palet |
| `generar_contenedores.py` → `contenedores.json` | Panel «CP Lab · Contenedores»: estado, healthcheck, reinicios, CPU, memoria y red |
| `../compose.monitor.yml`, `../telegraf/telegraf.conf` | Telegraf (lee el socket de Docker y escribe `docker_*` en InfluxDB) y el renderizador de imágenes de Grafana |
| `capturar.py` | PNG de cada panel completo y de cada gráfica, para la memoria |

El estado, la estancia y el tiempo entre palets se calculan en Flux a partir de `estado/etapa_gestion` (regla de
`Estado_general` de la HMI). BackCover y Prensa no leen el byte del id del tag (máscara RFID): su palet se deduce como
el último que salió de Cámara (columna «Id» = «deducido»). Con dos palets a la vez entre Cámara y Prensa puede fallar.

## Puesta en marcha

En `.env`, además de lo del README del despliegue (`COMPOSE_PROFILES=` vacío, `IP_PLANTA=172.21.0.200`,
`PLC_USUARIO` y `PLC_CLAVE`):

```
COMPOSE_FILE=compose.yml:compose.monitor.yml
DOCKER_GID=<grupo de /var/run/docker.sock: stat -c %g /var/run/docker.sock>
```

Después `bash arrancar.sh` y subir los paneles a Grafana (se guardan en su base de datos, en la carpeta «PBL 2»):

```bash
cd grafana
python3 generar_maqueta.py && python3 generar_seguimiento.py && python3 generar_contenedores.py
python3 - <<'FIN'
import json, base64, urllib.request
env = dict(l.strip().split("=", 1) for l in open("../.env") if "=" in l and not l.startswith("#"))
cab = {"Authorization": "Basic " + base64.b64encode(f"{env['GRAFANA_USUARIO']}:{env['GRAFANA_CLAVE']}".encode()).decode(),
       "Content-Type": "application/json"}
def api(ruta, datos=None):
    return json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:3000" + ruta, json.dumps(datos).encode() if datos else None, cab)))
carpeta = next(c["uid"] for c in api("/api/folders") if c["title"] == "PBL 2")
for f in ("maqueta.json", "seguimiento.json", "contenedores.json"):
    print(f, api("/api/dashboards/db", {"dashboard": json.load(open(f)), "folderUid": carpeta, "overwrite": True})["status"])
FIN
python3 capturar.py ../capturas now-40m now     # opcional: imágenes para la memoria (carpeta ignorada por git)
```

`generar_maqueta.py` acepta el catálogo de los PLC (TSV `estación, nombre, tipo, dirección`) para poner la dirección
de cada E/S; sin él la saca del comentario `# %I0.0` de los ficheros de variables.

## Trampas encontradas

- Grafana 12: en un panel *state timeline* con color en modo «umbrales» se ignoran los mapeos de valor y se pinta una
  sola barra gris con «-∞+». Usar color fijo.
- Pasarela: al quitar o renombrar una señal en un fichero de variables en directo, su alarma `tiempo_recepcion` sigue
  activa hasta `docker compose restart pasarela`.
- El socket de Docker que lee Telegraf da control total sobre el equipo: Telegraf va solo en la red `it`, sin puertos.

Probado el 15/12/2026 con los 4 PLC reales en la maqueta: 0 datagramas perdidos, catálogo cargado en los 4 y palets 4–9
seguidos de Cámara a Out. Falta: el id de palet en BackCover y Prensa con varios palets a la vez, y probar en otro equipo.
