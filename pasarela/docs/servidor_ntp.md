# Servidor NTP de la planta (2.4)

Servicio de hora para la red de planta: los cuatro PLC (Cámara, BackCover, Prensa y Out) sincronizan su reloj con el servidor central mediante NTP. Se despliega en el servidor central junto al resto de servicios de la pasarela.

| Fichero | Contenido |
|---|---|
| `deploy/ntp/servidor_ntp.py` | Servidor SNTP, 21 líneas con la biblioteca estándar de Python |
| `deploy/ntp/docker-compose.yml` | Servicio `pbl2-ntp` del servidor central |

## 1. Motivación

La pasarela trabaja con dos marcas de tiempo por señal (`contratos.md`, apartado 1, D1):

- `ts_origin`: instante en que el PLC toma el valor, con el reloj del PLC.
- `ts_rx`: instante en que el valor llega a la pasarela, con el reloj del servidor central.

Estas dos marcas solo son comparables si ambos relojes tienen la misma base de tiempo. Hace falta para:

- **La latencia** de cada señal, `ts_rx − ts_origin`, que es una de las medidas de la 2.12.
- **El orden de los datos** de los cuatro PLC en InfluxDB, que se guardan con `ts_origin`, y las marcas de `FB_Trazabilidad`.

El reloj de un S7-1500 sin sincronizar deriva: el 11/12/2026 el PLC de BackCover iba 16 s atrasado respecto a los demás, un error varios órdenes de magnitud mayor que la resolución de las marcas (1 ms).

Se elige NTP [1] porque:

- **Los S7-1500 lo traen de serie:** la CPU lleva un cliente NTP que se activa en la configuración de hardware, sin programa en el PLC.
- **No necesita otra red:** va sobre UDP por la red Ethernet que ya une los PLC con el servidor central.
- **La precisión basta:** en una red local es del orden de 1 ms, igual que la resolución de `ts_origin` y `ts_rx`. PTP (IEEE 1588 [3]) llega a microsegundos, pero exige soporte en el hardware de red y no aporta nada a este uso.

## 2. Diseño

```
servidores NTP públicos ──(red IT)──► servidor central ──(red OT, UDP 123)──► 4 PLC
                                       reloj del sistema    servidor_ntp.py
```

- **Fuente de hora:** el reloj del sistema del servidor central, que el sistema operativo mantiene sincronizado con servidores públicos por la red IT (por ejemplo, `systemd-timesyncd`). El servicio no corrige ningún reloj; solo publica el del servidor en la red de planta.
- **Servidor SNTP mínimo [2]** en lugar de un servidor completo (chrony, ntpd): la función que se necesita es solo responder a peticiones, el código se puede revisar entero y no añade dependencias (`contexto/comun/estilo.md`: biblioteca estándar).
- **Servicio independiente:** está fuera del núcleo de datos y de las salidas. Un fallo de la pasarela no deja a los PLC sin hora, ni al revés.
- **Solo lectura:** el servicio no accede a los PLC (O1); son ellos quienes le piden la hora.

## 3. Funcionamiento

NTP usa UDP en el puerto 123. Cada petición y cada respuesta es un paquete de 48 bytes [1, sec. 7.3]. El servidor:

1. Espera una petición en el puerto 123.
2. Descarta las que no vienen de la red de planta (`172.21.0.0/16`) o tienen menos de 48 bytes.
3. Registra la hora de llegada, construye la respuesta y la envía al origen.

Las marcas de tiempo NTP cuentan desde el 1/1/1900 y las de Python (`time.time()`), desde el 1/1/1970: la diferencia es de 2 208 988 800 s. Cada marca ocupa 8 bytes, 4 de segundos y 4 de fracción en unidades de 2⁻³² s (función `hora_ntp`).

Campos de la respuesta (big-endian):

| Bytes | Campo | Valor |
|---|---|---|
| 0 | LI, VN y modo | LI = 0 (sin aviso de segundo intercalar), VN copiado de la petición, modo 4 (servidor) |
| 1 | Estrato | 2 |
| 2 | Intervalo de sondeo | 6 (2⁶ s = 64 s) |
| 3 | Precisión | −20 (2⁻²⁰ s ≈ 1 µs) |
| 4–7 | Retardo raíz | 0 |
| 8–11 | Dispersión raíz | 0 |
| 12–15 | Identificador de referencia | `LOCL` |
| 16–23 | Marca de referencia | hora de llegada |
| 24–31 | Marca de origen | bytes 40–47 de la petición (hora de envío del cliente) |
| 32–39 | Marca de recepción | hora de llegada |
| 40–47 | Marca de transmisión | hora de envío de la respuesta |

Con las cuatro marcas (envío y recepción en el cliente, llegada y salida en el servidor), el cliente calcula el retardo de ida y vuelta y su desfase [1, sec. 8]. El cliente descarta la respuesta si la marca de origen no coincide con la que envió, por eso se devuelve sin modificar.

## 4. Despliegue

En el servidor central, desde `pasarela/deploy/ntp`:

```bash
docker compose up -d
```

- **Imagen:** `python:3.12.16-alpine3.25`, con versión fija como el resto de servicios.
- **Red:** el contenedor usa la red del equipo (`network_mode: host`). Así recibe la IP real de cada PLC, necesaria para el filtro por red, y no crea otra red de Docker.
- **Sin Docker:** `sudo python3 servidor_ntp.py`. El puerto 123 es privilegiado.

Requisitos del servidor central:

- **Reloj sincronizado:** `timedatectl` debe indicar `System clock synchronized: yes`.
- **Puerto UDP 123 libre:** no puede haber otro servidor NTP (chrony o ntpd en modo servidor). `systemd-timesyncd` es solo cliente y no lo ocupa.
- **IP fija** en la interfaz de la red de planta.

## 5. Configuración de los PLC

Los cuatro PLC del proyecto tienen como servidor NTP `172.21.0.200`. Si el servidor central usa esa dirección en la red de planta, no hay que cambiar nada en TIA Portal. Si usa otra, hay que cambiarla en los cuatro PLC y descargar la configuración de hardware:

- **`PLC_Camara` (firmware V2.9):** en *Time of day* de la CPU.
- **Los otros tres (V2.8):** en *PROFINET interface > Time-of-day synchronization*.

## 6. Verificación

Desde un equipo de la red de planta con chrony:

```bash
chronyd -Q -f /dev/null 'server 172.21.0.200 iburst'
```

La salida `System clock wrong by <desfase> seconds (ignored)` confirma que el servidor responde y que la respuesta es válida. La orden solo consulta: no modifica el reloj del equipo.

En los PLC, el estado de la sincronización aparece en el diagnóstico online de la CPU (*Online & diagnostics > Time of day*).

## 7. Limitaciones

- **Una petición cada vez:** atiende las peticiones de forma secuencial, suficiente para cuatro clientes con intervalos de segundos o más.
- **Sin autenticación:** cualquier equipo de la red de planta puede consultar la hora, y solo eso. Fuera de `172.21.0.0/16` no responde.
- **Estado fijo:** anuncia siempre LI = 0 y estrato 2. Si el servidor central pierde la sincronización, los PLC no lo detectan; hay que vigilarlo con `timedatectl`.

## 8. Pruebas

| Fecha | Prueba | Resultado |
|---|---|---|
| 13/12/2026 | `chronyd -Q` contra el servidor en un equipo de desarrollo, en otro puerto y con el filtro abierto a la red local | Respuesta aceptada; desfase de 27 µs (Python local) y 61 µs (imagen `python:3.12.16-alpine3.25`) |
| 13/12/2026 | `docker compose config` | Fichero válido |
| Pendiente | Servidor central y sincronización de los cuatro PLC | Sin probar |

## Referencias

[1] D. Mills, J. Martin, J. Burbank y W. Kasch, "Network Time Protocol Version 4: Protocol and Algorithms Specification," IETF, RFC 5905, jun. 2010.

[2] D. Mills, "Simple Network Time Protocol (SNTP) Version 4 for IPv4, IPv6 and OSI," IETF, RFC 4330, ene. 2006.

[3] *IEEE Standard for a Precision Clock Synchronization Protocol for Networked Measurement and Control Systems*, IEEE Std 1588-2019, 2020.
