# Pasarela multiprotocolo (PBL 2, parte de Redes)

Puente entre los PLC de la maqueta (OT) y los sistemas superiores (IT): adquisición, núcleo de datos y salidas, con InfluxDB y Grafana como primer consumidor.

| Carpeta | Contenido |
|---|---|
| `docs/` | contratos de interfaz ([`contratos.md`](docs/contratos.md)), diagramas e [`informe_telemetria_udp.pdf`](docs/informe_telemetria_udp.pdf) |
| `config/` | configuración de ejemplo; la real es `pasarela.ini` y no se versiona |
| `src/core`, `src/acq`, `src/outputs`, `src/feeder` | núcleo de datos, conectores de adquisición, de salida y alimentador de InfluxDB |
| `plc/` | programas de los PLC: envío completo en [`plc/udp/`](plc/udp/README.md) y telemetría por suscripción en [`plc/telemetria/`](plc/telemetria/README.md) |
| `tools/` | receptores provisionales: v2 completo ([`tools/README.md`](tools/README.md)) y telemetría HTTPS+UDP ([`tools/telemetria/`](tools/telemetria/servidor.py)) |
| `deploy/` | Docker Compose, InfluxDB y paneles de Grafana en JSON |
