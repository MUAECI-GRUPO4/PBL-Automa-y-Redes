# Servidor NTP de la planta (2.4)

Los 4 PLC (Cámara, BackCover, Prensa y Out) piden la hora a este servidor por NTP. Así sus relojes coinciden entre sí y con el de la pasarela, que es lo que necesitan las marcas de tiempo de origen del datagrama y la trazabilidad (`FB_Trazabilidad`).

| Fichero | Qué es |
|---|---|
| `deploy/ntp/servidor_ntp.py` | El servidor: unas 20 líneas, solo con la biblioteca estándar de Python |
| `deploy/ntp/docker-compose.yml` | Lo arranca como servicio en el servidor central, con rearranque automático |

## Por qué así

- **En el servidor central**, no en un portátil: tiene que estar encendido siempre que lo estén los PLC. Hasta el 11/12 hacía de servidor el portátil de godzilin, con chrony.
- **Un servidor propio y mínimo**, en lugar de chrony o ntpd: se lee entero en un minuto y se puede explicar línea a línea. No corrige ningún reloj: solo contesta con la hora que ya tiene el servidor central.
- **Fuera del núcleo de datos**: es otro servicio, como el broker MQTT. Si el núcleo se cae, los PLC siguen teniendo hora.

## Cómo funciona

NTP va por UDP, en el puerto 123. El PLC envía una petición de 48 bytes y el servidor contesta con otros 48 que llevan su hora. El programa repite siempre lo mismo:

1. Espera una petición en el puerto 123.
2. Si no viene de la red de la planta (`172.21.x.x`) o mide menos de 48 bytes, la ignora.
3. Apunta la hora de llegada, monta la respuesta y la envía al PLC.

NTP cuenta los segundos desde el 1/1/1900 y Python (`time.time()`), desde el 1/1/1970. Por eso a cada hora se le suman 2 208 988 800 s. Cada marca de tiempo ocupa 8 bytes: 4 para los segundos enteros y 4 para la fracción, en unidades de 1/2³² s (`hora_ntp`).

Respuesta (big-endian):

| Bytes | Campo | Valor que se envía |
|---|---|---|
| 0 | Salto (2 bits), versión (3 bits) y modo (3 bits) | Salto 0 (sin aviso), la misma versión que la petición y modo 4 (servidor) |
| 1 | Estrato | 2: a un paso de un reloj de referencia, a través del reloj del servidor central |
| 2 | Intervalo de consulta | 6 (2⁶ = 64 s) |
| 3 | Precisión | `0xEC` = −20 (2⁻²⁰ s ≈ 1 µs) |
| 4–11 | Retardo y dispersión hasta la referencia | 0 |
| 12–15 | Identificador de la referencia | `LOCL` (reloj local) |
| 16–23 | Última vez que se puso en hora | La hora de llegada |
| 24–31 | Origen | Los bytes 40–47 de la petición (la hora de envío del PLC, devuelta sin tocar) |
| 32–39 | Llegada | La hora a la que llegó la petición |
| 40–47 | Salida | La hora justo antes de enviar la respuesta |

Con sus horas de envío y recepción y las de llegada y salida del servidor, el PLC calcula el retardo de la red y su desfase, y corrige su reloj. Si el campo de origen no coincide con lo que envió, descarta la respuesta. Por eso se devuelve tal cual.

## De dónde sale la hora

Del reloj del sistema del servidor central. El servidor tiene que tenerlo en hora por su lado, por ejemplo con `systemd-timesyncd` (viene activo en Ubuntu) contra internet por la red IT. Se comprueba con `timedatectl`, que debe decir `System clock synchronized: yes`. Si el servidor no llega a internet, los PLC y la pasarela siguen coincidiendo entre sí, pero no con la hora real.

## Puesta en marcha

En el servidor central:

```bash
cd pasarela/deploy/ntp
docker compose up -d
```

La primera vez descarga la imagen `python:3.12.16-alpine3.25` (versión fija, como el resto de servicios). El contenedor usa la red del propio equipo (`network_mode: host`). Así ve la IP real de cada PLC y escucha en el puerto 123 de todas sus interfaces. Sin Docker basta con `sudo python3 servidor_ntp.py`: hace falta `sudo` porque el puerto 123 es privilegiado.

El puerto 123 tiene que estar libre. Si el servidor ya tiene chrony o ntpd sirviendo la hora a otros equipos, hay que pararlo. `systemd-timesyncd` no molesta, porque solo pide la hora y no escucha en ese puerto.

## En los PLC

Los 4 PLC piden la hora a `172.21.0.200`, la IP que tenía el portátil. Si el servidor central lleva esa IP en su interfaz de la red de planta, no hay que tocar TIA. Si lleva otra, hay que cambiarla en los 4 PLC: en `PLC_Camara` (FW V2.9) está en *Time of day* de la CPU; en los otros tres (V2.8), en *PROFINET interface > Time-of-day synchronization*.

## Comprobarlo

Desde un equipo de la red de planta (172.21.x.x) que tenga chrony:

```bash
chronyd -Q -f /dev/null 'server 172.21.0.200 iburst'
```

Debe imprimir `System clock wrong by <desfase> seconds (ignored)`. Solo consulta: no cambia el reloj del equipo.

## Límites

- Contesta peticiones de una en una. Sobra para 4 PLC que preguntan cada pocos segundos o minutos.
- Sin autenticación: cualquiera en la red de planta puede pedir la hora, y solo puede hacer eso. Desde fuera de `172.21.x.x` no contesta.
- No avisa si el reloj del servidor central se desincroniza: siempre envía salto 0 y estrato 2.

## Probado

- 13/12/2026, en un portátil: el servidor, con otro puerto y otra red permitida, contesta a `chronyd -Q`, que acepta la respuesta (desfase de 27 µs en Python local y de 61 µs dentro de la imagen `python:3.12.16-alpine3.25`). `docker compose config` valida el fichero de Compose.
- **Sin probar** en el servidor central ni con los PLC reales.
