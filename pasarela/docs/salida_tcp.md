# Salida TCP con protocolo propio (2.8)

Un cliente de la red IT pide una señal **por su nombre** (`path`) y la pasarela le responde con el último valor,
su calidad y sus marcas de tiempo. Es de **solo lectura**: no hay forma de escribir hacia los PLC (O1).

- Código: `src/outputs/tcp.py` (solo biblioteca estándar).
- Pruebas: `tools/test_salida_tcp.py` (desde `pasarela/tools`: `python -m unittest test_salida_tcp`).
- Cliente para probar a mano y para Wireshark: `tools/tcp/cliente.py`.
- Configuración: sección `[outputs.tcp]` de `config/ejemplo.ini`; en `src/main.py`, `--salidas tcp --puerto-tcp 5050`.

## 1. Transporte y delimitación

TCP, puerto **5050** por defecto. TCP entrega un flujo de bytes, no mensajes: un `recv` puede traer media
petición o dos juntas. Por eso cada mensaje lleva delante su longitud, igual que en el PBL 1:

```
+---------------------+----------------------------------+
| longitud: u32 (BE)  | payload: JSON en UTF-8           |
+---------------------+----------------------------------+
     4 bytes                 "longitud" bytes
```

- El receptor lee primero 4 bytes, luego exactamente `longitud` bytes, y repite.
- Longitud máxima: 64 KiB. Si llega una mayor, el cliente no habla este protocolo y se cierra **su** conexión
  (no se puede saber dónde empieza la siguiente trama).
- Una conexión admite muchas peticiones seguidas. Cada petición tiene exactamente una respuesta, en orden.

## 2. Peticiones

| `op` | Campos | Respuesta correcta |
|---|---|---|
| `get` | `path` (obligatorio) | la señal (apartado 3) |
| `list` | `prefix` (opcional, `""` = todas) | `{"id":…, "ok":true, "paths":[…]}` ordenados |
| `ping` | — | `{"id":…, "ok":true}` |

`id` es opcional y lo elige el cliente; la respuesta lo devuelve tal cual para emparejarlas.

## 3. Respuesta de `get`

```json
{"id":7,"ok":true,"path":"cplab/out/db8/dbb0","v":21,"t":"i","unit":"","ts":1796816316123,"ts_rx":1796816316131,"quality":"good"}
```

| Campo | `Signal` | Notas |
|---|---|---|
| `v` | `value` | número o booleano JSON |
| `t` | tipo de `value` | `b`, `i`, `f`, como en MQTT |
| `unit` | `unit` | |
| `ts` | `ts_origin` | ms UTC, marca del PLC |
| `ts_rx` | `ts_rx` | ms UTC, llegada a la pasarela |
| `quality` | `quality` | `good` o `bad`. Una señal caducada (D3) sale `bad` con su último valor: nunca se presenta como buena |

## 4. Errores

`{"id":7,"ok":false,"error":"NOT_FOUND","msg":"…"}`. Salvo `BUSY` y la trama demasiado larga, **un error no
cierra la conexión**: el cliente puede seguir preguntando.

| `error` | Cuándo |
|---|---|
| `BAD_REQUEST` | JSON no válido, no es un objeto, o falta `path` |
| `NOT_FOUND` | no hay ninguna señal con ese `path` |
| `UNKNOWN_OP` | `op` desconocida |
| `READ_ONLY` | `set`, `write` o `put`: la pasarela no escribe (O1) |
| `BUSY` | ya hay `max_clients` conectados; se envía y se cierra |

## 5. Funcionamiento interno

- **Modelo de lectura:** pregunta al núcleo con `get()` / `snapshot()` en el momento de la petición, como Modbus
  (`docs/contrato_nucleo.md` §5.2). No usa buzón: el buzón solo recibe los cambios de valor, y una copia propia
  tendría `ts` y `ts_rx` atrasados para una señal que llega siempre igual.
- **Hilos:** uno acepta conexiones y otro por cliente. Un cliente lento o colgado no afecta a los demás, ni a la
  entrada ni al resto de salidas.
- **Parada:** `accept()` y `recv()` tienen un timeout corto (0,5 s) para ver si hay que parar; `stop()` termina en
  menos de un segundo aunque haya clientes conectados sin hablar. En Windows, cerrar un socket desde otro hilo no
  despierta a un `recv()` bloqueado: por eso no se hace así.
- **Clientes inactivos:** se cierran tras `idle_timeout_s` sin peticiones (60 s por defecto).
- **Fallos:** ninguna excepción sale de un hilo. Se registra, se cuenta en `health()["errores"]` y se cierra solo
  esa conexión.

## 6. Seguridad (pendiente de 2.11)

El protocolo va **en claro y sin autenticación**. La protección es de red: escuchar solo en la interfaz IT
(`bind`), nunca en la de campo, y filtrar el puerto 5050 a los equipos que lo necesitan. Al ser de solo lectura,
lo peor que puede hacer un cliente no autorizado es leer valores u ocupar los `max_clients` huecos.
