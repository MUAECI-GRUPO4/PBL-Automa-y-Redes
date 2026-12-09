# Salida OPC UA como servicio aislado, alimentada desde el broker MQTT.
# Construir desde la carpeta pasarela/:
#   docker build -f deploy/salida-opcua/Dockerfile -t pbl2/salida-opcua .
#   docker run --rm -p 4840:4840 -v ./config/pasarela.ini:/app/config/pasarela.ini:ro pbl2/salida-opcua
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/outputs/opcua.py src/outputs/nucleo_mqtt.py src/outputs/
RUN useradd --system --uid 10001 pasarela
USER pasarela

EXPOSE 4840
CMD ["python", "src/outputs/opcua.py", "--config", "config/pasarela.ini"]
