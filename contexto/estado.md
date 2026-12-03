# Estado (actualizar con cada PR)

Última revisión: 2026-12-03. Entrega: 21/12/2026.

## CPLabCore
- En el repo: v1.0.1 (compilada en TIA V20, 48 comprobaciones del simulador, **no probada en la maqueta real**). Puede haber versiones posteriores locales de un miembro: comprobar con quien la mantiene antes de asumir.

## Pasarela (PBL 2, Redes)
- Hecho: estructura (2.1), diagrama del datagrama UDP, lado PLC en los 4 PLC (2.4) con envío de extremo a extremo con PLC reales; `FB_Telemetria` probado en el PLC de Out.
- Pendiente: descargar a los 4 PLC, activar NTP, desplegar `FB_Telemetria` en los otros 3; actualizar `pasarela/docs/contratos.md` al datagrama v2 si aún no lo está; monitorización (2.10).

## HMI y recetas
- Paneles de Out y Cámara con el estilo común, **sin descargar ni probar en máquina**. Receta en Cámara: 10 recetas modificables con guardado retentivo.
