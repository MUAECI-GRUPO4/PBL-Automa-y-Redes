# Pasarela multiprotocolo (PBL 2, parte de Redes)

Puente entre los PLC de la maqueta (OT) y los sistemas superiores (IT): adquisición, núcleo de datos y salidas, con InfluxDB y Grafana como primer consumidor.

| Carpeta | Contenido |
|---|---|
| `docs/` | contratos de interfaz ([`contratos.md`](docs/contratos.md)) y de uso del núcleo para entradas y salidas ([`contrato_nucleo.md`](docs/contrato_nucleo.md)), diagramas e [`informe_telemetria_udp.pdf`](docs/informe_telemetria_udp.pdf) |
| `config/` | configuración de ejemplo (la real es `pasarela.ini` y no se versiona) y ficheros de variables de cada PLC en `config/variables/` |
| `src/main.py` | programa principal: núcleo + entrada `src/acq/puente_nucleo.py` + las salidas elegidas (`--salidas mqtt`) |
| `src/core`, `src/acq`, `src/outputs`, `src/feeder` | núcleo de datos, conectores de adquisición, de salida y alimentador de InfluxDB |
| `deploy/` | servicios en Docker del servidor central: InfluxDB y Grafana, broker MQTT (`deploy/mqtt/`) y servidor NTP de los PLC (`deploy/ntp/`, [`docs/servidor_ntp.md`](docs/servidor_ntp.md)) |
| `plc/` | programas de los PLC; telemetría dinámica `PEEK` + HTTPS en [`plc/telemetria/`](plc/telemetria/README.md) (desplegada en `PLC_Out`) |
| `tools/` | herramienta provisional de pruebas HTTPS+UDP ([`tools/README.md`](tools/README.md)) |
| `deploy/` | Docker Compose, InfluxDB y paneles de Grafana en JSON |
