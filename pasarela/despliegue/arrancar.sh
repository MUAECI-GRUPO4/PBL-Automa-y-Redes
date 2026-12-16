#!/usr/bin/env bash
# Pone en marcha todo el sistema con una sola orden:
#   bash arrancar.sh maqueta       con los 4 PLC reales
#   bash arrancar.sh simulacion    con 4 PLC simulados
#   bash arrancar.sh               con los últimos elegidos (la primera vez, los simulados)
# Comprueba Docker, crea las claves (.env) si es la primera vez, construye y levanta los servicios, espera a que
# estén listos y dice dónde está cada cosa. Se puede repetir: no toca las claves ni los datos que ya existan.
set -euo pipefail
cd "$(dirname "$0")"

fallo() { echo "ERROR: $*" >&2; exit 1; }

modo="${1:-}"
case "$modo" in ""|maqueta|simulacion) ;; *) fallo "uso: bash arrancar.sh [maqueta|simulacion]" ;; esac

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

valor() { sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r'; }
poner() {   # poner CLAVE valor: la cambia en .env o la añade si no está
  if grep -q "^$1=" .env; then sed "s|^$1=.*|$1=$2|" .env > .env.tmp && cat .env.tmp > .env && rm .env.tmp
  else printf '%s=%s\n' "$1" "$2" >> .env; fi
}
# .env de una versión anterior: se añaden las claves nuevas, sin tocar las que ya hay
for clave in $(sed -n 's/^\([A-Z_]*\)=CAMBIAR\r*$/\1/p' .env.example); do
  if ! grep -q "^$clave=" .env; then
    case "$clave" in MQTT_*) poner "$clave" "$(openssl rand -hex 24)"; echo "Añadida a .env: $clave" ;; esac
  fi
done
anterior="$(valor COMPOSE_PROFILES)"; anterior="${anterior:-maqueta}"
modo="${modo:-$anterior}"
# Primero se comprueba: si falta algo, lo que estuviera en marcha sigue
if [ "$modo" = maqueta ]; then
  ip_planta="$(valor IP_PLANTA)"
  case "$ip_planta" in ""|127.0.0.1) ip_planta=172.21.0.200 ;; esac
  if command -v ip >/dev/null && [ "$ip_planta" != 0.0.0.0 ] && ! ip -4 -o addr show | grep -qF " $ip_planta/"; then
    fallo "este equipo no tiene la IP $ip_planta, a la que envían los PLC. Con el cable de la red de los PLC:
  sudo ip addr add $ip_planta/16 dev <tarjeta>       (tarjetas: ip -br link; para dejarla fija, ver README.md)"
  fi
  if [ -z "$(valor PLC_USUARIO)" ] || [ -z "$(valor PLC_CLAVE)" ]; then
    echo "AVISO: faltan PLC_USUARIO y PLC_CLAVE en .env (servidor web de los PLC). Casi todas las variables se piden
       por nombre y no llegarán: solo las de dirección directa (IB0, QB0...)." >&2
  fi
fi

if [ "$modo" != "$anterior" ]; then
  echo "Cambio de $anterior a $modo: se paran los servicios (los datos se conservan)."
  docker compose --profile simulacion down
fi
poner COMPOSE_PROFILES "$modo"
[ "$modo" != maqueta ] || poner IP_PLANTA "$ip_planta"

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

ip=$(valor IP_PUBLICADA); ip=${ip:-127.0.0.1}
cat <<FIN

Todo en marcha ($modo):
  Grafana     http://$ip:3000   usuario: $(valor GRAFANA_USUARIO)   clave: $(valor GRAFANA_CLAVE)
  Salud       http://$ip:8000/salud
  OPC UA      opc.tcp://$ip:4840/pasarela/
  Modbus TCP  $ip:502
  TCP propio  $ip:5050   (cuando tcp esté en [salidas] activas)
  MQTT        $ip:1883

  Estado: docker compose ps      Registro: docker compose logs -f pasarela      Parar: docker compose down
FIN

echo
bash estado.sh || true
