-- M6: fix 0006. Grant the right to SET ROLE vrag_reader, not just membership (docs/adr/0014).
--
-- On Postgres 16+, the user that creates a role is already a member of it (ADMIN option), but
-- with SET and INHERIT off. 0006 checked 'MEMBER', saw true, and skipped the grant, so on Neon
-- `SET LOCAL ROLE vrag_reader` (store/db.py) still failed. Check the 'SET' privilege instead.
-- A superuser (local Docker, CI) already has it, so this does nothing there. Idempotent.
DO $$
BEGIN
    IF NOT pg_has_role(current_user, 'vrag_reader', 'SET') THEN
        EXECUTE format('GRANT vrag_reader TO %I WITH SET TRUE', current_user);
    END IF;
END
$$;
