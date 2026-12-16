# Despliegue completo de la pasarela (Docker Compose)

Levanta todo el sistema del PBL 2 en un equipo con Docker, desde cero y con una sola orden: la pasarela, un contenedor
por cada salida (OPC UA, Modbus TCP y TCP propio), el broker Mosquitto, el alimentador, InfluxDB y Grafana con los
paneles. Con los PLC reales o con 4 simulados.

```
  PLC ──UDP 5000──► pasarela ───────► mosquitto :1883 ──cplab/#──► alimentador ─► influxdb :8086 ─► grafana :3000
                    adquisición,          │
                    núcleo y salida       │ bus/#
                    MQTT                  ├─► salida-opcua  :4840
                    salud: :8000/salud    ├─► salida-modbus :502
                                          └─► salida-tcp    :5050
```

- **Un contenedor por salida.** El núcleo publica en el broker, en los topics internos `bus/#`, y cada salida tiene una
  copia del núcleo alimentada desde ahí ([src/core/bus.py](../src/core/bus.py)). Si una salida falla, las demás siguen.
- **La salida MQTT pública** (`cplab/#`) sigue dentro de la pasarela: así, con el broker caído guarda los cambios en cola
  y los envía al volver. Su servidor, Mosquitto, sí es un contenedor aparte.
- **Si cae el broker o la pasarela**, las demás salidas pasan sus valores a calidad mala en unos 3 s y se recuperan solas.
- Cada salida entra en el broker con su usuario y solo puede escribir su propio estado (`mosquitto/acl`, O1).
- La red de los PLC simulados es `internal`: no llegan a la red IT ni a Internet, ni al revés.
- Una sola imagen (`pbl2-pasarela`, `../Dockerfile`) para la pasarela, las salidas, el alimentador y los simuladores.
- Reutiliza sin copiarlos `../deploy/mqtt/mosquitto.conf` (tarea 2.6), y la fuente de datos y los
  paneles de `../deploy/grafana` (tareas 2.9 y 2.10).
- Todos los servicios tienen `restart: unless-stopped`: vuelven solos tras un fallo o un reinicio del equipo
  (si Docker arranca con el sistema: `sudo systemctl enable docker`).

## Requisitos

- Linux con Docker Engine y el plugin Compose (probado con Docker 29 y Compose 2.40 en Ubuntu 26.04).
- `bash` y `openssl` (para generar las claves).
- Libres en el equipo los puertos 502, 1883, 3000, 4840, 5050, 8000 y 8086.

En Ubuntu: `sudo apt install docker.io docker-compose-v2 && sudo usermod -aG docker $USER` y volver a iniciar
sesión.

## Puesta en marcha

Desde esta carpeta (`pasarela/despliegue`), una sola orden:

```bash
bash arrancar.sh
```

La primera vez arranca con los PLC simulados; con los reales, `bash arrancar.sh maqueta` (más abajo). Comprueba Docker, crea las claves la primera vez (`.env`, que no se versiona), construye la imagen, levanta todos los
servicios, espera a que estén listos y muestra las direcciones con el usuario y la clave de Grafana. La primera vez
tarda unos minutos, por la descarga de imágenes. Se puede repetir sin perder datos.

Es lo mismo que hacer a mano `bash preparar.sh` (solo la primera vez) y `docker compose up -d --build`. Para ver el
estado: `docker compose ps` (todos "Up"; pasarela, mosquitto, influxdb y grafana, además, "(healthy)").

| Qué | Dónde | Usuario |
|---|---|---|
| Grafana (paneles en la carpeta "PBL 2") | http://127.0.0.1:3000 | `GRAFANA_USUARIO` / `GRAFANA_CLAVE` de `.env` |
| InfluxDB | http://127.0.0.1:8086 | `INFLUX_USUARIO` / `INFLUX_CLAVE` |
| OPC UA | `opc.tcp://127.0.0.1:4840/pasarela/` | con certificado: ver "Conectar un cliente OPC UA" |
| Modbus TCP | 127.0.0.1:502 | mapa en `config/modbus_mapa_<entorno>.csv` |
| TCP propio | 127.0.0.1:5050 | probar: `docker compose exec salida-tcp python tools/tcp/cliente.py list cplab/` |
| MQTT | 127.0.0.1:1883 | `pasarela` / `alimentador` con sus claves de `.env` |
| Salud de la pasarela (JSON) | http://127.0.0.1:8000/salud | |

Los puertos se publican solo en 127.0.0.1. Para que los vean otros equipos de la red IT, poner su IP en
`IP_PUBLICADA` de `.env` y repetir `docker compose up -d`.

## Configuración (`config/`)

Toda la configuración está en `config/`, montada en el contenedor de la pasarela. **Se puede editar con el
sistema en marcha** (`<entorno>` es `simulacion` o `maqueta`): la pasarela revisa los ficheros cada 2 s y aplica solo lo que ha cambiado, sin
reiniciarse (A2, A3, A4). Si el cambio tiene un error, lo registra y sigue con la configuración anterior.

| Fichero | Qué define |
|---|---|
| `pasarela.ini` | salidas activas y sus opciones, conector de adquisición, tiempo máximo de recepción (D3) |
| `plcs_<entorno>.csv` | PLC atendidos: estación, plc_id, IP y fichero de variables |
| `variables/*.txt` | señales que se piden a cada PLC y su periodo (`alias = dirección:tipo = periodo_ms [unidad]`) |
| `modbus_mapa_<entorno>.csv` | dirección Modbus de cada señal |
| `opcua_clientes/` | certificados de los clientes OPC UA admitidos (no se versionan) |

Para añadir una salida nueva (un fichero en `src/outputs/` y su nombre en `activas`): [docs/nueva_salida.md](../docs/nueva_salida.md).

## Conectar un cliente OPC UA

Solo entran los clientes cuyo certificado esté en `config/opcua_clientes/` ([por qué y cómo](../docs/salida_opcua.md#seguridad)).
Con el cliente de prueba, que crea el suyo la primera vez:

```bash
alias cliente-opcua='docker compose exec salida-opcua python tools/opcua/cliente_opcua.py --pki /pki/cliente_prueba'
cliente-opcua cplab/prensa/fuerza                 # RECHAZADO: BadCertificateUntrusted
docker compose exec -T salida-opcua cat /pki/cliente_prueba/cliente.der > config/opcua_clientes/cliente_prueba.der
cliente-opcua cplab/prensa/fuerza --seguir 5      # ahora sí: valor, unidad, calidad y hora de origen
```

Con otro cliente (por ejemplo UaExpert): conectarse una vez, ver en `docker compose logs pasarela` su nombre y
huella, comprobar que es el suyo y admitirlo:
`docker compose exec -T salida-opcua cat /pki/opcua/rechazados/<huella>.der > config/opcua_clientes/<nombre>.der`.
Desde otro equipo, añadir antes la IP de este a `equipos` en `pasarela.ini`.

## Demostraciones

Ver lo que pasa: `docker compose logs -f pasarela` en otra terminal, y la salud con
`curl -s 127.0.0.1:8000/salud | python3 -m json.tool`.

**Leer la misma señal por cada salida (D1)**

```bash
# OPC UA
docker compose exec salida-opcua python tools/opcua/cliente_opcua.py --pki /pki/cliente_prueba cplab/prensa/fuerza
# Modbus: float32 en los registros 3000-3001, palabra alta primero
docker compose exec salida-modbus python -c "import sys,struct; sys.path.insert(0,'src/outputs'); import modbus_tcp as m; c=m.ModbusTCP('127.0.0.1',502); c.connect(); r=m.read_holding_register(c,3000,2); print(struct.unpack('>f',struct.pack('>HH',*r))[0])"
# MQTT (mensaje retenido)
docker compose exec mosquitto sh -c 'mosquitto_sub -u alimentador -P "$MQTT_CLAVE_ALIMENTADOR" -t cplab/prensa/fuerza -C 1 -v'
```

**Activar o desactivar una salida en directo (A3):** quitar `modbus` de `activas` en `config/pasarela.ini` y
guardar. En el log sale `salida modbus desactivada` y deja de estar en `salidas_activas` de `/salud`.
Volver a ponerla la arranca otra vez.

**Quitar o añadir un PLC en directo (A2):** comentar (con `#`) la línea de `prensa` en `config/plcs_simulacion.csv`.
Sus señales desaparecen del núcleo y la pasarela descarta y cuenta lo que siga llegando de esa IP
(`rechazados_ip`). Descomentarla lo vuelve a añadir.

**PLC que deja de enviar (D3):** `docker compose kill -s SIGUSR1 plc-sim-out` pausa el envío (la misma orden
lo reanuda). En 1 s sus señales pasan a calidad mala y salen las alarmas `perdida_plc` y `tiempo_recepcion`.
También vale `docker compose stop plc-sim-out` (PLC apagado) y `docker compose start plc-sim-out`.

**Pérdidas, duplicados y desorden (D2):** poner, por ejemplo, `SIM_PERDIDAS=0.05`, `SIM_DUPLICADOS=0.05` y
`SIM_DESORDEN=0.05` en `.env` y `docker compose up -d`. Los contadores por PLC están en `/salud`
(`adquisicion.plcs.<estación>`) y en los paneles. `docker compose kill -s SIGUSR2 plc-sim-out` provoca un salto
de 10 en la secuencia (10 perdidos).

**Una salida falla y las demás siguen (A1, §7.2):** `docker compose kill salida-opcua`: Modbus y MQTT siguen, y
`bash estado.sh` dice cuál falta. Vuelve con `docker compose start salida-opcua`. Si lo que falla es su proceso
(`docker compose exec salida-modbus python -c "import os; os.kill(1, 15)"`), la levanta Docker sola.

**Recuperación tras un fallo (§7.2):** `docker compose exec pasarela python -c "import os; os.kill(1, 15)"`
termina el proceso de la pasarela; Docker la vuelve a arrancar y en unos segundos está otra vez "healthy".
Con el broker caído (`docker compose stop mosquitto`), la salida MQTT guarda en cola y lo envía al volver.

**Escritura rechazada (O1):** cualquier escritura Modbus responde con la excepción 01. En OPC UA,
`cliente-opcua cplab/prensa/fuerza --escribir 0` responde `BadNotWritable`.

## Con la maqueta real

Preparar el equipo **una vez**:

1. **IP `172.21.0.200`** en la tarjeta de la red de los PLC: es a la que envían (`Ip_pasarela` de `FB_Telemetria`) y
   ningún otro equipo puede tenerla. Para que siga tras reiniciar, con NetworkManager:
   `sudo nmcli con mod "<conexión>" +ipv4.addresses 172.21.0.200/16 && sudo nmcli con up "<conexión>"`
   (conexiones: `nmcli con`). Para una prueba suelta: `sudo ip addr add 172.21.0.200/16 dev <tarjeta>`.
2. **`.env`**: `bash preparar.sh` si aún no existe, y rellenar `PLC_USUARIO` y `PLC_CLAVE` (servidor web de los PLC,
   usuario de solo lectura). Si un PLC tiene otros, `PLC_USUARIO_<ESTACION>` necesita añadirse también en `compose.yml`.
3. **Imagen construida con internet.** Si la red de la planta no lo tiene, ejecutar antes `bash arrancar.sh simulacion`
   en otra red.
4. **Hora de los PLC** (recomendado; si no, los datos se guardan con la hora de cada PLC): servidor NTP, aparte de este
   proyecto, `cd ../deploy/ntp && docker compose up -d`. Ver [docs/servidor_ntp.md](../docs/servidor_ntp.md).

Y arrancar, siempre con la misma orden:

```bash
bash arrancar.sh maqueta
```

Comprueba la IP y las claves, para el simulador si estaba en marcha y acaba con una tabla de los PLC: los 4 en línea y
ninguna señal sin resolver. Para volver a verla: `bash estado.sh`. Para volver al simulador: `bash arrancar.sh simulacion`.

| Fichero de `config/` | Maqueta | Simulación |
|---|---|---|
| PLC e IP | `plcs_maqueta.csv` | `plcs_simulacion.csv` |
| Variables | `variables/variables_<estación>.txt` | `variables/sim_<estación>.txt` |
| Tabla Modbus | `modbus_mapa_maqueta.csv` | `modbus_mapa_simulacion.csv` |

Al añadir una variable a un PLC, añadirla también a la tabla Modbus si se quiere leer por ahí.

Si un PLC sale sin conexión: `sudo tcpdump -ni <tarjeta> udp port 5000` debe mostrar un `PS` hacia el PLC cada 2 s y
sus datagramas de vuelta. Si no hay vuelta, revisar el bloque y su `Ip_pasarela` en TIA Portal.

Los 4 PLC reales, con estas IP y variables, se probaron el 15/12/2026 (rama `pbl2/despliegue-maqueta-pruebas`): 0
datagramas perdidos. **`arrancar.sh maqueta` y la tabla Modbus nueva están sin probar con ellos.** La separación en dos
tarjetas, OT e IT (O5), es un paso posterior.

## Parar, actualizar y empezar de cero

```bash
docker compose down              # para y borra los contenedores (los datos siguen en los volúmenes)
bash arrancar.sh                 # tras actualizar con git pull: reconstruye la imagen y reinicia lo que cambie
docker compose down -v && rm .env   # BORRA todos los datos (InfluxDB, Grafana, broker) y las claves
```

## Qué pasa con el histórico si algo se para

| Parado | Quién guarda los datos | Límite |
|---|---|---|
| Mosquitto | la salida MQTT de la pasarela, en memoria | 50 000 mensajes |
| Alimentador | Mosquitto, en su cola para el alimentador | 100 000 mensajes, 1 día |
| InfluxDB | el alimentador, en memoria | 200 000 líneas |

Al volver se envía todo con su marca de tiempo original. Comprobado con paradas de 30 s de cada uno: no faltan datos.
**Sí se pierde** lo que está en memoria si, durante la parada, se reinicia también quien lo guarda (la pasarela con el
broker caído, o el alimentador con InfluxDB caído), y lo que pase del límite. Con la pasarela parada no se recibe nada:
los PLC envían por UDP y no repiten.

## Problemas conocidos (pendientes)

- El alimentador usa el token de administración de InfluxDB: falta crear uno que solo pueda escribir.
- Grafana usa también el token de administración y falta el usuario de solo lectura del operario.
- Un datagrama desordenado se cuenta como perdido y duplicado, y `health()` del núcleo da siempre 0 en
  `duplicados` y `desordenados` (D2).
- El tiempo máximo de recepción es uno para todas las señales, no uno por señal (D3).
