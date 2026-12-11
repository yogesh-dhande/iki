\set ON_ERROR_STOP on
\getenv owner_password OWNER_PASSWORD
\getenv app_password APP_PASSWORD
SELECT format('CREATE ROLE iki LOGIN PASSWORD %L', :'owner_password')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'iki') \gexec
SELECT format('CREATE ROLE iki_app LOGIN PASSWORD %L', :'app_password')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'iki_app') \gexec
GRANT iki TO CURRENT_USER;
ALTER DATABASE iki OWNER TO iki;
REVOKE iki FROM CURRENT_USER;
CREATE EXTENSION IF NOT EXISTS pgaudit;
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname IN ('iki', 'iki_app');
