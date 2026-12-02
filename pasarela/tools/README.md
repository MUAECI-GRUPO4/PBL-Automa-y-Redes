# Herramienta de prueba de telemetría (HTTPS + UDP)

Cliente provisional en [`telemetria/servidor.py`](telemetria/servidor.py) para probar la suscripción dinámica contra `FB_Telemetria.scl` (actualmente desplegado en `PLC_Out`). **No es el conector definitivo de la pasarela** (ese irá en `src/acq`, tarea 2.3).

```bash
python3 tools/telemetria/servidor.py [ip_plc=172.21.10.1]
python3 tools/telemetria/test_servidor.py
```

- Interfaz web local opcional en `http://127.0.0.1:8080` para cargar el catálogo HTTPS una sola vez, filtrar señales, activar suscripciones (`PS`) y ver valores en vivo (`PD`).
- Solo usa la biblioteca estándar de Python 3 (Linux y Windows).
- Si no llegan datagramas UDP, revisar el cortafuegos del PC: `sudo ufw allow in on <interfaz> proto udp from 172.21.0.0/16 to any port 5000`.
