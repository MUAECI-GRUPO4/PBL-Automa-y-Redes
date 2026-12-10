# Salida OPC UA (2.5)

Publica cada `Signal` del núcleo como una variable OPC UA de solo lectura. Implementa `OutputConnector` ([contratos.md §2](contratos.md)): solo usa `subscribe()` y `snapshot()` del núcleo, así que no depende de cómo llegan los datos al núcleo.

| Fichero | Qué es |
|---|---|
| `src/outputs/opcua.py` | `SalidaOpcua`, el conector |
| `tools/opcua/test_salida_opcua.py` | Pruebas con un núcleo falso, un servidor y un cliente OPC UA reales |

## Uso

```python
from outputs.opcua import SalidaOpcua

salida = SalidaOpcua({"endpoint": "opc.tcp://0.0.0.0:4840/pasarela/"})
salida.start(core)   # cualquier objeto que cumpla Core (subscribe, snapshot)
...
salida.stop()
```

`start()` arranca el servidor asyncua en un hilo propio con su bucle y vuelve cuando ya acepta clientes. `subscribe()` puede llamar al callback desde cualquier hilo: los valores se encolan y, si llegan varios seguidos de la misma señal, solo se escribe el último. `health()` devuelve los contadores de la salida.

## Espacio de direcciones

Espacio de nombres `urn:muaeci-grupo4:pasarela` (su índice lo da el servidor; los clientes lo buscan por URI).

```
Objects/Pasarela/
  planta/estacion_a/nivel        NodeId ns=<i>;s=planta/estacion_a/nivel
    Unidad  (String)             del campo unit
    PlcId   (Int32)              del campo plc_id
  _estado/
    Nodos, Actualizaciones, Descartadas
```

- Las carpetas salen de los segmentos del `path`. Los nodos se crean con el primer valor que llega (el snapshot al arrancar trae todos los que ya existen).
- Tipo de la variable, fijado con el primer valor: `bool` a Boolean, `int` a Int32 (Int64 si no cabe), `float` a Double. Si después llega un valor que no encaja (por ejemplo un `float` en un Boolean), se descarta y se cuenta en `Descartadas`.
- `quality` GOOD a StatusCode `Good`; BAD a `Bad` (§4). Con `Bad` el cliente recibe el valor vacío (Null), porque un dato malo no es fiable; el tipo del nodo no cambia. `ts_origin` va en SourceTimestamp y la hora de escritura en ServerTimestamp.
- Solo lectura (O1): las variables no son escribibles y no hay métodos. Una escritura desde un cliente devuelve `BadUserAccessDenied`.
- Seguridad: sin cifrado y con acceso anónimo, pensado para la red aislada de la demo.

## Configuración

Sección `[outputs.opcua]` de `config/pasarela.ini`, que se pasa como diccionario al constructor. Todas las opciones tienen valor por defecto. Cuando se acuerde, se añade a `config/ejemplo.ini`.

```ini
[outputs.opcua]
endpoint = opc.tcp://0.0.0.0:4840/pasarela/
nombre = Pasarela PBL2 Grupo 4
uri_espacio = urn:muaeci-grupo4:pasarela
# cada cuánto se refresca Objects/Pasarela/_estado
periodo_estado_s = 1
```

## Probar

Requiere Python 3.11 o superior (objetivo 3.14) y `requirements.txt`. Desde la carpeta `pasarela/`:

```sh
pip install -r requirements.txt
python tools/opcua/test_salida_opcua.py
```

Para ver los nodos, conectar un cliente OPC UA (UaExpert, o `uals`/`uaread` de asyncua) al endpoint configurado.

## Pendiente

1. Usar el `Signal` y el `Core` reales cuando exista el núcleo (`src/core/`).
2. Arrancarla desde el programa principal de la pasarela, que carga las salidas por nombre (`[outputs] enabled`).
