#!/usr/bin/env bash
# Mantiene contexto/comun/ idéntico en los dos repos del grupo.
# Uso:  tools/sync-contexto.sh <ruta-del-otro-clon>           copia contexto/comun de ESTE repo al otro
#       tools/sync-contexto.sh --check <ruta-del-otro-clon>   solo compara (sale 1 si difieren)
# La copia canónica es la de PBL-Vision-Robotica-y-Redes: se edita allí y se sincroniza al otro repo.
set -euo pipefail
modo=copiar
if [ "${1:-}" = "--check" ]; then modo=comprobar; shift; fi
otro="${1:?uso: $0 [--check] <ruta-del-otro-clon>}"
aqui="$(cd "$(dirname "$0")/.." && pwd)"
[ -d "$otro/.git" ] || { echo "no es un clon de git: $otro" >&2; exit 2; }
if [ "$modo" = comprobar ]; then
  diff -r "$aqui/contexto/comun" "$otro/contexto/comun" && echo "contexto/comun idéntico"
else
  mkdir -p "$otro/contexto/comun"
  rm -f "$otro"/contexto/comun/*.md
  cp "$aqui"/contexto/comun/*.md "$otro/contexto/comun/"
  echo "copiado a $otro/contexto/comun (revisa y haz commit allí)"
fi
