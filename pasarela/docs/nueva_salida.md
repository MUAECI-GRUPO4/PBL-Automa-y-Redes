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
4. **Darle su contenedor**, en `despliegue/`. `tools/test_despliegue.py` comprueba que no falte nada:
   - `config/pasarela.ini`: su nombre también en `en_contenedor`.
   - `compose.yml`: copiar el bloque `salida-modbus` como `salida-<nombre>`, con su puerto y `MQTT_CLAVE_<NOMBRE>`. En
     `mosquitto`, esa variable y una línea `mosquitto_passwd` más.
   - `mosquitto/acl`: copiar el bloque `user modbus` con su nombre.
   - `.env.example`: `MQTT_CLAVE_<NOMBRE>=CAMBIAR` (`arrancar.sh` crea la clave).

   Sin `en_contenedor` corre dentro de la pasarela: basta con publicar allí su puerto.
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

Cada salida corre en su contenedor (`src/servicio_salida.py`): **un error suyo no afecta a la pasarela ni a las demás**,
tampoco si termina el proceso o se queda en un bucle.

| Error en la salida | Qué pasa |
|---|---|
| No se puede cargar, falla al arrancar o no termina de arrancar | el proceso acaba y Docker lo reintenta, con esperas crecientes |
| Configuración nueva no válida, en directo | igual: se recupera sola al corregirla |
| Al tratar los datos | se registra, se cuenta en `errores` y sigue |
| Termina el proceso | Docker la vuelve a arrancar |

El motivo está en `errores_salida` de `/salud` de la pasarela, en `bash estado.sh` y en
`docker compose logs salida-<nombre>`.

Las salidas que corren dentro de la pasarela (la de MQTT, o cualquiera sin `en_contenedor`) comparten su proceso: un
error al cargarla, al arrancar o al tratar datos la deja fuera y las demás siguen (`tools/test_servicio.py`), pero si
termina el proceso caen todas.

## Probarla con datos

Con el sistema levantado (`despliegue/README.md`) hay 4 PLC simulados con 20 señales, por ejemplo
`cplab/prensa/fuerza` (real que cambia cada 50 ms) o `cplab/out/modo_auto` (bool). Para provocar calidad mala:
`docker compose kill -s SIGUSR1 plc-sim-out` (pausa el PLC simulado; la misma orden lo reanuda).

## De dónde salen los datos en su contenedor

`start(core)` recibe un `NucleoRemoto` (`src/core/bus.py`), con la misma interfaz que el núcleo: el código de la salida es
el mismo en los dos casos. Los datos llegan por el broker (`bus/#`). Diferencias que conviene saber:

- Si se pierde la pasarela o el broker, en unos 3 s todas las señales pasan a BAD; al volver se recuperan solas.
- Mientras el broker está caído no se guardan los cambios intermedios: al volver llega el último valor de cada señal.
- `health()` trae el estado de los PLC y las alarmas, pero no los tiempos de recepción de cada señal.
