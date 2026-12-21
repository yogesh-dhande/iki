"""Keep UUIDv7 available to set-based writes on both supported PostgreSQL majors."""

from django.db import migrations

SQL = """
CREATE FUNCTION public.iki_uuidv7() RETURNS uuid
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog AS $$
DECLARE
    stamp numeric;
    millis bigint;
    fraction integer;
BEGIN
    IF current_setting('server_version_num')::integer >= 180000 THEN
        RETURN pg_catalog.uuidv7();
    END IF;

    stamp := extract(epoch FROM clock_timestamp()) * 1000;
    millis := floor(stamp)::bigint;
    -- UUIDv7 stores 48 timestamp bits, a version nibble, a 12-bit sub-ms
    -- fraction, then the variant and 62 random bits inherited from UUIDv4.
    fraction := floor((stamp - millis) * 4096)::integer;
    RETURN encode(
        substring(int8send(millis) FROM 3)
        || int2send(((7 << 12) | fraction)::smallint)
        || substring(uuid_send(gen_random_uuid()) FROM 9),
        'hex'
    )::uuid;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_plugins", "0007_preflight_baseline")]
    operations = [
        migrations.RunSQL(
            SQL, "DROP FUNCTION public.iki_uuidv7()", hints={"iki_migration_kind": "schema"}
        )
    ]
