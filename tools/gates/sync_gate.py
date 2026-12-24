#!/usr/bin/env python3
"""Shasmi sync-layer CI gate (24 Dec 2026).

Two parts, both exit 1 on any finding:
  db        sync_gate.py db  --dsn postgresql://...      (run after `alembic upgrade head`, same job as db-gate.sql)
  manifest  sync_gate.py manifest <manifest.json> [...]  (run on the .shasmi fixtures the exporter writes in CI)

Needs only `psql` on PATH (no psycopg). Allow-list: --allow FILE, one check id or check-id:table per line.
Check ids match review/layers/sync/audit.md and checklist.md.
"""
import argparse, json, subprocess, sys

# Tables that leave a device in a .shasmi op log. Control plane, global and cloud-only tables are excluded.
NOT_SYNCED = {"orgs", "users", "permissions", "tenant_routes", "idempotency_keys", "support_access_grants",
              "identity_providers", "org_memberships", "roles", "role_permissions", "package_access",
              "org_settings", "audit_events", "change_events", "sync_receipts", "sync_quarantine", "devices", "checkouts"}
APPEND_ONLY = {"ledger_events", "rate_history", "boq_revision_deltas", "snapshots"}   # never edited, so no tombstone needed
HUMAN_NUMBERS = [("variations", "vo_no"), ("ipc_periods", "period_no"), ("projects", "code"),
                 ("project_resources", "resource_code")]
ORDERED = [("boq_nodes", "parent_id"), ("boq_worksheet_lines", "boq_item_id"), ("complex_resource_lines", "parent_resource_id")]
SOD_TYPES = ("IPC", "AWARD", "TENDER_PRICE", "ESTIMATE_LOCK")


def q(dsn, sql):
    r = subprocess.run(["psql", dsn, "-X", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"psql failed: {r.stderr.strip()}")
    return [line.split("\t") for line in r.stdout.splitlines() if line]


def cols(dsn, table):
    return {r[0] for r in q(dsn, f"SELECT column_name FROM information_schema.columns "
                                 f"WHERE table_schema='shasmi' AND table_name='{table}'")}


def db_checks(dsn):
    out = []
    tables = [r[0] for r in q(dsn, "SELECT tablename FROM pg_tables WHERE schemaname='shasmi'")]
    synced = [t for t in tables if t not in NOT_SYNCED]
    tc = {t: cols(dsn, t) for t in tables}

    # SG1 tombstones on every synced, editable table
    for t in synced:
        if t not in APPEND_ONLY and "deleted_at" not in tc[t]:
            out.append(("SG1", t, "no deleted_at: a delete on one side can't be told from 'never synced'"))
    # SG2 app role cannot hard-delete synced rows (purge runs as a separate role after every device's watermark)
    for (t,) in q(dsn, "SELECT table_name FROM information_schema.role_table_grants WHERE table_schema='shasmi' "
                       "AND grantee='shasmi_app' AND privilege_type='DELETE'"):
        if t in synced:
            out.append(("SG2", t, "shasmi_app holds DELETE: tombstones are optional"))
    # SG3 command provenance on change_events
    need = {"origin_device_id", "client_command_id", "local_seq", "base_rev", "received_at"}
    if "change_events" in tc and need - tc["change_events"]:
        out.append(("SG3", "change_events", f"missing {sorted(need - tc['change_events'])}"))
    # SG4 durable device command ledger, not the 24 h idempotency table
    if "sync_receipts" not in tables:
        out.append(("SG4", "sync_receipts", "no durable (org, device, client_command_id) ledger; idempotency_keys expire in 24 h"))
    else:
        uniq = q(dsn, "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid='shasmi.sync_receipts'::regclass "
                      "AND indisunique")
        if not any("device_id" in u[0] and "client_command_id" in u[0] for u in uniq):
            out.append(("SG4", "sync_receipts", "no UNIQUE over (org_id, device_id, client_command_id)"))
        if "expires_at" in tc["sync_receipts"]:
            out.append(("SG4", "sync_receipts", "receipts expire; keep them at least as long as any device can stay offline"))
    # SG5 audit chain per (org, chain): one chain per device segment plus the cloud chain
    guards = q(dsn, "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid='shasmi.audit_events'::regclass AND indisunique")
    if not any("prev_hash" in g[0] and "chain_id" in g[0] for g in guards):
        out.append(("SG5", "audit_events", "fork guard is (org_id, prev_hash): an offline device's chain can never be appended"))
    # SG6 human-facing numbers: offline rows are provisional, unique only among final numbers
    for t, c in HUMAN_NUMBERS:
        if t not in tc:
            continue
        idx = q(dsn, f"SELECT pg_get_indexdef(i.indexrelid), i.indpred IS NOT NULL FROM pg_index i "
                     f"WHERE i.indrelid='shasmi.{t}'::regclass AND i.indisunique")
        hits = [i for i in idx if f"({c})" in i[0] or f", {c})" in i[0] or f" {c}," in i[0]]
        if any(p == "f" for _, p in hits) and not ({f"{c}_provisional", "number_provisional"} & tc[t]):
            out.append(("SG6", f"{t}.{c}", "unique number with no provisional state: two offline sides collide"))
    # SG7 deterministic sibling order
    for t, parent in ORDERED:
        if t not in tc:
            continue
        idx = q(dsn, f"SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid='shasmi.{t}'::regclass AND indisunique")
        if not any(parent in i[0] and "sort_key" in i[0] for i in idx):
            out.append(("SG7", t, f"no UNIQUE ({parent}, sort_key): two devices produce the same fractional key"))
    # SG8 no large blobs inside synced rows (blobs go to storage by sha256, resumable upload)
    for t, c in q(dsn, "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='shasmi' "
                       "AND data_type='bytea' AND column_name NOT LIKE '%sha256' AND column_name NOT LIKE '%hash' "
                       "AND column_name NOT IN ('signature','public_key')"):
        if t in synced or t == "snapshots":
            out.append(("SG8", f"{t}.{c}", "BYTEA payload in a row: no resume, 1 GB cap, bloats PITR"))
    # SG9 offline approvals of SoD subjects can't be final
    if "approval_requests" in tc:
        chk = " ".join(r[0] for r in q(dsn, "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                            "WHERE conrelid='shasmi.approval_requests'::regclass AND contype='c'"))
        if "offline" not in chk:
            out.append(("SG9", "approval_requests", f"no CHECK stops offline=true AND state='APPROVED' for {SOD_TYPES}"))
    # SG10 server time beside device time on device-originated rows
    for t in ("change_events", "approval_requests", "quotes"):
        if t in tc and "received_at" not in tc[t]:
            out.append(("SG10", t, "no server received_at: deadlines (late bid, validity, lock) would trust the laptop clock"))
    # SG11 base version kept per root for upload (ABA guard), stored with the checkout
    if "checkouts" not in tables:
        out.append(("SG11", "checkouts", "no checkout/lease record (device, project, scope, base_rev, expires_at)"))
    return out


MANIFEST_REQUIRED = {
    "format_version": int, "schema_version": str, "engine_version": str, "app_version": str, "command_schema_version": int,
    "org_id": str, "project_id": str, "device_id": str, "user_id": str, "package_id": str,
    "checkout_id": str, "base_rev": int, "local_seq_from": int, "local_seq_to": int,
    "ops_count": int, "ops_sha256": str, "prev_package_sha256": (str, type(None)),
    "device_chain_head": str, "attachments": list, "displayed_totals": dict,
    "created_at_device": str, "signature": dict,
}


def manifest_checks(path):
    out = []
    m = json.load(open(path))
    for k, typ in MANIFEST_REQUIRED.items():
        if k not in m:
            out.append(("SM1", path, f"missing {k}"))
        elif not isinstance(m[k], typ):
            out.append(("SM1", path, f"{k} has wrong type"))
    if isinstance(m.get("local_seq_from"), int) and isinstance(m.get("local_seq_to"), int):
        if m["local_seq_to"] < m["local_seq_from"]:
            out.append(("SM2", path, "local_seq range reversed"))
        if isinstance(m.get("ops_count"), int) and m["ops_count"] != m["local_seq_to"] - m["local_seq_from"] + 1:
            out.append(("SM2", path, "ops_count does not match local_seq range: gap or duplicate in the outbox"))
    for a in m.get("attachments", []) if isinstance(m.get("attachments"), list) else []:
        if not {"id", "sha256", "size"} <= set(a):
            out.append(("SM3", path, f"attachment entry without id/sha256/size: {a.get('id')}"))
    sig = m.get("signature") if isinstance(m.get("signature"), dict) else {}
    if sig and sig.get("alg") not in ("Ed25519", "ES256"):
        out.append(("SM4", path, "signature alg not pinned to Ed25519/ES256"))
    for bad in ("net_total", "gross_total", "access_token", "refresh_token"):
        if bad in m:
            out.append(("SM5", path, f"{bad} at top level: totals are display-only (displayed_totals), tokens never ship"))
    return out


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("db"); d.add_argument("--dsn", required=True)
    mf = sub.add_parser("manifest"); mf.add_argument("files", nargs="+")
    for p in (d, mf):
        p.add_argument("--allow")
    a = ap.parse_args()
    allow = set()
    if a.allow:
        allow = {l.strip() for l in open(a.allow) if l.strip() and not l.startswith("#")}
    found = db_checks(a.dsn) if a.cmd == "db" else [f for p in a.files for f in manifest_checks(p)]
    found = [f for f in found if f[0] not in allow and f"{f[0]}:{f[1]}" not in allow]
    for cid, where, msg in found:
        print(f"FAIL {cid} {where}: {msg}")
    print(f"sync_gate {a.cmd}: {len(found)} finding(s)")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
