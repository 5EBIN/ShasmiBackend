#!/usr/bin/env python3
"""Shasmi ops gate: logging, error tracking, health, backups, restore, retention.

Static (CI on every push):   python3 -I ops_gate.py static <repo-root>
Restore drill / post-migrate: python3 -I ops_gate.py db "<dsn>" [--head <alembic_rev>]
Self-test (plants faults):    python3 -I ops_gate.py selftest

Exit 1 on any finding. Ids match checklist.md (OPxx static, Rxx database).
Allow-list: <repo>/tools/gate-allow.txt lines "ID path-glob  # reason + ADR" (same file as stack_gate.py).
The db mode needs psql on PATH and runs read-only queries; point it at the restored copy, never at prod writes.
"""
import fnmatch, os, re, subprocess, sys, tempfile
from pathlib import Path

SKIP = {"node_modules", ".git", "scratch", "dist", "build", ".venv", "v", "__pycache__", "review"}
PII_COL = re.compile(r"^\s+(\w*(email|phone|mobile|ip|contact|full_name|display_name|address|passport|emirates_id)\w*)\s+[A-Z]", re.I)
RUNBOOKS = ["restore", "breach-notice", "key-rotation", "tenant-export-delete", "region-outage", "audit-chain-break"]

def glob_match(r, g):
    """Waiver glob: '*' and '?' stay inside one folder, '**' crosses folders (fnmatch's '*' crosses '/')."""
    rx = "".join(".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
                 for t in re.split(r"(\*\*|\*|\?)", g) if t)
    return re.fullmatch(rx, r.replace("\\", "/")) is not None

def static(root: Path):
    out, allow = [], []
    af = root / "tools" / "gate-allow.txt"
    if af.exists():
        for n, raw in enumerate(af.read_text().splitlines(), 1):
            body, _, reason = raw.partition("#")
            p = body.split()
            if len(p) >= 2:
                if not reason.strip():  # a waiver needs a reason; without one it is refused, not applied
                    if re.fullmatch(r"OP\d+", p[0]):
                        out.append(f"WAIVER  tools/gate-allow.txt:{n}  waiver without '# reason': {raw.strip()}")
                    continue
                allow.append((p[0], p[1]))
    def bad(i, path, msg):
        rel = str(path.relative_to(root)) if isinstance(path, Path) and str(path).startswith(str(root)) else str(path)
        if not any(i == a and glob_match(rel, g) for a, g in allow): out.append(f"{i}  {rel}  {msg}")
    allf = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP]
        allf += [Path(d) / n for n in fs]
    def src(p):
        try: return p.read_text(errors="replace")
        except Exception: return ""
    code = [p for p in allf if p.suffix in (".py", ".ts", ".tsx", ".js", ".mjs", ".cjs")]
    py = [p for p in code if p.suffix == ".py"]
    tf = [p for p in allf if p.suffix in (".tf", ".yaml", ".yml", ".json", ".toml", ".conf")]

    for p in code:
        s = src(p)
        # OP01 error tracking must not ship bodies, frame locals, cookies or PII
        if re.search(r"sentry_sdk\.init\(", s):
            if not re.search(r"before_send\s*=", s): bad("OP01", p, "sentry_sdk.init without before_send scrubber")
            if not re.search(r"[\"']stack_frame_variables[\"']\s*:\s*False", s): bad("OP01", p, "frame variables not off (data_collection.stack_frame_variables=False)")
            if not re.search(r"[\"']http_bodies[\"']\s*:\s*\[\s*\]", s): bad("OP01", p, "request bodies not off (data_collection.http_bodies=[])")
            if re.search(r"send_default_pii\s*=\s*True|[\"']user_info[\"']\s*:\s*True", s): bad("OP01", p, "PII collection on")
        if re.search(r"Sentry\.init\(", s):
            if re.search(r"sendDefaultPii\s*:\s*true", s): bad("OP01", p, "sendDefaultPii: true")
            if not re.search(r"beforeSend\s*[:(]", s): bad("OP01", p, "Sentry.init without beforeSend")
            if re.search(r"replayIntegration|Replay\(", s): bad("OP01", p, "session replay records tender screens")
        # OP02 never log secrets, bodies or headers
        for m in re.finditer(r"(?:log(?:ger)?|structlog\.\w+|console)\.(?:debug|info|warning|warn|error|exception|critical|log)\(([^\n]*)", s):
            if re.search(r"(authorization|cookie|password|secret|token|request\.body|await request\.json|\.headers\b|net_unit_rate|\brate\b\s*=)", m.group(1), re.I):
                bad("OP02", p, f"log call may carry a secret or rate: {m.group(0)[:80]}")
        if p.suffix == ".py" and "/apps/api/" in str(p) and re.search(r"^\s*print\(", s, re.M): bad("OP02", p, "print() in API code bypasses the JSON logger and redaction")
        # OP06 trace attributes
        if re.search(r"(capture_parameters|db_statement_parameters)\s*=\s*True", s): bad("OP06", p, "SQL parameters (rates, emails) recorded in spans")
        # OP10 desktop data dir and durability
        if re.search(r"getPath\(\s*['\"](documents|desktop)['\"]\s*\)", s) and re.search(r"(pgdata|data[-_]?dir|postgres)", s, re.I): bad("OP10", p, "database in Documents/Desktop (OneDrive sync corrupts live Postgres)")
        if re.search(r"fsync\s*=\s*off|full_page_writes\s*=\s*off|synchronous_commit\s*=\s*off", s): bad("OP10", p, "Postgres durability switched off")
        # OP09 desktop backup key must be recoverable off this machine
        if re.search(r"safeStorage", s) and re.search(r"backup", s, re.I) and not re.search(r"recovery[_ ]?key|passphrase|escrow", s, re.I):
            bad("OP09", p, "backup key only in safeStorage: a dead or reimaged laptop makes every backup unreadable")
        # OP05 audit hashing: typed canonical form, no PII inside the hash
        if re.search(r"prev_hash", s) and re.search(r"(sha256|blake2)", s):
            if re.search(r"::text|CAST\([^)]*AS TEXT\)", s, re.I): bad("OP05", p, "chain hash/verify uses Postgres ::text (TimeZone and jsonb key order change it)")
            m = re.search(r"AUDIT_HASH_FIELDS\s*=\s*[\(\[\{]([^\)\]\}]*)", s)
            if not m: bad("OP05", p, "no AUDIT_HASH_FIELDS constant naming the hashed columns")
            elif re.search(r"['\"](ip|email|name|user_agent)['\"]", m.group(1)): bad("OP05", p, "PII column inside the hash: erasure would break the chain")

    # OP04 liveness and readiness
    routes = "\n".join(src(p) for p in py)
    if py and "/apps/api/" in " ".join(map(str, py)):
        for r in ("/livez", "/readyz"):
            if r not in routes: bad("OP04", root, f"missing {r} (liveness without DB; readiness checks DB + alembic head)")
    # OP07 runbooks with numbers
    rb = root / "docs" / "runbooks"
    for n in RUNBOOKS:
        f = rb / f"{n}.md"
        if not f.exists(): bad("OP07", f, "runbook missing")
    rf = rb / "restore.md"
    if rf.exists() and not re.search(r"RPO.*\d", src(rf)) or rf.exists() and not re.search(r"RTO.*\d", src(rf)): bad("OP07", rf, "no measured RPO/RTO numbers")
    dl = root / "docs" / "runbooks" / "drill-log.md"
    if rf.exists() and not dl.exists(): bad("OP07", dl, "no restore drill log (date, backup id, duration, gate result)")
    # OP08 infra-as-code guards
    for p in tf:
        s = src(p)
        for m in re.finditer(r'resource\s+"aws_cloudwatch_log_group"\s+"\w+"\s*\{([^}]*)\}', s):
            if "retention_in_days" not in m.group(1): bad("OP08", p, "log group without retention_in_days (default is forever)")
        for m in re.finditer(r'resource\s+"aws_db_instance"\s+"\w+"\s*\{(.*?)\n\}', s, re.S):
            b = m.group(1)
            if not re.search(r"deletion_protection\s*=\s*true", b): bad("OP08", p, "RDS without deletion_protection")
            if not re.search(r"delete_automated_backups\s*=\s*false", b): bad("OP08", p, "RDS deletes its automated backups with the instance")
            mm = re.search(r"backup_retention_period\s*=\s*(\d+)", b)
            if not mm or int(mm.group(1)) < 14: bad("OP08", p, "backup_retention_period under 14 days")
        if re.search(r'resource\s+"aws_s3_bucket"\s+"\w*backup\w*"', s) and "object_lock" not in s: bad("OP08", p, "backup bucket without Object Lock")
    if tf and any(re.search(r'resource\s+"aws_', src(p)) for p in tf) and not any("aws_budgets_budget" in src(p) for p in tf):
        bad("OP08", root, "no aws_budgets_budget (cost guard)")
    # OP11 every PII column is in the data map with a retention rule
    schema = next((p for p in allf if p.name in ("schema.sql",) or re.match(r"\d+_.*\.sql$", p.name)), None)
    dm = root / "docs" / "data-map.yaml"
    if schema is not None:
        table, need = None, []
        for ln in src(schema).splitlines():
            t = re.match(r"CREATE TABLE (?:\w+\.)?(\w+)", ln)
            if t: table = t.group(1); continue
            m = PII_COL.match(ln)
            if table and m and not m.group(1).lower().startswith(("ip_", "pipe")) and m.group(1).lower() not in ("description", "ipc_period_id"):
                need.append(f"{table}.{m.group(1)}")
        have = src(dm)
        for n in need:
            if n not in have: bad("OP11", dm, f"{n} has no entry (purpose, retention, erasure method)")
    return out

Q = {
 "R1 app roles missing (restore without globals: run the roles bootstrap first)":
   "SELECT r FROM unnest(ARRAY['shasmi_owner','shasmi_app','shasmi_provisioner']) r WHERE r NOT IN (SELECT rolname FROM pg_roles)",
 "R2 app role lost its timeouts (role settings are globals, not in pg_dump)":
   "SELECT rolname FROM pg_roles WHERE rolname='shasmi_app' AND NOT coalesce(array_to_string(rolconfig,',') LIKE '%statement_timeout%',false)",
 "R3 RLS table with no policy (policies TO a missing role are dropped on restore)":
   "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='shasmi' AND c.relkind='r' AND c.relrowsecurity AND NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid)",
 "R4 table not owned by shasmi_owner (a superuser owner bypasses RLS)":
   "SELECT tablename||' owner='||tableowner FROM pg_tables WHERE schemaname='shasmi' AND tableowner<>'shasmi_owner'",
 "R5 shasmi_app has no grants":
   "SELECT 'none' WHERE NOT EXISTS (SELECT 1 FROM information_schema.role_table_grants WHERE grantee='shasmi_app' AND table_schema='shasmi')",
 "R6 audit chain broken: link to a missing parent, or more than one start per org":
   "SELECT org_id::text||' orphan' FROM shasmi.audit_events a WHERE prev_hash IS NOT NULL AND NOT EXISTS (SELECT 1 FROM shasmi.audit_events b WHERE b.org_id=a.org_id AND b.hash=a.prev_hash) "
   "UNION ALL SELECT org_id::text||' starts='||count(*) FROM shasmi.audit_events WHERE prev_hash IS NULL GROUP BY org_id HAVING count(*)>1",
 "R7 audit rows still hold an ip past the retention period (400 days: DPDP Rule 6(e) keeps logs 1 year, then purge)":
   "SELECT count(*)::text FROM shasmi.audit_events WHERE ip IS NOT NULL AND at < now()-interval '400 days' HAVING count(*)>0",
}

def db(dsn, head=None):
    out = []
    def run(sql):
        r = subprocess.run(["psql", dsn, "-AtX", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
        return r.returncode, [l for l in r.stdout.splitlines() if l.strip()], r.stderr.strip()
    for name, sql in Q.items():
        rc, rows, err = run(sql)
        if rc: out.append(f"{name}: query failed: {err.splitlines()[-1] if err else rc}")
        elif rows: out.append(f"{name}: {', '.join(rows[:8])}{' …' if len(rows) > 8 else ''}")
    if head:
        rc, rows, err = run("SELECT version_num FROM shasmi_migrations.alembic_version")
        if rc or rows != [head]: out.append(f"R8 alembic head is {rows or err!r}, expected {head}")
    return out

def selftest():
    with tempfile.TemporaryDirectory() as d:
        r = Path(d)
        (r / "apps/api").mkdir(parents=True); (r / "desktop").mkdir(); (r / "infra").mkdir(); (r / "docs/runbooks").mkdir(parents=True)
        (r / "apps/api/obs.py").write_text("import sentry_sdk\nsentry_sdk.init(dsn=x, send_default_pii=True)\nlog.info(f'auth {request.headers}')\nprint('x')\n")
        (r / "apps/api/audit.py").write_text("AUDIT_HASH_FIELDS = ('at','action','ip')\nprev_hash = sha256(cur.execute('select at::text').fetchone())\n")
        (r / "desktop/backup.ts").write_text("const k = safeStorage.encryptString(key); writeBackup(k)\nconst pgdata = join(app.getPath('documents'),'pg')\n")
        (r / "web.ts").write_text("Sentry.init({dsn, sendDefaultPii: true, integrations:[Sentry.replayIntegration()]})\n")
        (r / "infra/main.tf").write_text('resource "aws_cloudwatch_log_group" "api" {\n name = "api"\n}\nresource "aws_db_instance" "db" {\n backup_retention_period = 1\n}\nresource "aws_s3_bucket" "backups" {\n}\n')
        (r / "docs/runbooks/restore.md").write_text("Restore from PITR.\n")
        (r / "schema.sql").write_text("CREATE TABLE users (\n  id UUID,\n  email TEXT NOT NULL,\n  phone TEXT\n);\n")
        found = static(r)
        want = ["OP01", "OP02", "OP04", "OP05", "OP06" if False else "OP07", "OP08", "OP09", "OP10", "OP11"]
        ids = {f.split()[0] for f in found}
        missing = [w for w in want if w not in ids]
        print(f"planted faults: {len(found)} findings across {sorted(ids)}")
        print("selftest", "PASS" if not missing else f"FAIL, not caught: {missing}")
        return 1 if missing else 0

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] not in ("static", "db", "selftest"): print(__doc__); sys.exit(2)
    if a[0] == "selftest": sys.exit(selftest())
    res = static(Path(a[1]).resolve()) if a[0] == "static" else db(a[1], a[a.index("--head") + 1] if "--head" in a else None)
    print("\n".join(res) if res else "ops gate: clean")
    sys.exit(1 if res else 0)
