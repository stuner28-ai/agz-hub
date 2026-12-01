#!/usr/bin/env bash
# Descarga un extracto de OpenStreetMap y genera los grafos OSRM (MLD) para cada perfil.
# Uso: ./preparar.sh [URL_EXTRACTO]   (por defecto: Argentina, Geofabrik, ~400 MB; requiere ~8 GB de RAM)
set -euo pipefail
cd "$(dirname "$0")"
URL="${1:-https://download.geofabrik.de/south-america/argentina-latest.osm.pbf}"
IMG="ghcr.io/project-osrm/osrm-backend:v5.27.1"
mkdir -p datos/auto datos/camion
[ -f datos/region.osm.pbf ] || curl -L --fail -o datos/region.osm.pbf "$URL"

preparar () {  # $1 = carpeta, $2 = perfil lua dentro de la imagen (o /perfiles/... montado)
  cp datos/region.osm.pbf "datos/$1/region.osm.pbf"
  docker run --rm -v "$PWD/datos:/data" -v "$PWD/perfiles:/perfiles:ro" "$IMG" \
    osrm-extract -p "$2" "/data/$1/region.osm.pbf"
  docker run --rm -v "$PWD/datos:/data" "$IMG" osrm-partition "/data/$1/region.osrm"
  docker run --rm -v "$PWD/datos:/data" "$IMG" osrm-customize "/data/$1/region.osrm"
  rm "datos/$1/region.osm.pbf"
}

preparar auto /opt/car.lua
# Perfil de camión: OSRM no trae uno oficial. Por defecto se usa car.lua; para restricciones reales de
# camiones (maxweight, maxheight, hgv=no) colocar un perfil propio en perfiles/camion.lua.
if [ -f perfiles/camion.lua ]; then preparar camion /perfiles/camion.lua; else preparar camion /opt/car.lua; fi
echo "Listo. docker compose up -d"
