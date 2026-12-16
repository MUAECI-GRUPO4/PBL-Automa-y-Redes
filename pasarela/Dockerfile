# Imagen única de los programas Python del PBL 2: pasarela, alimentador y simulador de PLC.
# El papel lo elige la orden de cada servicio en despliegue/compose.yml. Solo el código: la configuración
# se monta desde fuera y las claves llegan por variables de entorno (nada de eso entra en la imagen).
FROM python:3.14.4-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY tools/telemetria/servidor.py tools/telemetria/
COPY tools/simulador_plc.py tools/
COPY tools/opcua/cliente_opcua.py tools/opcua/
COPY tools/tcp/cliente.py tools/tcp/

# Sin root dentro del contenedor. Docker permite abrir 502 sin root (ip_unprivileged_port_start=0).
# /pki: claves que crea la pasarela; es un volumen, y hereda de aquí el dueño y los permisos.
RUN useradd --system --no-create-home pasarela && install -d -o pasarela -m 700 /pki
USER pasarela

CMD ["python", "src/servicio.py", "--config", "/config/pasarela.ini"]
