-- Rol con el que se conecta la API: SIN superusuario ni BYPASSRLS (si no, Row-Level Security no aplica).
-- Las tablas las crea el dueño (migración); la migración 0001 otorga permisos a vrp_app.
CREATE ROLE vrp_app LOGIN PASSWORD :'clave_app' NOSUPERUSER NOBYPASSRLS;
