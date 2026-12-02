# Telemetría dinámica HTTPS + UDP (`PLC_Out`)

Modelo de suscripción bajo demanda desplegado en `PLC_Out` (DB `900`, OB `123`). Sustituye el envío fijo de todas las variables por una suscripción selectiva sin recompilar el PLC cuando cambian las señales o sus periodos. Documentación completa en [`docs/informe_telemetria_udp.pdf`](../../docs/informe_telemetria_udp.pdf).

## Flujo híbrido
1. **Catálogo inicial por HTTPS (JSON-RPC 2.0):** el cliente se autentica con `Api.Login`, consulta `PlcProgram.Browse` en lotes y cierra con `Api.Logout`. Requiere DBs sin acceso optimizado y usuario web de solo lectura (`read_value`).
   - En firmware V2.9 (`1512SP F-1 PN`), `PlcProgram.Browse` devuelve todos los `Bool` con bit `.0` manteniendo byte y orden de declaración; el cliente reconstruye los bits `0..7` secuencialmente por `(área, db, byte)` antes de ordenar.
2. **Suscripción y datos por UDP (`5000`):** el cliente envía datagramas `PS` (hasta 140 entradas/datagrama, 256 ranuras `0..255`, periodo `0..65535` ms) renovados cada 2 s (caducan a los 6 s). `FB_Telemetria.scl` lee con `PEEK`/`PEEK_BOOL` protegidos por `GET_ERR_ID` y responde con datagramas `PD` (cabecera 18 B + muestras, máx. 1440 B).

## Herramienta de prueba
- [`../../tools/telemetria/servidor.py`](../../tools/telemetria/servidor.py): pasarela de prueba con interfaz web local opcional en `http://127.0.0.1:8080` y pruebas unitarias en [`test_servidor.py`](../../tools/telemetria/test_servidor.py).
- [`variables_out.md`](variables_out.md): señales recomendadas de `PLC_Out`.
