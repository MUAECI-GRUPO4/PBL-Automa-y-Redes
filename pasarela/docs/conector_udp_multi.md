# Conector de varios PLC por un socket (2.3)

`src/acq/udp_multi.py` recibe la telemetría de **todos los PLC por un solo socket UDP** y entrega cada valor al núcleo como `Signal`. Sustituye a la entrada de un solo PLC (`puente_nucleo`, «1 PLC por instancia») sin cambiar nada en los PLC.

## Por qué un solo socket

- Todos los PLC envían a la misma IP y puerto de la pasarela: `Ip_pasarela` y `Puerto` de `FB_Telemetria` (por defecto `172.21.0.200:5000`).
- Solo un socket puede tener ese puerto. Una segunda instancia falla con `WinError 10048`.
- El datagrama `PD` no dice de qué PLC viene: `'PD' 1 0 secuencia marca n`. Lo único que distingue a los PLC es la **IP de origen**.

UDP no tiene conexiones: un socket en el 5000 recibe los datagramas de cualquier origen, cada uno entero y con su dirección. Si dos PLC envían a la vez, el switch y el sistema los ponen en cola y el programa los lee uno a uno; nunca se mezclan.

```
PLC out       ──PD──┐                                     ┌─► sesión out       ─┐
PLC backcover ──PD──┼─► socket UDP 5000 ── IP de origen ──┼─► sesión backcover ─┼─► nucleo.ingest(Signal)
PLC ...       ──PD──┘     ▲                               └─► IP desconocida: se descarta y se cuenta
                          └── cada 2 s, 'PS' a cada PLC con sus suscripciones
```

Varios procesos compartiendo el puerto (`SO_REUSEPORT`) no sirven: el sistema operativo decide qué proceso recibe cada datagrama y no sabe qué PLC es cuál. Con un socket, el reparto lo hace nuestro código con la IP de origen.

## Qué reutiliza y qué añade

| Pieza | De dónde |
|---|---|
| `PS` (`peticiones()`), `PD` (`leer_datos()`, `valor()`), direcciones (`leer_direccion()`) | `tools/telemetria/servidor.py` de DL, sin tocar |
| Suscripciones, ranuras, secuencia (pérdidas y duplicados) y catálogo por HTTPS de cada PLC | `Pasarela` de DL: cada `SesionPlc` es una `Pasarela` sin socket propio |
| Path de cada señal y formato de los ficheros de variables | la misma regla que `puente_nucleo` (hay una prueba que lo compara) |
| **Un socket para todos los PLC**, reparto por IP, renovación de `PS` por PLC, entrega al núcleo | nuevo |

Además, respecto a la entrada de un PLC:

- Los `PD` **duplicados o desordenados no se entregan** (contratos.md §3); se cuentan en `descartados`.
- El socket se abre en `start()`: si el puerto está ocupado, falla ahí con el error del sistema.
- Cola de recepción de 1 MB (`SO_RCVBUF`): cientos de `PD` aunque el bucle se retrase.
- En Windows se desactiva el error 10054 que provoca un `PS` a un PLC apagado, para que no afecte a los demás.
- Los valores de tipo `char` (texto) no caben en un `Signal`: se cuentan en `no_soportados`.

## Configuración

`config/plcs.csv`, una fila por PLC:

```
estacion,plc_id,ip,variables
out,4,172.21.10.1,variables/variables_out.txt
backcover,2,172.21.6.1,variables/variables_backcover_db8.txt
```

- `variables`: fichero con el formato de `config/variables/` (`Nombre`, `Nombre=periodo_ms` o `alias = Nombre = periodo_ms`), relativo al CSV.
- Las direcciones directas (`IB0`, `DB8.DBB0`) se piden al arrancar. Los nombres simbólicos (`DB_App_out.Etapa_app`) necesitan el catálogo del PLC por HTTPS, que se carga en segundo plano y se reintenta cada 30 s si el PLC no responde.
- Credenciales del servidor web de los PLC, solo en el entorno (nunca en el repositorio): `PLC_USUARIO` y `PLC_CLAVE` para todos, o `PLC_USUARIO_<ESTACION>` y `PLC_CLAVE_<ESTACION>` para uno.
- Las IP de camara y prensa están por confirmar; sus filas van comentadas.

## Uso

Desde el programa principal, cuando esté en `main` (pull request de la tarea 2.9):

```python
from acq.udp_multi import ConectorUdpMulti

conector = ConectorUdpMulti("config/plcs.csv")                    # puerto 5000 por defecto
nucleo = Nucleo(plcs={s.estacion: s.plc_id for s in conector.sesiones.values()},
                perdidos=conector.perdidos, tiempo_max_ms=1000)
for salida in salidas:
    salida.start(nucleo)
nucleo.start()
conector.start(nucleo.ingest)                                     # empiezan a llegar datos
...
conector.stop(); [s.stop() for s in salidas]; nucleo.stop()
```

`conector.contadores()` da, por PLC: paquetes, perdidos, duplicados, descartados, ranuras, variables a la espera del catálogo y la hora del último dato; y en general, los datagramas de IP desconocidas y los errores al entregar al núcleo.

Prueba a mano con los PLC y sin núcleo (imprime cada señal), desde `pasarela/`:

```sh
python src/acq/udp_multi.py --plcs config/plcs.csv
```

## Pruebas

Desde `pasarela/tools` (Python 3.7 o superior):

```sh
python -m unittest test_udp_multi
```

Cada PLC falso escucha en su propia IP de loopback (`127.0.0.2`, `127.0.0.3`) y en el **mismo puerto**, como en la planta, guarda los `PS` como `FB_Telemetria` y envía `PD` a la pasarela. 16 pruebas: cada PLC recibe sus suscripciones, datos de dos PLC por el mismo socket, ráfaga simultánea de 600 datagramas sin mezclar ni perder, IP desconocida, duplicado y hueco, error de lectura (último valor con BAD), renovación, un PLC apagado no afecta al otro, puerto ocupado, `stop()` libera el puerto, configuración y credenciales. Con el núcleo real se prueba además la entrega al núcleo; sin él, esa prueba se salta.

## Pendiente

1. Usarlo en `src/main.py` en lugar de `PuenteNucleo`, cuando el pull request de la 2.9 esté en `main`.
2. La web de DL para elegir variables es de un solo PLC; con varios, la configuración va en los ficheros de variables.
3. Probarlo con los PLC reales.
4. Seguridad: un PLC acepta `PS` de cualquier equipo con la IP de la pasarela, y `PEEK` puede leer cualquier dirección. No permite escribir, pero sí leer de más (confidencialidad).
