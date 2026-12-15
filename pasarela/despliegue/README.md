# Despliegue completo de la pasarela (Docker Compose)

Levanta todo el sistema del PBL 2 en un equipo con Docker, desde cero y con una sola orden: 4 PLC simulados,
la pasarela (adquisición + núcleo + salidas MQTT, OPC UA y Modbus TCP), el broker Mosquitto, el alimentador
de InfluxDB, InfluxDB y Grafana con los paneles.

```
  red OT (interna, 10.250.0.0/24)            red IT
  plc-sim-camara    10.250.0.11 ─┐
  plc-sim-backcover 10.250.0.12 ─┤ UDP 5000                ┌─► mosquitto :1883 ─► alimentador ─► influxdb :8086 ─► grafana :3000
  plc-sim-prensa    10.250.0.13 ─┼──────────► pasarela ────┼─► OPC UA    :4840
  plc-sim-out       10.250.0.14 ─┘            10.250.0.200 └─► Modbus TCP :502        salud: :8000/salud
```

- Solo la pasarela está en las dos redes. La red OT es `internal`: los PLC no llegan a la red IT ni a
  Internet, y desde la red IT no se llega a los PLC (O5).
- Una sola imagen (`pbl2-pasarela`, `../Dockerfile`) para la pasarela, el alimentador y los simuladores.
- Reutiliza sin copiarlos `../deploy/mqtt/mosquitto.conf` y `acl` (tarea 2.6), y la fuente de datos y los
  paneles de `../deploy/grafana` (tareas 2.9 y 2.10).
- Todos los servicios tienen `restart: unless-stopped`: vuelven solos tras un fallo o un reinicio del equipo
  (si Docker arranca con el sistema: `sudo systemctl enable docker`).

## Requisitos

- Linux con Docker Engine y el plugin Compose (probado con Docker 29 y Compose 2.40 en Ubuntu 26.04).
- `bash` y `openssl` (para generar las claves).
- Libres en el equipo los puertos 502, 1883, 3000, 4840, 8000 y 8086.

En Ubuntu: `sudo apt install docker.io docker-compose-v2 && sudo usermod -aG docker $USER` y volver a iniciar
sesión.

## Puesta en marcha

Desde esta carpeta (`pasarela/despliegue`), una sola orden:

```bash
bash arrancar.sh
```

Comprueba Docker, crea las claves la primera vez (`.env`, que no se versiona), construye la imagen, levanta todos los
servicios, espera a que estén listos y muestra las direcciones con el usuario y la clave de Grafana. La primera vez
tarda unos minutos, por la descarga de imágenes. Se puede repetir sin perder datos.

Es lo mismo que hacer a mano `bash preparar.sh` (solo la primera vez) y `docker compose up -d --build`. Para ver el
estado: `docker compose ps` (todos "Up"; pasarela, mosquitto, influxdb y grafana, además, "(healthy)").

| Qué | Dónde | Usuario |
|---|---|---|
| Grafana (paneles en la carpeta "PBL 2") | http://127.0.0.1:3000 | `GRAFANA_USUARIO` / `GRAFANA_CLAVE` de `.env` |
| InfluxDB | http://127.0.0.1:8086 | `INFLUX_USUARIO` / `INFLUX_CLAVE` |
| OPC UA | `opc.tcp://127.0.0.1:4840/pasarela/` | con certificado: ver "Conectar un cliente OPC UA" |
| Modbus TCP | 127.0.0.1:502 | mapa en `config/modbus_mapa.csv` |
| MQTT | 127.0.0.1:1883 | `pasarela` / `alimentador` con sus claves de `.env` |
| Salud de la pasarela (JSON) | http://127.0.0.1:8000/salud | |

Los puertos se publican solo en 127.0.0.1. Para que los vean otros equipos de la red IT, poner su IP en
`IP_PUBLICADA` de `.env` y repetir `docker compose up -d`.

## Configuración (`config/`)

Toda la configuración está en `config/`, montada en el contenedor de la pasarela. **Se puede editar con el
sistema en marcha**: la pasarela revisa los ficheros cada 2 s y aplica solo lo que ha cambiado, sin
reiniciarse (A2, A3, A4). Si el cambio tiene un error, lo registra y sigue con la configuración anterior.

| Fichero | Qué define |
|---|---|
| `pasarela.ini` | salidas activas y sus opciones, conector de adquisición, tiempo máximo de recepción (D3) |
| `plcs.csv` | PLC atendidos: estación, plc_id, IP y fichero de variables |
| `variables/*.txt` | señales que se piden a cada PLC y su periodo (`alias = dirección:tipo = periodo_ms [unidad]`) |
| `modbus_mapa.csv` | dirección Modbus de cada señal |
| `opcua_clientes/` | certificados de los clientes OPC UA admitidos (no se versionan) |

Para añadir una salida nueva (un fichero en `src/outputs/` y su nombre en `activas`): [docs/nueva_salida.md](../docs/nueva_salida.md).

## Conectar un cliente OPC UA

Solo entran los clientes cuyo certificado esté en `config/opcua_clientes/` ([por qué y cómo](../docs/salida_opcua.md#seguridad)).
Con el cliente de prueba, que crea el suyo la primera vez:

```bash
alias cliente-opcua='docker compose exec pasarela python tools/opcua/cliente_opcua.py --pki /pki/cliente_prueba'
cliente-opcua cplab/prensa/fuerza                 # RECHAZADO: BadCertificateUntrusted
docker compose exec -T pasarela cat /pki/cliente_prueba/cliente.der > config/opcua_clientes/cliente_prueba.der
cliente-opcua cplab/prensa/fuerza --seguir 5      # ahora sí: valor, unidad, calidad y hora de origen
```

Con otro cliente (por ejemplo UaExpert): conectarse una vez, ver en `docker compose logs pasarela` su nombre y
huella, comprobar que es el suyo y admitirlo:
`docker compose exec -T pasarela cat /pki/opcua/rechazados/<huella>.der > config/opcua_clientes/<nombre>.der`.
Desde otro equipo, añadir antes la IP de este a `equipos` en `pasarela.ini`.

## Demostraciones

Ver lo que pasa: `docker compose logs -f pasarela` en otra terminal, y la salud con
`curl -s 127.0.0.1:8000/salud | python3 -m json.tool`.

**Leer la misma señal por cada salida (D1)**

```bash
# OPC UA
docker compose exec pasarela python tools/opcua/cliente_opcua.py --pki /pki/cliente_prueba cplab/prensa/fuerza
# Modbus: float32 en los registros 3000-3001, palabra alta primero
docker compose exec pasarela python -c "import sys,struct; sys.path.insert(0,'src/outputs'); import modbus_tcp as m; c=m.ModbusTCP('127.0.0.1',502); c.connect(); r=m.read_holding_register(c,3000,2); print(struct.unpack('>f',struct.pack('>HH',*r))[0])"
# MQTT (mensaje retenido)
docker compose exec mosquitto sh -c 'mosquitto_sub -u alimentador -P "$MQTT_CLAVE_ALIMENTADOR" -t cplab/prensa/fuerza -C 1 -v'
```

**Activar o desactivar una salida en directo (A3):** quitar `modbus` de `activas` en `config/pasarela.ini` y
guardar. En el log sale `salida modbus desactivada` y deja de estar en `salidas_activas` de `/salud`.
Volver a ponerla la arranca otra vez.

**Quitar o añadir un PLC en directo (A2):** comentar (con `#`) la línea de `prensa` en `config/plcs.csv`.
Sus señales desaparecen del núcleo y la pasarela descarta y cuenta lo que siga llegando de esa IP
(`rechazados_ip`). Descomentarla lo vuelve a añadir.

**PLC que deja de enviar (D3):** `docker compose kill -s SIGUSR1 plc-sim-out` pausa el envío (la misma orden
lo reanuda). En 1 s sus señales pasan a calidad mala y salen las alarmas `perdida_plc` y `tiempo_recepcion`.
También vale `docker compose stop plc-sim-out` (PLC apagado) y `docker compose start plc-sim-out`.

**Pérdidas, duplicados y desorden (D2):** poner, por ejemplo, `SIM_PERDIDAS=0.05`, `SIM_DUPLICADOS=0.05` y
`SIM_DESORDEN=0.05` en `.env` y `docker compose up -d`. Los contadores por PLC están en `/salud`
(`adquisicion.plcs.<estación>`) y en los paneles. `docker compose kill -s SIGUSR2 plc-sim-out` provoca un salto
de 10 en la secuencia (10 perdidos).

**Recuperación tras un fallo (§7.2):** `docker compose exec pasarela python -c "import os; os.kill(1, 15)"`
termina el proceso de la pasarela; Docker la vuelve a arrancar y en unos segundos está otra vez "healthy".
Con el broker caído (`docker compose stop mosquitto`), la salida MQTT guarda en cola y lo envía al volver.

**Escritura rechazada (O1):** cualquier escritura Modbus responde con la excepción 01. En OPC UA,
`cliente-opcua cplab/prensa/fuerza --escribir 0` responde `BadNotWritable`.

## Cambiar el simulador por la maqueta real

Con el equipo en la misma red que los PLC. No hay que tocar código. Desde esta carpeta:

1. **IP del equipo.** Los PLC envían siempre a `172.21.0.200` (`Ip_pasarela` de `FB_Telemetria`): el equipo tiene que
   tener esa IP, y ningún otro de la red. Para una prueba (se pierde al reiniciar):
   `sudo ip addr add 172.21.0.200/16 dev <tarjeta>`. Comprobar con `ping 172.21.10.1`.
2. **Parar el simulador**, antes de tocar `.env`: `docker compose down`.
3. **`.env`** (lo crea `arrancar.sh` la primera vez; también `bash preparar.sh`):
   - `COMPOSE_PROFILES=` vacío, sin simuladores.
   - `IP_PLANTA=172.21.0.200`, donde se reciben los datagramas (UDP 5000).
   - `IP_PUBLICADA`: `127.0.0.1` si todo se mira desde este equipo; su IP para entrar desde otros.
   - `PLC_USUARIO` y `PLC_CLAVE` del servidor web de los PLC, solo para las variables por nombre (las de `out`). Sin
     ellos funcionan las de dirección directa (`IB0`, `DB8.DBB0`...).
4. **Variables y mapa Modbus reales:**
   `cp ../config/variables/variables_*.txt config/variables/ && cp ../config/modbus_mapa.csv config/`
5. **`config/plcs.csv`:** las IP de los PLC. Solo los que ya tengan `FB_Telemetria` cargado:
   ```
   estacion,plc_id,ip,variables
   out,4,172.21.10.1,variables/variables_out.txt
   backcover,2,172.21.6.1,variables/variables_backcover_db8.txt
   ```
6. **Arrancar:** `bash arrancar.sh`. En http://127.0.0.1:8000/salud (o la IP de `IP_PUBLICADA`), cada PLC debe salir
   con `en_linea: true` y `recibidos` subiendo.

La primera construcción de la imagen necesita internet. Si la red de la planta no lo tiene, ejecutar antes
`bash arrancar.sh` en otra red.

Si un PLC no aparece en línea: `sudo tcpdump -ni <tarjeta> udp port 5000` debe mostrar un `PS` hacia el PLC cada 2 s y
sus datagramas de vuelta. Si no hay vuelta, revisar el bloque y su `Ip_pasarela` en TIA Portal.

Probado con PLC simulados en otros equipos (virtuales) con las IP reales; **falta probarlo con los PLC reales**.
La separación en dos tarjetas, OT e IT (O5), es un paso posterior.

## Parar, actualizar y empezar de cero

```bash
docker compose down              # para y borra los contenedores (los datos siguen en los volúmenes)
docker compose up -d --build     # tras cambiar el código: reconstruye la imagen y reinicia lo que cambie
docker compose down -v && rm .env   # BORRA todos los datos (InfluxDB, Grafana, broker) y las claves
```

## Problemas conocidos (pendientes)

- El alimentador usa el token de administración de InfluxDB: falta crear uno que solo pueda escribir.
- Grafana usa también el token de administración y falta el usuario de solo lectura del operario.
- Un datagrama desordenado se cuenta como perdido y duplicado, y `health()` del núcleo da siempre 0 en
  `duplicados` y `desordenados` (D2).
- El tiempo máximo de recepción es uno para todas las señales, no uno por señal (D3).
- Las salidas escuchan en todas las interfaces de la pasarela, también en la OT: deberían escuchar solo en
  la IT (O6).
- Falta la salida TCP con protocolo propio y el diseño por servicios (un contenedor por salida) para
  compararlo con este.
