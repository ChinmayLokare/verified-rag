-- M6: let the migrating user switch to the reader role on hosted Postgres (docs/adr/0014).
--
-- store/db.py runs every agent read as `SET LOCAL ROLE vrag_reader`. Locally the user is a
-- superuser, so that always works. On Neon the owner is not a superuser, and since Postgres 16
-- creating a role grants ADMIN on it but not the right to SET ROLE to it. Grant membership to
-- whoever runs the migrations (the same user the API connects as). Idempotent.
DO $$
BEGIN
    IF NOT pg_has_role(current_user, 'vrag_reader', 'MEMBER') THEN
        EXECUTE format('GRANT vrag_reader TO %I', current_user);
    END IF;
END
$$;
