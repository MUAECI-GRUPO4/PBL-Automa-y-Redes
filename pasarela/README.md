# Pasarela multiprotocolo (PBL 2, parte de Redes)

Puente entre los PLC de la maqueta (OT) y los sistemas superiores (IT): adquisición, núcleo de datos y salidas, con InfluxDB y Grafana como primer consumidor.

| Carpeta | Contenido |
|---|---|
| `docs/` | contratos de interfaz ([`contratos.md`](docs/contratos.md)), diagramas e [`informe_telemetria_udp.pdf`](docs/informe_telemetria_udp.pdf) |
| `config/` | configuración de ejemplo; la real es `pasarela.ini` y no se versiona |
| `src/core`, `src/acq`, `src/outputs`, `src/feeder` | núcleo de datos, conectores de adquisición, de salida y alimentador de InfluxDB |
| `plc/` | programas de los PLC; telemetría dinámica `PEEK` + HTTPS en [`plc/telemetria/`](plc/telemetria/README.md) (desplegada en `PLC_Out`) |
| `tools/` | herramienta provisional de pruebas HTTPS+UDP ([`tools/README.md`](tools/README.md)) |
| `deploy/` | Docker Compose, InfluxDB y paneles de Grafana en JSON |
