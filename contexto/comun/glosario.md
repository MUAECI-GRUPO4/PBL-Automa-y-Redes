# Glosario (común a los dos repos)

| Término | Qué es |
|---|---|
| **KRC4** | Controlador del robot KUKA (robot real: KR 6/2). |
| **KVP / KukaVarProxy** | Servidor del KRC4 (puerto 7000) para leer y escribir variables del sistema (`$AXIS_ACT`, `ESTADO_G4`…). Solo variables: no se usan las funciones de control de programas. |
| **VCP/1** | Protocolo del proyecto de Visión: HALCON ↔ puente, una línea JSON por mensaje, TCP 5600. Ver `vision/docs/PROTOCOLO_VCP.md`. |
| **Puente** | `vision/puente/puente_kvp.py`: traduce VCP/1 a variables del KRC4 y sirve la web de solo lectura (puerto 8081). |
| **ESTADO_G4** | Variable del KRC4 (`$CONFIG.DAT`) que coordina robot y cámara: 0 libre, 1 pieza presentada, 2 girar un paso, 3 pieza buena, 4 pieza mala. La cámara solo escribe 2, 3 y 4 y solo mientras vale 1; el robot solo escribe 0 y 1. |
| **HALCON / HDevelop** | Software de visión (MVTec) y su entorno; el programa está en `vision/hdevelop/`. |
| **Pasarela-V / pasarela-R** | Clientes TLS de las dos zonas: visión y robot. El servidor intermedio escucha. |
| **PIECE_RESULT, ORDER…** | Tipos de mensaje del protocolo de aplicación del PBL 1 (`docs/contratos.md`). |
| **TIA Portal V20** | Entorno de los PLC Siemens (S7-1500 / 1512SP) y los paneles HMI (TP700). |
| **CPLabCore** | Librería global de TIA Portal de la estación CP Lab (`CPLabCore/` en el repo Automa). |
| **CP Lab** | Célula de laboratorio con 4 estaciones: Cámara, BackCover, Prensa y Out. |
| **Openness** | API de TIA Portal para automatizar importaciones y exportaciones por scripts. |
| **Datagrama v2** | Formato UDP de telemetría de los PLC a la pasarela: cabecera de 18 bytes y bloques `id|len|datos`. |
| **INALI** | Marca de la célula del laboratorio; la caja blanca del antebrazo del robot lleva su rótulo. |
| **E6POS / E6AXIS** | Posición cartesiana o de ejes en KRL (`X Y Z A B C S T`; `A1..A6`). |
