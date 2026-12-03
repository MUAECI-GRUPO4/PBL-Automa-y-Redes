# Arquitectura (PBL 2)

## Estación CP Lab y CPLabCore
Cuatro estaciones con PLC propio: **Cámara (1), BackCover (2), Prensa (3) y Out (4)**. `CPLabCore/` es una librería global de TIA Portal V20 con lo común (modos, emergencia, cinta, stopper, lector RFID y secuencia del palet) para que cada estación programe solo su aplicación (`Est_FB_Estacion` y bloques `Est_FB_*`). El mapa de 28 bytes del tag RFID lo acordó el grupo (`CPLabCore/doc/datos/Mapa_RFID_CPLab.xlsx`).

## Pasarela de Redes (`pasarela/`)
```
PLC (Cámara, BackCover, Prensa, Out) ─UDP, cada 100 ms─► adquisición ─► núcleo de datos ─► salidas (InfluxDB, Grafana…)
```
- Cada PLC envía **todas** sus variables en un datagrama v2: cabecera de 18 bytes + bloques `id|len|datos` generados con `Serialize`. Los PLC solo alcanzan la subred de la maqueta.
- El código del lado PLC (FB y FC) se **genera** a partir del XML exportado por Openness (exportar → generar → aplicar); si cambia un PLC hay que repetir ese ciclo.
- Vía alternativa por suscripción: `FB_Telemetria` (nombre de variable → dirección por `PlcProgram.Browse`), probada en el PLC de Out.
- Trazabilidad: `DB_Trazabilidad` y `FB_Trazabilidad` en los 4 PLC (necesita NTP).
- Contrato: `pasarela/docs/contratos.md`. Programas de los PLC en `pasarela/plc/` (exportación de TIA Portal).

## HMI
Paneles TP700 por estación con el mismo estilo (cabecera, navegación, 800x480). Generados por script; el estilo común está en `contexto/comun/estilo.md`.
