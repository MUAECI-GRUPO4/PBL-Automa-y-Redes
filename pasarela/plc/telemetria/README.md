# Telemetría dinámica HTTPS + UDP (`PLC_Out`)

Modelo de suscripción bajo demanda implementado y probado **por ahora únicamente en `PLC_Out`** (DB `900`, OB `123`). Sustituye el envío fijo anterior basado en `Serialize` para evitar recompilar el PLC cuando cambian las señales o sus periodos. Documentación completa en [`docs/informe_telemetria_udp.pdf`](../../docs/informe_telemetria_udp.pdf).

## Por qué se cambió de `Serialize` a `PEEK` + DBs no optimizados
En la primera versión se probó serializar todos los miembros con `Serialize` en bloques generados (~1000 líneas SCL por PLC y tablas estáticas `senales_<PLC>.json`), porque mantenía los DBs optimizados. Finalmente se descartó por acoplar el código SCL al árbol de variables, enviar siempre ~2,1 kB cada 100 ms y depender de una disposición binaria no documentada.

El modelo actual adopta lectura directa por dirección (`PEEK` / `PEEK_BOOL`) con **DBs sin acceso optimizado** y resolución simbólica previa por HTTPS:

| Aspecto | Enfoque anterior (`Serialize`) | Enfoque actual (`PEEK` + HTTPS) |
|---|---|---|
| Bloques en PLC | 1 FB + 1 FC generados por estación | Único [`FB_Telemetria.scl`](FB_Telemetria.scl) (~290 líneas), igual para todos |
| Acceso de DB | Optimizado | **No optimizado** (pierde retentividad al descargar) |
| Señales y periodo | Todas fijas a 100 ms | Selección dinámica (hasta 256 ranuras, `0..65535` ms) |
| Descubrimiento | Tablas estáticas `senales_<PLC>.json` | Catálogo en vivo por HTTPS (`PlcProgram.Browse`) |

## Flujo híbrido
1. **Catálogo inicial por HTTPS (JSON-RPC 2.0):** el cliente se autentica con `Api.Login`, consulta `PlcProgram.Browse` en lotes y cierra con `Api.Logout`. Requiere DBs sin acceso optimizado y usuario web de solo lectura (`read_value`).
   - En firmware V2.9 (`1512SP F-1 PN`), `PlcProgram.Browse` devuelve todos los `Bool` con bit `.0` manteniendo byte y orden de declaración; el cliente reconstruye los bits `0..7` secuencialmente por `(área, db, byte)` antes de ordenar.
2. **Suscripción y datos por UDP (`5000`):** el cliente envía datagramas `PS` (hasta 140 entradas/datagrama, 256 ranuras `0..255`, periodo `0..65535` ms) renovados cada 2 s (caducan a los 6 s). `FB_Telemetria.scl` lee con `PEEK`/`PEEK_BOOL` protegidos por `GET_ERR_ID` y responde con datagramas `PD` (cabecera 18 B + muestras, máx. 1440 B).

## Estado de despliegue
- **Implementado y probado:** `PLC_Out` (`172.21.10.1`).
- **Pendiente:** replicar en Cámara (`172.21.1.1`), BackCover y Prensa:
  1. Desmarcar *Optimized block access* y activar *Accessible via Web server* en los DBs a monitorizar.
  2. Activar Web Server solo HTTPS en la CPU y crear el usuario `read_value`.
  3. Importar [`FB_Telemetria.scl`](FB_Telemetria.scl) (`DB_Telemetria` = 900, `OB_Telemetria` = 123).

## Herramienta de prueba
- [`../../tools/telemetria/servidor.py`](../../tools/telemetria/servidor.py): pasarela de prueba con interfaz web local opcional en `http://127.0.0.1:8080` y pruebas unitarias en [`test_servidor.py`](../../tools/telemetria/test_servidor.py).
- [`variables_out.md`](variables_out.md): señales recomendadas de `PLC_Out`.
