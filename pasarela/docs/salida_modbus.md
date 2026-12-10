# Salida Modbus TCP (2.7)

Servidor Modbus TCP de solo lectura. Cumple `OutputConnector` (`start(core)`, `stop()`, [contratos.md](contratos.md) §2) y las reglas de las salidas del contrato de uso del núcleo (`contrato_nucleo.md` §5, en el pull request de la tarea 2.9). Está hecho con el Modbus TCP programado a mano en la práctica 2 de Redes, sin librerías de protocolo y solo con la biblioteca estándar.

| Fichero | Qué es |
|---|---|
| `src/outputs/modbus_tcp.py` | Modbus TCP de la práctica 2: el cliente original y, en las mismas clases, el lado servidor |
| `src/outputs/modbus.py` | `SalidaModbus`: servidor, tabla `path` -> dirección y traducción de valores |
| `config/modbus_mapa.csv` | Tabla de la pasarela (33 señales de out y backcover) |
| `tools/modbus/diagrama_mapa.py` | Genera los diagramas de abajo a partir de la tabla |
| `tools/test_salida_modbus.py` | 17 pruebas con el cliente de la práctica como maestro |

## De la práctica a la pasarela

La práctica 2 era un **cliente** (maestro): cada clase de petición sabe empaquetar su petición (`pack_pdu`) y leer la respuesta (`parse_response`). La pasarela necesita un **servidor** (esclavo), así que las clases de lectura (`ReadCoils`, `ReadDiscreteInputs`, `ReadHoldingRegister`, `ReadInputRegisters`) saben además el camino inverso:

| Clase | Cliente (práctica) | Servidor (añadido) |
|---|---|---|
| `ReadHoldingRegister`, `ReadInputRegisters` | `pack_pdu()`, `parse_response()` | `parse_request()`, `pack_response(registros)` |
| `ReadCoils`, `ReadDiscreteInputs` | `pack_pdu()`, `parse_response()` | `parse_request()`, `pack_response(bits)` |
| Escrituras (`WriteCoil`, `WriteRegistry`...) | `pack_pdu()`, `parse_response()` | se responden con la excepción 01 |

También se comparten la cabecera MBAP, la lectura exacta de bytes (`recv_exact`), el empaquetado de bits y los códigos de excepción. El cliente de la práctica sigue igual (`modbus_cli.py` de la práctica funciona contra la pasarela) y es el maestro de las pruebas.

## Mapa de registros

![Mapa de registros Modbus](diagramas/mapa_modbus.svg)

El diagrama sale de `config/modbus_mapa.csv`; al cambiar la tabla se regenera con `python tools/modbus/diagrama_mapa.py`. La tabla tiene una fila por señal:

```
path,tipo,direccion,estado,bit
cplab/out/ib0,int16,4000,4900,0
cplab/out/est_db_gestor/estado_estacion/modo_auto,bool,4000,4900,10
cplab/out/db_app_out/out_hora_fin,int32,4011,4901,10
```

| Tipo | Dónde | Se lee con |
|---|---|---|
| `bool` | bit `direccion` | FC01 (coils) y FC02 (discrete inputs): el mismo dato |
| `int16` | registro `direccion`, con signo (complemento a 2) | FC03 (holding) y FC04 (input registers): el mismo dato |
| `int32` | registros `direccion` y `direccion+1` | FC03 y FC04 |
| `float32` (real) | registros `direccion` y `direccion+1`, IEEE 754 | FC03 y FC04 |

- **Reparto por estación:** valores desde `1000 × plc_id` (backcover 2000, out 4000) y registros de estado desde `1000 × plc_id + 900`. Bits y registros son espacios distintos: el bit 4000 y el registro 4000 no chocan.
- **Direcciones** tal como viajan en la trama, desde 0. Algunos maestros las numeran desde 1 (el registro 4000 sería su 4001, o 34001 en la notación de input registers).
- **Tipos por confirmar** con el PLC: los bytes de E/S (`ib0`, `qb0`...) y las etapas van como `int16`; `out_hora_fin` como `int32`.
- Al arrancar se comprueba la tabla (tipos, rangos, `path` repetidos, solapes, registros de estado que pisen valores). Si algo falla, no arranca y dice qué filas lo provocan.
- Las señales del núcleo que no están en la tabla no se ven por Modbus; se cuentan en `sin_direccion`.

## Reales en dos registros: orden de palabras

![Orden de palabras de un real](diagramas/orden_palabras_modbus.svg)

Un `float32` (o un `int32`) ocupa dos registros. Dentro de cada registro los bytes van siempre en big-endian, como manda Modbus; el orden de los **dos registros** se elige con `orden_palabras`:

| `orden_palabras` | Registro `n` | Registro `n+1` | Ejemplo: 12.5 = `0x41480000` |
|---|---|---|---|
| `alta_primero` (por defecto, ABCD) | palabra alta | palabra baja | `0x4148`, `0x0000` |
| `baja_primero` (CDAB) | palabra baja | palabra alta | `0x0000`, `0x4148` |

El maestro tiene que estar configurado con el mismo orden. Se elige con el parámetro `orden_palabras` de `SalidaModbus`.

## Calidad

Modbus no tiene campo de calidad. Como dice contratos.md §4, hay **un registro de estado por estación con un bit por señal** (columnas `estado` y `bit`; 16 señales por registro, así que out usa 4900 y 4901).

- Bit a 1: la señal es GOOD.
- Bit a 0: es BAD, aún no ha llegado ningún dato, o su valor no cabe en el tipo de la tabla (por ejemplo 40000 en un `int16`).

Con BAD el registro conserva el último valor que dio el núcleo; lo que dice si se puede usar es el bit. Así un BAD nunca se presenta como un valor bueno (contrato_nucleo.md §5.5). Cada petición lee cada señal del núcleo una sola vez, así que el valor y su bit salen siempre de la misma lectura.

## Códigos de excepción

| Código | Nombre | Cuándo |
|---|---|---|
| 01 | ILLEGAL FUNCTION | Cualquier escritura (FC05, 06, 0F, 10, 16, 17): las salidas son de solo lectura (O1). También una función no soportada |
| 02 | ILLEGAL DATA ADDRESS | Alguna dirección de la petición no está en la tabla (ni es un registro de estado), o la lectura pasa de 65535 |
| 03 | ILLEGAL DATA VALUE | Cantidad fuera de 1..2000 bits o 1..125 registros, o PDU con longitud incorrecta |
| 04 | SERVER DEVICE FAILURE | Fallo interno al leer del núcleo |

Tras una excepción la conexión sigue abierta. Una trama que no es Modbus TCP (protocol id distinto de 0 o longitud imposible) cierra la conexión. Se acepta cualquier unit id y como mucho `max_clientes` conexiones a la vez (8 por defecto). `contadores()` da peticiones, excepciones por código, escrituras rechazadas, clientes y señales sin dirección.

## Cómo lee del núcleo

Modbus pregunta y el servidor responde. Cada petición se contesta con `core.get(path)` en ese momento, que es el modelo de lectura que el contrato da a Modbus: no hay buzón, ni copia de los datos, ni hilo que la mantenga. Cada conexión de cliente tiene su hilo; ninguna frena a la entrada ni a las demás salidas.

## Usar la salida

```python
from outputs.modbus import SalidaModbus

salida = SalidaModbus("config/modbus_mapa.csv", host="0.0.0.0", puerto=502, orden_palabras="alta_primero")
salida.start(nucleo)     # cualquier núcleo con get() y snapshot()
...
salida.stop()            # cierra las conexiones abiertas y libera el puerto
salida.contadores()      # peticiones, excepciones por código, escrituras rechazadas, clientes...
```

Registrarla en `src/main.py` y ejecutar la pasarela en un contenedor va en un pull request aparte, porque `main.py` y el núcleo llegan con el pull request de la tarea 2.9.

Para probar a mano, el cliente de la práctica: `python modbus_cli.py --puerto 502 leer-input 4900 2`.

## Probar

Desde `pasarela/tools` (Python 3.7 o superior):

```sh
python -m unittest test_salida_modbus
```

17 pruebas. Con el núcleo real (`src/core/nucleo.py`) se ejecutan todas; sin él, con un núcleo mínimo, 16 (la de caducidad necesita el real). Cubren el estado inicial, cambio de valor, señal nueva tras arrancar, paso a BAD y caducidad, los cuatro tipos, los dos órdenes de palabras, las excepciones 01 a 04, que la conexión sigue tras una excepción, que el cliente no puede escribir, la tabla de la pasarela y que `stop()` libera el puerto.

## Limitaciones y pendiente

1. **Tipos de la tabla por confirmar** con el PLC (sobre todo `out_hora_fin`). No hay ningún real en las variables actuales; el formato está probado con señales de prueba.
2. **Registro en `src/main.py` y contenedor:** pull request aparte, después del de la tarea 2.9.
3. **Sin probar con el PLC.** Probado con el núcleo real de la tarea 2.9 y con el cliente de la práctica.
4. **Un PLC por instancia** hasta la tarea 2.3; con varios PLC, la misma tabla ya reserva un bloque por estación.
