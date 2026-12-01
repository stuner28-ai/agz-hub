#!/bin/sh
# Ejecutado por la imagen oficial de postgres en el primer arranque.
set -eu
psql -v ON_ERROR_STOP=1 -v clave_app="${VRP_DB_CLAVE_APP}" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -f /srv/init.sql.plantilla
