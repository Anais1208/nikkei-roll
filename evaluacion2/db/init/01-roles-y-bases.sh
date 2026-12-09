#!/bin/bash
# Se ejecuta UNA vez, al crear el volumen de Postgres.
# Cada servicio tiene su propio rol y su propia base: ninguno puede leer la de otro.
set -e
for svc in auth clients inventory orders payments; do
  var="DB_PASS_$(echo "$svc" | tr '[:lower:]' '[:upper:]')"
  pw="${!var}"
  psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" <<SQL
CREATE ROLE ${svc}_svc LOGIN PASSWORD '${pw}';
CREATE DATABASE ${svc}_db OWNER ${svc}_svc;
REVOKE ALL ON DATABASE ${svc}_db FROM PUBLIC;
SQL
done
