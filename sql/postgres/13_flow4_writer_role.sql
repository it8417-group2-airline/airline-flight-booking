-- =====================================================================
-- File   : sql/postgres/13_flow4_writer_role.sql   (Abrar - Member 1)
-- Purpose: A separate database login for Member 3's Flow 4 sync-back
--          (MongoDB aggregates -> mainline_carrier.flight), with the
--          least privilege it needs:
--            * READ  mainline_carrier tables (Flow 2 import of IDs, lookups)
--            * WRITE only flight.review_count, avg_rating, photo_like_total
--          It cannot insert or delete rows, and cannot change any other
--          column (fares, times, statuses ...). The updated_at trigger still
--          fires on every sync, so the change is visible to the warehouse.
--
-- How to use
--   1. Replace <choose-a-strong-password> below (the script refuses to run
--      with the placeholder), then run the whole file in the Supabase SQL Editor.
--   2. Connection string for Member 3 (session pooler, port 5432):
--      postgresql://flow4_writer.<project-ref>:<password>@aws-1-<region>.pooler.supabase.com:5432/postgres
--      (the user name is the role name + "." + the project ref)
--   3. Send the password to Member 3 PRIVATELY (never in GitHub or a group chat).
-- Safe to re-run: it creates the role, grants and policies only if missing
-- (re-running with a new password changes the password).
-- =====================================================================

DO $$
DECLARE
  v_password TEXT := '<choose-a-strong-password>';
BEGIN
  IF v_password LIKE '<%' THEN
    RAISE EXCEPTION 'Edit the password in 13_flow4_writer_role.sql before running it.';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flow4_writer') THEN
    EXECUTE format('CREATE ROLE flow4_writer LOGIN PASSWORD %L', v_password);
  ELSE
    EXECUTE format('ALTER ROLE flow4_writer LOGIN PASSWORD %L', v_password);
  END IF;
END $$;

-- Read access to mainline_carrier (Flow 2 needs passenger, booking, ticket, flight IDs)
GRANT USAGE  ON SCHEMA mainline_carrier TO flow4_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA mainline_carrier TO flow4_writer;

-- Write access to exactly the three Flow 4 target columns (column-level privilege)
GRANT UPDATE (review_count, avg_rating, photo_like_total) ON mainline_carrier.flight TO flow4_writer;

-- RLS is enabled on every table (01), so the role also needs policies:
-- SELECT on every mainline table, UPDATE on flight (the column GRANT above limits WHAT it can change).
DO $$
DECLARE t RECORD;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'mainline_carrier' LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'mainline_carrier'
                   AND tablename = t.tablename AND policyname = 'flow4_select') THEN
      EXECUTE format('CREATE POLICY flow4_select ON mainline_carrier.%I FOR SELECT TO flow4_writer USING (true)',
                     t.tablename);
    END IF;
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'mainline_carrier'
                 AND tablename = 'flight' AND policyname = 'flow4_update') THEN
    CREATE POLICY flow4_update ON mainline_carrier.flight FOR UPDATE TO flow4_writer
      USING (true) WITH CHECK (true);
  END IF;
END $$;

-- Check: 6 SELECT policies + 1 UPDATE policy, and the 3 writable columns
SELECT 'policies' AS item, count(*)::text AS value
FROM pg_policies WHERE policyname IN ('flow4_select', 'flow4_update')
UNION ALL
SELECT 'writable columns', string_agg(column_name, ', ' ORDER BY column_name)
FROM information_schema.column_privileges
WHERE grantee = 'flow4_writer' AND privilege_type = 'UPDATE';
