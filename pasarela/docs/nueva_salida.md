# Cómo añadir una salida nueva

Una salida nueva es **un fichero** en `src/outputs/` y **una palabra** en la configuración. No se toca la
adquisición, ni el núcleo, ni las demás salidas, ni el programa de la pasarela (`src/servicio.py`): la pasarela
encuentra la salida por su nombre (A3). Las reglas que debe cumplir están en
[contrato_nucleo.md §5](contrato_nucleo.md); la base común ya cumple las que no dependen del protocolo.

```
  núcleo ──buzón──► SalidaBase (src/outputs/base.py)              la base: hilo, buzón, servidor TCP,
                     │  start/stop, bucle de cambios,               contadores, errores, solo lectura
                     │  servidor_tcp(), contadores()
                     ▼
                    TuSalida (src/outputs/<nombre>.py)            tú: solo el protocolo
                       al_arrancar(estado)  al_cambiar(lote)
                       atender(sock, dir)   contadores_propios()
```

## Pasos

1. **Copiar la plantilla:** `cp src/outputs/plantilla.py src/outputs/<nombre>.py` (por ejemplo `tcp.py`).
   El nombre del fichero es el nombre de la salida. La plantilla funciona tal cual: conviene activarla una vez
   antes de cambiar nada, para ver el mecanismo.
2. **Cambiar lo marcado con ►:** `nombre`, las opciones que lee, `atender()` con el protocolo y
   `contadores_propios()`. Al final del fichero, `crear(opciones, base)` devuelve la salida.
3. **Activarla** en `despliegue/config/pasarela.ini`:
   ```ini
   [salidas]
   activas = mqtt, opcua, modbus, <nombre>

   [salida.<nombre>]
   puerto = 5020
   ```
   Con la pasarela en marcha, el cambio se aplica en 2 s (en el log: `salida <nombre> activa`).
4. **Publicar su puerto** en `despliegue/compose.yml`, en el servicio `pasarela`:
   `- "${IP_PUBLICADA:-127.0.0.1}:5020:5020"`.
5. **Pruebas:** un `tools/test_salida_<nombre>.py` como `tools/test_salida_base.py` (núcleo real, señales con
   `ingest()`, un cliente del protocolo). Casos mínimos en [contrato_nucleo.md §9](contrato_nucleo.md).

Cambiar el **código** de una salida necesita reconstruir la imagen:
`docker compose up -d --build` (desde `despliegue/`). Cambiar la **configuración** no: se aplica en directo.

## Qué da la base (`src/outputs/base.py`)

| Para | Usar | Qué hace |
|---|---|---|
| Estado inicial | `al_arrancar(estado)` | `estado` = `{path: Signal}` de lo que ya había. La base abre el buzón **antes** (regla 3) |
| Cambios | `al_cambiar(lote)` | lista de `Signal` que han cambiado, en el hilo de la salida. Una excepción se registra, se cuenta en `errores` y el bucle sigue (regla 7) |
| Solo preguntas | `escuchar_cambios = False` | sin buzón ni hilo de cambios; se responde con `self.leer(path)` cuando un cliente pregunta (como Modbus) |
| Todos los cambios | `modo_buzon = "cola"` | en lugar de solo el último de cada señal (eventos, alarmas) |
| Una señal | `self.leer(path)` | `Signal` o `None`. Ya llega en BAD si ha caducado (D3) |
| Todas | `self.todas(prefijo="")` | `{path: Signal}` |
| Servidor TCP | `self.servidor_tcp(atender, puerto, host, max_clientes)` | un hilo por cliente, límite de clientes, cierre limpio en `stop()` que deja el puerto libre |
| Leer N bytes de TCP | `recibir_exacto(sock, n)` | junta los trozos de `recv()`; `None` si el cliente cierra |
| Escrituras (O1) | `self.escritura_rechazada(detalle)` | cuenta y registra; la respuesta de error la da el protocolo |
| Contadores (O3) | `self.contar("peticiones")` | `clientes`, `peticiones`, `escrituras_rechazadas`, `errores`, `cambios` y los de `contadores_propios()` salen en `/salud` |
| Registro | `self.log.info(...)` | logger `pasarela.salida.<nombre>`, con hora, nivel y origen |

`Signal` tiene `path`, `value` (bool, int o float), `ts_origin` (ms, marca del PLC), `ts_rx` (ms, llegada a la
pasarela), `quality` (`"GOOD"` o `"BAD"`), `unit` y `plc_id`. La calidad tiene que verse en el protocolo: un
BAD nunca se presenta como un valor bueno (regla 5).

## Si la salida falla

Todas las salidas comparten el proceso de la pasarela. Qué pasa con las demás si una tiene un error:

| Error en la salida | Al activarla en directo | Ya activa al arrancar la pasarela |
|---|---|---|
| De sintaxis, o falta una librería | cambio rechazado: sigue la configuración anterior | esa salida fuera, las demás arrancan |
| Al arrancar, o no termina de arrancar | esa salida fuera, las demás siguen | igual |
| Al tratar los datos, o se queda colgada | las demás siguen | igual |
| Bucle sin fin | las demás siguen, más lentas. Para quitarla del todo hay que reiniciar | igual |
| Termina el proceso (`os._exit`, fallo de una librería en C, memoria agotada) | **caen todas**; Docker reinicia la pasarela | igual, y se repite hasta quitarla de `activas` |

El motivo está en `errores_salida` (o `error_config`) de `/salud` y en el registro. Lo comprueba
`tools/test_servicio.py`. Una salida que quedó fuera se vuelve a intentar con el siguiente cambio de configuración.

## Probarla con datos

Con el sistema levantado (`despliegue/README.md`) hay 4 PLC simulados con 20 señales, por ejemplo
`cplab/prensa/fuerza` (real que cambia cada 50 ms) o `cplab/out/modo_auto` (bool). Para provocar calidad mala:
`docker compose kill -s SIGUSR1 plc-sim-out` (pausa el PLC simulado; la misma orden lo reanuda).

## En el diseño por servicios

En el diseño con un contenedor por salida (perfil `servicios`, pendiente), cada salida se ejecutará en su propio
contenedor con un núcleo alimentado desde el broker y con la misma interfaz. Una salida hecha con esta base
funcionará allí sin cambiar nada.
