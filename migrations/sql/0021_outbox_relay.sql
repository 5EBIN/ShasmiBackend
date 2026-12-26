-- 0021: the outbox relay (Sebin, Dec 26: "Go with both", on the coordinator's proposal). Additive.
-- Transactional outbox with a polling publisher (https://microservices.io/patterns/data/transactional-outbox,
-- https://microservices.io/patterns/data/polling-publisher.html): commands write events in their own
-- transaction (UnitOfWork.emit); `shasmi relay` reads them in order and hands each to its topic's handler.
--  1. shasmi_relay: NOLOGIN, no BYPASSRLS, member of shasmi_app. It owns one SECURITY DEFINER function and
--     is nobody's login, so the only way to act as it is to call that function.
--  2. outbox policies: as before for everyone else (org binding plus membership). shasmi_relay alone gets
--     past the org binding: it reads rows (UPDATE ... RETURNING needs the new row visible) and may update
--     only unpublished rows, only to mark them published.
--     org_isolation (FOR ALL) splits per command so each command keeps one permissive policy (DB gate G05).
--  3. shasmi_priv.outbox_take(topics, limit, at): marks the oldest unpublished events of the given topics
--     published (SKIP LOCKED) in the caller's transaction and returns them. The relay commits only after
--     the handler ran, so a failure rolls the mark back and the event is sent again (at least once).
--     EXECUTE only for shasmi_worker. Topics without a handler are never taken, so they stay queued.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_relay') THEN CREATE ROLE shasmi_relay NOLOGIN NOBYPASSRLS; END IF;
END $$;
GRANT shasmi_app TO shasmi_relay;

SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

DROP POLICY org_isolation ON outbox;
CREATE POLICY org_isolation ON outbox AS PERMISSIVE FOR SELECT TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id()) OR current_user = 'shasmi_relay');
CREATE POLICY org_isolation_insert ON outbox AS PERMISSIVE FOR INSERT TO shasmi_app
  WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY org_isolation_update ON outbox AS PERMISSIVE FOR UPDATE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id()) OR (current_user = 'shasmi_relay' AND published_at IS NULL))
  WITH CHECK (org_id = (SELECT shasmi.current_org_id()) OR (current_user = 'shasmi_relay' AND published_at IS NOT NULL));
CREATE POLICY org_isolation_delete ON outbox AS PERMISSIVE FOR DELETE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id()));

DROP POLICY member_only ON outbox;
CREATE POLICY member_only ON outbox AS RESTRICTIVE FOR ALL TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()) OR current_user = 'shasmi_relay')
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()) OR current_user = 'shasmi_relay');

CREATE INDEX outbox_pending_topic ON outbox (topic, created_at, id) WHERE published_at IS NULL AND deleted_at IS NULL;
RESET ROLE;

-- shasmi_priv is owned by shasmi_provisioner: let shasmi_relay create its one function there, then take it back.
SET LOCAL ROLE shasmi_provisioner;
GRANT CREATE ON SCHEMA shasmi_priv TO shasmi_relay;
RESET ROLE;

SET LOCAL ROLE shasmi_relay;
CREATE FUNCTION shasmi_priv.outbox_take(p_topics text[], p_limit int, p_at timestamptz)
  RETURNS TABLE (id uuid, org_id uuid, topic text, payload jsonb, created_at timestamptz)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = '' AS $$
  WITH picked AS (
    SELECT o.id FROM shasmi.outbox o
     WHERE o.published_at IS NULL AND o.deleted_at IS NULL AND o.topic = ANY (p_topics)
     ORDER BY o.created_at, o.id
     LIMIT least(greatest(p_limit, 1), 100)
     FOR UPDATE SKIP LOCKED)
  UPDATE shasmi.outbox o SET published_at = p_at FROM picked WHERE o.id = picked.id
  RETURNING o.id, o.org_id, o.topic, o.payload, o.created_at $$;
REVOKE ALL ON FUNCTION shasmi_priv.outbox_take(text[], int, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.outbox_take(text[], int, timestamptz) TO shasmi_worker;
RESET ROLE;

SET LOCAL ROLE shasmi_provisioner;
REVOKE CREATE ON SCHEMA shasmi_priv FROM shasmi_relay;
RESET ROLE;
RESET search_path;
