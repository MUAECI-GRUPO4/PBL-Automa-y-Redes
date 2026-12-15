#!/usr/bin/env bash
# Pone en marcha todo el sistema con una sola orden:  bash arrancar.sh
# Comprueba Docker, crea las claves (.env) si es la primera vez, construye y levanta los servicios, espera a que
# estén listos y dice dónde está cada cosa. Se puede repetir: no toca las claves ni los datos que ya existan.
set -euo pipefail
cd "$(dirname "$0")"

fallo() { echo "ERROR: $*" >&2; exit 1; }

command -v docker >/dev/null || fallo "falta Docker. Instalación: README.md, apartado Requisitos."
docker compose version >/dev/null 2>&1 || fallo "falta el plugin Compose de Docker (docker compose version)."
docker info >/dev/null 2>&1 || fallo "Docker no responde: o no está en marcha, o tu usuario no tiene permiso.
En Linux: sudo usermod -aG docker \$USER, cerrar la sesión y volver a entrar."

if [ ! -e .env ]; then
  # InfluxDB guarda las claves en el primer arranque: unas claves nuevas no abrirían unos datos viejos
  volumen="${COMPOSE_PROJECT_NAME:-pbl2}_influxdb-datos"
  if docker volume inspect "$volumen" >/dev/null 2>&1; then
    fallo "hay datos de una instalación anterior ($volumen) pero no su .env.
Recupera ese .env o, para empezar de cero BORRANDO los datos:
  docker volume rm \$(docker volume ls -q --filter label=com.docker.compose.project=${COMPOSE_PROJECT_NAME:-pbl2})"
  fi
  command -v openssl >/dev/null || fallo "falta openssl, que se usa para crear las claves."
  bash preparar.sh
fi

# Instalaciones anteriores: si la red "it" existe con otro rango, Compose la cambia, pero deja los contenedores sin su
# nombre en ella y no se encuentran entre sí. Se paran antes (los datos no se pierden) y se crean de nuevo.
red="$(docker compose config --format json | sed -n 's/^ *"name": "\(.*_it\)",*$/\1/p' | head -1)"
if [ -n "$red" ] && rango=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$red" 2>/dev/null) \
   && [ "$rango" != "10.250.1.0/24" ]; then
  echo "La red $red es de una versión anterior: se vuelve a crear."
  docker compose --profile simulacion down
fi

echo "Levantando los servicios (la primera vez tarda unos minutos: descarga las imágenes)..."
if ! docker compose up -d --build --wait --wait-timeout 300; then
  docker compose ps -a
  fallo "algún servicio no ha arrancado. Si dice 'port is already allocated' o 'address already in use', otro programa
usa ese puerto. Si dice 'cannot assign requested address', este equipo no tiene la IP de IP_PLANTA o IP_PUBLICADA (.env).
Para ver el motivo: docker compose logs <servicio>"
fi

valor() { sed -n "s/^$1=//p" .env | tr -d '\r'; }
ip=$(valor IP_PUBLICADA); ip=${ip:-127.0.0.1}
cat <<FIN

Todo en marcha:
  Grafana     http://$ip:3000   usuario: $(valor GRAFANA_USUARIO)   clave: $(valor GRAFANA_CLAVE)
  Salud       http://$ip:8000/salud
  OPC UA      opc.tcp://$ip:4840/pasarela/
  Modbus TCP  $ip:502
  MQTT        $ip:1883

  Estado: docker compose ps      Registro: docker compose logs -f pasarela      Parar: docker compose down
FIN
