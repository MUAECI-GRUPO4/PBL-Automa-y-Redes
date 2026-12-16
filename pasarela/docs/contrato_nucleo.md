# Contrato de uso del núcleo (entradas y salidas)

**Estado:** núcleo hecho (`src/core/nucleo.py`); salida MQTT hecha (`src/outputs/mqtt.py`).
Amplía el apartado 2 de [`contratos.md`](contratos.md): la interfaz `Core` de allí (`ingest`, `subscribe`,
`snapshot`, `health`) se mantiene y el núcleo real añade `buzon`, `get` y `quitar`.

Toda entrada y toda salida de la pasarela se comunica **solo a través del núcleo** y con estas reglas. Quien las
cumple puede añadir un PLC o un protocolo sin tocar el núcleo ni las piezas de los demás.

```
                                         ┌─ SalidaMqtt   (Signal → JSON)         ─► Mosquitto ─► alimentador ─► InfluxDB ─► Grafana
PLC ─UDP─► entrada (forma Signal) ─► NÚCLEO ─┼─ SalidaOpcUa  (Signal → nodo OPC UA)  ─► clientes OPC UA          (por hacer)
                                         └─ SalidaModbus (Signal → registros)    ─► maestro Modbus           (por hacer)
```

## 1. Quién traduce

- **El núcleo no conoce ningún protocolo.** Guarda y reparte objetos `Signal` en memoria.
- **Los clientes externos tampoco.** Grafana, un SCADA OPC UA o un maestro Modbus reciben su protocolo nativo.
- **Traduce la salida de cada protocolo:** una clase en `src/outputs/`, una por protocolo, que lee `Signal` del
  núcleo y la convierte. Para un protocolo nuevo se escribe **una salida nueva**; no se toca la entrada, ni el
  núcleo, ni las demás salidas, ni se crea otro programa de entrada.

## 2. La señal común: `Signal`

`@dataclass(frozen=True)` en `src/core/nucleo.py`: inmutable, objeto Python (no JSON).

| Campo | Tipo | Ejemplo |
|---|---|---|
| `path` | texto `planta/estacion/senal`, minúsculas | `cplab/backcover/db8/dbb0` |
| `value` | `bool`, `int` o `float` (nunca texto) | `21` |
| `ts_origin` | ms UTC, marca del PLC | `1796816316123` |
| `ts_rx` | ms UTC, llegada a la pasarela | `1796816316131` |
| `quality` | `"GOOD"` o `"BAD"` | `"GOOD"` |
| `unit` | texto, vacío si no aplica | `"ms"` |
| `plc_id` | entero: camara 1, backcover 2, prensa 3, out 4 | `2` |

Ojo: en Python `True` también es `int`. Para saber el tipo, comprobar `bool` **antes** que `int` (como `tipo_de()` en `src/outputs/mqtt.py`).

## 3. Interfaz del núcleo

```python
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))   # desde tools/
from core.nucleo import Nucleo, Signal, MODO_ULTIMO, MODO_COLA, ahora_ms
```

| Función | Para qué | Quién la usa |
|---|---|---|
| `ingest(signal)` | Entregar un dato. Solo reparte los **cambios** (valor o calidad) | entradas |
| `buzon(nombre, modo="ultimo", prefijo="")` → `Buzon` | Buzón propio de una salida | OPC UA, TCP |
| `Buzon.sacar(timeout=1.0)` → `list[Signal]` | Todo lo pendiente de una vez; **lista vacía** si no llega nada en `timeout` | el hilo de la salida |
| `subscribe(cb)` | El núcleo llama a `cb(signal)` por cada cambio, en un hilo propio de esa salida | MQTT |
| `get(path)` → `Signal` o `None` | Último valor de una señal | Modbus, TCP (petición por nombre) |
| `snapshot(prefijo="")` → `dict[path, Signal]` | Copia de todas las señales (o de una estación) | estado inicial de cualquier salida |
| `quitar(buzon)` | Dar de baja una salida (cierra su buzón) | al parar |
| `health()` | Salud: ver abajo | panel de salud |
| `start()` / `stop()` | Vigilante de tiempo: señal callada más de `tiempo_max_ms` → pasa a BAD y se reparte | programa principal |

**Modos del buzón:**
- `"ultimo"` (por defecto, telemetría): guarda solo el último valor de cada señal. Si llega otro antes de que la salida lo recoja, lo pisa. Nunca entrega un dato atrasado y la memoria está acotada. **Es el que conviene a OPC UA y Modbus.**
- `"cola"` (eventos, alarmas): guarda todos en orden hasta `max_cola`; los que no caben se cuentan en `descartadas`.

**`health()`** devuelve `{"plc": {...}, "recepcion": {...}, "alarmas": [...], "nucleo": {...}, "salidas": {...}}`.
En `salidas` aparecen los contadores del buzón de cada salida por su `nombre` (`recibidas`, `entregadas`,
`fusionadas`, `descartadas`, `errores`, `pendientes`): una salida nueva sale ahí sola, sin hacer nada.

## 4. Reglas para las entradas (conector UDP, simulador)

1. Entregan con `nucleo.ingest(signal)` en cuanto llega el dato. Nunca escriben en la tabla ni en los buzones.
2. La `Signal` va completa y con tipos válidos. Con error de lectura se repite el último valor con `quality="BAD"`.
   Una calidad distinta de `GOOD`/`BAD` se rechaza y se cuenta en `rechazados`.
3. Entregan todo lo que llega, aunque no cambie: el núcleo filtra los cambios y necesita cada llegada para medir
   el tiempo de recepción.
4. Declaran los PLC al crear el núcleo (`Nucleo(plcs={"backcover": 2, ...})`), para que uno que nunca envía salga fuera de línea.

## 5. Reglas para las salidas (MQTT, OPC UA, Modbus TCP, TCP propio)

1. **Una clase en `src/outputs/<protocolo>.py` con `start(core)` y `stop()`.** Solo importa `core.nucleo`
   (si le hace falta) y su librería de protocolo; nada de la entrada ni de `tools/telemetria/servidor.py`.
2. **Modelo de lectura:** `buzon()` + `sacar()` en su propio hilo (OPC UA); `subscribe(cb)` (MQTT); o
   `get()` / `snapshot()` cuando un cliente pregunta (Modbus, TCP propio: ver `docs/salida_tcp.md` §5).
3. **En `start()`, primero el buzón y después `snapshot()`** para el estado inicial. En ese orden no se pierde
   ningún cambio que ocurra entre medias. Si el mismo `path` llega por los dos lados, gana el de `ts_rx` mayor.
4. **No modifica la `Signal`**: la traduce dentro de la propia salida.
5. **La calidad se ve en su protocolo:** un BAD nunca se presenta como un valor bueno.
6. **Solo lectura:** ninguna salida escribe hacia el PLC, y sus clientes no pueden escribir (nodos o registros de solo lectura).
7. **No deja escapar excepciones** del hilo: las registra y las cuenta. Cada salida trata sus propios fallos de red.
8. **`stop()`** llama a `core.quitar(buzon)`, para el hilo (con `join`) y cierra su servidor o conexión.
9. **Las señales aparecen solas:** no hay lista fija. La salida crea el nodo, topic o lo que toque la primera vez
   que llega un `path` nuevo.

Cada salida tiene su buzón y su hilo: funcionan en paralelo, y una salida lenta o caída no frena a la entrada ni
a las demás (probado: con un suscriptor bloqueado, la entrada mete 5000 señales en menos de 2 s).

## 6. Traducción de `Signal` a cada protocolo

| `Signal` | MQTT (hecha) | OPC UA | Modbus TCP |
|---|---|---|---|
| `path` | topic `cplab/<estación>/<señal>` | nodo `Objects/cplab/<estación>/<señal>` (una carpeta por tramo del path) | dirección fija de una tabla acordada |
| `value` | `"v"` en el JSON, tipo en `"t"` (`b`, `i`, `f`) | Value con su tipo: Boolean, Int32, Float | `bool` → coil; `int` → 1 registro; `float`/`dint` → 2 registros |
| `quality` | `"q"`: `"good"` o `"bad"` | StatusCode `Good` / `Bad` | bit o registro de estado aparte (a acordar) |
| `ts_origin`, `ts_rx` | `"ts"` y `"ts_rx"` | SourceTimestamp y ServerTimestamp | no tiene |

Ejemplo MQTT, retenido en `cplab/backcover/db8/dbb0`: `{"v":21,"t":"i","ts":1796816316123,"ts_rx":1796816316131,"q":"good"}`

## 7. Una sola entrada para todos los protocolos

El PLC envía siempre al puerto UDP 5000 y solo un programa del PC puede tenerlo abierto (una segunda instancia
muere con `WinError 10048`). Por eso hay **un solo programa**, **`src/main.py`**, con una sola entrada,
**`src/acq/puente_nucleo.py`** (reutiliza la telemetría de DL, `tools/telemetria/servidor.py`, y entrega cada valor
al núcleo como `Signal`), y todas las salidas.

**`main.py` crea el núcleo y lo arranca, pero no mueve ningún dato.** Solo monta las piezas, les da el mismo
núcleo y, al final, las para en orden:

```python
nucleo = NucleoPuente(estacion, plc_id, tiempo_max_ms=...)   # 1. crea el núcleo
puente = PuenteNucleo(plc, estacion, plc_id, nucleo)         #    y se lo da a la entrada
for s in salidas:
    s.start(nucleo)                                          # 2. se lo da a cada salida (ya escuchando)
nucleo.start()                                               # 3. arranca el vigilante (señal callada → BAD)
puente.iniciar_udp()                                         # 4. la entrada escucha el UDP 5000: llegan datos
...                                                          #    espera hasta Ctrl+C
puente.detener(); s.stop(); nucleo.stop()                    # 5. al parar, al revés
```

**Una vez arrancado, los datos no pasan por `main.py`**: van directamente de la entrada al núcleo y del núcleo a
cada salida, cada una en su hilo:

```
PLC ─UDP─► puente_nucleo.recibir() ──nucleo.ingest(Signal)──► NÚCLEO ──subscribe──► SalidaMqtt  ─► Mosquitto
                                                                     └──buzon─────► SalidaOpcUa ─► clientes OPC UA
```

- **La entrada** (`puente_nucleo`) llama a `nucleo.ingest()` por cada valor de cada datagrama que llega.
- **Cada salida** se engancha al núcleo en su `start(nucleo)` (MQTT con `subscribe`, OPC UA con `buzon`) y después
  recibe los cambios en su propio hilo.
- **`main.py`** solo crea los objetos, les pasa el núcleo y los para.

Las salidas se eligen al arrancar:

```
python src/main.py --plc 172.21.6.1 --estacion backcover --plc-id 2 --subs config/variables/variables_backcover_db8.txt --salidas mqtt
```

Para añadir una salida: su clase en `src/outputs/`, su nombre en `SALIDAS` y su creación en `crear_salida()` de
`src/main.py`. La entrada y el núcleo no se tocan. Hoy la entrada atiende **1 PLC por instancia**; el conector de
los 4 PLC por un solo socket queda pendiente (tarea 2.3).

### Salidas en otro contenedor

En `despliegue/`, el programa es `src/servicio.py` y cada salida de `[salidas] en_contenedor` corre en su contenedor con
`src/servicio_salida.py`. Recibe un `NucleoRemoto` (`src/core/bus.py`), con la interfaz del apartado 3, alimentado por los
topics internos `bus/#` de Mosquitto. El contrato y el código de las salidas no cambian.

## 8. Entorno

- **Python:** el núcleo y la salida MQTT funcionan desde 3.7. En el PC del laboratorio se usa el Python 3.14 del
  usuario (el 3.7 del sistema no tiene `typing_extensions`). Una librería que exija Python moderno es aceptable.
- **Dependencias:** con versión fija en `requirements.txt`. El PC del laboratorio **no tiene internet para pip**:
  hay que llevar la librería y sus dependencias en una carpeta (`pip download` o `pip install --target libs`) y
  usarla con `PYTHONPATH`.
- **Pruebas:** en `tools/test_<nombre>.py`, con `unittest` de la biblioteca estándar. Desde `pasarela/tools`:
  `python -m unittest test_<nombre>`.

## 9. Cómo probar una salida nueva

- **Sin PLC (pruebas automáticas):** crear un `Nucleo` real, meterle señales con `ingest()` y comprobar lo que
  sale por el protocolo con un cliente de ese protocolo. Ejemplo de señal:
  ```python
  t = ahora_ms()
  nucleo.ingest(Signal("cplab/backcover/db8/dbb0", 21, t, t, "GOOD", "", 2))
  ```
  Casos que no deben faltar: estado inicial (señales que ya estaban antes de `start`), cambio de valor, paso a
  BAD (con `tiempo_max_ms` pequeño y `nucleo.revisar_caducadas()`), los tres tipos de valor, señal nueva
  después de arrancar, que el cliente **no** puede escribir, y que `stop()` deja el puerto libre.
- **A mano:** un cliente gráfico del protocolo (para OPC UA, UaExpert) contra la salida alimentada por un núcleo de prueba.
- **Con el PLC:** se añade a `src/main.py` y se arranca con `--salidas mqtt,<protocolo>`. Las dos reciben los mismos datos a la vez.

## 10. Lo que el contrato deja abierto (a decidir por quien haga cada salida, y anotarlo aquí)

- **OPC UA:** puerto (4840 por defecto), ruta del endpoint, URI del namespace y seguridad (sin seguridad para
  probar; `Basic256Sha256` con certificados si el enunciado lo pide). Los PC del laboratorio no dejan abrir el
  cortafuegos sin administrador: desde otro PC puede no llegar.
- **Modbus TCP:** la tabla fija `path` → dirección y cómo se indica la calidad.
- **Salud en Grafana:** el panel «Salidas: estado por protocolo» lee lo que se publica en
  `pasarela/salud/salida/<protocolo>`. Hoy solo lo publica la salida MQTT con sus propios contadores. Falta
  decidir si cada salida da sus contadores con un método `contadores()` y la salida MQTT los publica.
