# Salida OPC UA

**Estado:** primera versión, pendiente de que el grupo acuerde el formato del bus MQTT.

Publica cada `Signal` del núcleo como una variable OPC UA de solo lectura. Implementa `OutputConnector` ([contratos.md §2](contratos.md)): solo usa `subscribe()` y `snapshot()` del núcleo, así que el mismo código sirve con el núcleo en el mismo proceso o en su propio contenedor, leyendo del broker.

| Fichero | Qué es |
|---|---|
| `src/outputs/opcua.py` | `SalidaOpcua` (el conector) y `main()` para ejecutarlo como servicio aislado |
| `src/outputs/nucleo_mqtt.py` | Núcleo remoto **provisional**: implementa la parte de lectura de `Core` a partir del broker. Se moverá a `src/core/` cuando se acuerde el bus |
| `tools/opcua/publicar_prueba.py` | Publica señales simuladas en el broker, para probar sin PLC ni adquisición |
| `tools/opcua/test_salida_opcua.py` | Pruebas sin broker: servidor OPC UA real con un núcleo falso y un cliente asyncua |
| `deploy/salida-opcua/Dockerfile` | Imagen del servicio (`python:3.14-slim`, usuario sin privilegios) |

## Espacio de direcciones

Espacio de nombres `urn:muaeci-grupo4:pasarela` (su índice lo da el servidor; los clientes lo buscan por URI).

```
Objects/Pasarela/
  planta/estacion_a/nivel        NodeId ns=<i>;s=planta/estacion_a/nivel
    Unidad  (String)             del campo unit
    PlcId   (Int32)              del campo plc_id
  _estado/
    Nodos, Actualizaciones, Descartadas, BusConectado
```

- Las carpetas salen de los segmentos del `path`. Los nodos se crean con el primer valor que llega (el snapshot al arrancar trae todos los que ya existen).
- Tipo de la variable, fijado con el primer valor: `bool` a Boolean, `int` a Int32 (Int64 si no cabe), `float` a Double. Si después llega un valor que no encaja (por ejemplo un `float` en un Boolean), se descarta y se cuenta en `Descartadas`.
- `quality` GOOD a StatusCode `Good`; BAD a `Bad` (§4). Con `Bad` el cliente recibe el valor vacío (Null), porque un dato malo no es fiable; el tipo del nodo no cambia. `ts_origin` va en SourceTimestamp y la hora de escritura en ServerTimestamp.
- Solo lectura (O1): las variables no son escribibles y no hay métodos. Una escritura desde un cliente devuelve `BadUserAccessDenied`.
- Seguridad: sin cifrado y con acceso anónimo, pensado para la red aislada de la demo.

## Formato del bus que se supone (provisional)

Mientras no esté en `contratos.md`, `nucleo_mqtt.py` espera:

- **Una señal por tema, retenido:** `<prefijo>/<path>`, por ejemplo `pasarela/senal/planta/estacion_a/nivel`. El cuerpo es el `Signal` en JSON con exactamente los campos del contrato:
  `{"path":"planta/estacion_a/nivel","value":1.5,"ts_origin":1765000000000,"ts_rx":1765000000005,"quality":"GOOD","unit":"m","plc_id":1}`.
  Al ser retenido, una salida que arranca o se reconecta recibe enseguida el último valor de todas las señales.
- **Estado del publicador (opcional):** `online` / `offline` retenido en `tema_estado`, con `offline` como Last Will. Si llega `offline`, o se pierde la conexión con el broker, el núcleo remoto pasa todas las señales a BAD y avisa a las salidas. La calidad la sigue decidiendo el núcleo; la salida OPC UA solo la copia.

Se rechazan y se cuentan (`rechazados` en `health()`) los mensajes con JSON inválido, campos que faltan o con tipo erróneo, `quality` distinta de GOOD/BAD o un tema que no coincide con `path`.

## Configuración

Secciones nuevas de `config/pasarela.ini`. Todas las opciones tienen valor por defecto, así que se puede arrancar sin fichero. Cuando se acuerden, se añaden a `config/ejemplo.ini`.

```ini
[outputs.opcua]
endpoint = opc.tcp://0.0.0.0:4840/pasarela/
nombre = Pasarela PBL2 Grupo 4
uri_espacio = urn:muaeci-grupo4:pasarela
# cada cuánto se refresca Objects/Pasarela/_estado
periodo_estado_s = 1

[bus.mqtt]
host = localhost
port = 1883
prefijo = pasarela/senal
# vacío para no vigilar al publicador
tema_estado = pasarela/estado/adquisicion
# usuario y clave solo si el broker los pide; nunca en ejemplo.ini
```

## Probar

Requiere Python 3.11 o superior (objetivo 3.14) y las dependencias fijadas en `requirements.txt`. Desde la carpeta `pasarela/`:

```sh
python -m venv .venv && .venv\Scripts\activate         # Linux: source .venv/bin/activate
pip install -r requirements.txt
python tools/opcua/test_salida_opcua.py                # pruebas sin broker

# con un broker en localhost:1883
python tools/opcua/publicar_prueba.py                  # terminal 1: señales simuladas
python src/outputs/opcua.py                            # terminal 2: salida OPC UA
```

Después conectar un cliente OPC UA (UaExpert, o `uals`/`uaread` de asyncua) a `opc.tcp://localhost:4840/pasarela/`. Al parar el publicador, todas las variables deben pasar a `Bad` en menos de un segundo, y si muere sin avisar, en lo que tarde el broker en detectar el keepalive (unos 15 s).

En Docker:

```sh
docker build -f deploy/salida-opcua/Dockerfile -t pbl2/salida-opcua .
docker run --rm -p 4840:4840 -v ./config/pasarela.ini:/app/config/pasarela.ini:ro pbl2/salida-opcua
```

Dentro de Docker, `host` en `[bus.mqtt]` es el nombre del servicio del broker en la red de Compose, no `localhost`.

## Pendiente

1. Acordar el formato del bus en `contratos.md` y ajustar `nucleo_mqtt.py` si cambia.
2. Usar el `Signal` del núcleo cuando exista; hasta entonces `nucleo_mqtt.py` lleva una copia exacta del contrato.
3. Añadir el servicio al `docker-compose.yml` junto al broker, cuando el broker esté.
4. Medidas de CPU y memoria con `docker stats` y los contadores de `health()`.
