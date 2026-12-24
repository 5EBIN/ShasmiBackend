#!/usr/bin/env python3
"""Shasmi RBAC CI gate (24 Dec 2026). Adds to stack_gate, auth_gate (AU-*) and api_gate (C*); doesn't repeat them.

Usage:
  python3 -I rbac_gate.py static <repo_root>       # code rules RB-01..RB-08
  python3 -I rbac_gate.py db "<psql conninfo>"     # schema + attack rules RD-01..RD-12 on a migrated DB (superuser)
  python3 -I rbac_gate.py selftest                 # plants static faults in a temp tree, each must be caught
Exit 1 on any finding. Allow-list: tools/gate-allow.txt lines "RULE path reason".
Names it expects (from design.md): role_assignments, sod_rules, approval_contributors, access_policies,
authz_change_log, visible_project_ids(), current_support_scope(), shasmi_priv.change_membership().
"""
import ast, os, re, sys, subprocess, tempfile, pathlib, textwrap

FAILS = []
def bad(rule, where, msg): FAILS.append(f"{rule}  {where}: {msg}")

def allowed(root):
    f = pathlib.Path(root, "tools", "gate-allow.txt"); out = set()
    if f.exists():
        for line in f.read_text().splitlines():
            body, _, reason = line.partition("#")
            p = body.split()
            if len(p) >= 2 and reason.strip() and p[0].startswith(("RB-", "RD-")): out.add((p[0], p[1]))
    return out

def walk(root, exts, skip=("node_modules", ".git", "scratch", ".venv", "dist", "build", "tests")):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in skip]
        for n in fn:
            if n.endswith(exts): yield os.path.join(dp, n)

HTTP = {"get", "post", "put", "patch", "delete"}
def load_catalogue(root):
    """shasmi/platform/authz/catalogue.py must define PERMISSIONS = {key: Perm(scope=..., tier=..., external_ok=...)}"""
    for p in walk(root, (".py",)):
        if p.replace("\\", "/").endswith("authz/catalogue.py"):
            tree = ast.parse(open(p, encoding="utf-8").read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "PERMISSIONS" for t in node.targets) \
                        and isinstance(node.value, ast.Dict):
                    cat = {}
                    for k, v in zip(node.value.keys, node.value.values):
                        if isinstance(k, ast.Constant):
                            kw = {a.arg: a.value for a in getattr(v, "keywords", [])}
                            cat[k.value] = {n: (x.value if isinstance(x, ast.Constant) else None) for n, x in kw.items()}
                    return p, cat
    return None, {}

def static(root):
    allow = allowed(root)
    cat_path, cat = load_catalogue(root)
    if not cat_path:
        bad("RB-02", root, "no authz/catalogue.py with a PERMISSIONS dict"); 
    for key, meta in cat.items():
        for field in ("scope", "tier", "external_ok"):
            if meta.get(field) is None:
                bad("RB-05", cat_path, f"{key}: missing {field}=")
        if re.search(r"\.(approve|certify|lock|award|open)$", key) and meta.get("tier") != "CRITICAL":
            bad("RB-05", cat_path, f"{key}: approve/certify/lock/award/open keys must be tier CRITICAL")
        if meta.get("tier") == "CRITICAL" and meta.get("external_ok"):
            bad("RB-05", cat_path, f"{key}: CRITICAL keys can't be external_ok")
    for p in walk(root, (".py",)):
        rel = os.path.relpath(p, root).replace("\\", "/")
        src = open(p, encoding="utf-8").read()
        try: tree = ast.parse(src)
        except SyntaxError: continue
        in_authz = "/authz/" in "/" + rel
        for node in ast.walk(tree):
            # RB-01: every route handler declares a permission (Depends/Security(require(...)) param or @requires/@public)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                routes = [d for d in node.decorator_list if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                          and d.func.attr in HTTP]
                if routes:
                    text = ast.unparse(node.args) + " ".join(ast.unparse(d) for d in node.decorator_list)
                    if not re.search(r"\b(require|requires|public_route)\s*\(", text) and ("RB-01", rel) not in allow:
                        bad("RB-01", f"{rel}:{node.lineno}", f"route {node.name} has no require()/requires()/public_route()")
            if isinstance(node, ast.Call):
                fn = ast.unparse(node.func)
                # RB-02 / RB-06: permission keys exist; project-scoped keys pass a resource
                if fn.split(".")[-1] in ("require", "requires", "can") and node.args and isinstance(node.args[0], ast.Constant):
                    key = node.args[0].value
                    if cat and key not in cat:
                        bad("RB-02", f"{rel}:{node.lineno}", f"unknown permission '{key}'")
                    elif cat and cat[key].get("scope") in ("PROJECT", "PACKAGE", "BILL") and len(node.args) + len(node.keywords) < 2:
                        bad("RB-06", f"{rel}:{node.lineno}", f"'{key}' is {cat[key]['scope']}-scoped: pass the resource")
                # RB-04: tenant/user settings only in platform/db
                if fn.endswith("execute") and "set_config" in ast.unparse(node) and "platform/db/" not in rel:
                    bad("RB-04", f"{rel}:{node.lineno}", "set_config outside platform/db")
            # RB-03: decisions by role name outside authz
            if isinstance(node, ast.Compare) and not in_authz:
                t = ast.unparse(node)
                if re.search(r"\b(org_role|role|role_key|roles)\b", t) and re.search(r"['\"](OWNER|ADMIN|ESTIMATOR|COMMERCIAL_MANAGER|SITE_QS|QS|VIEWER|SUBCONTRACTOR|ESTIMATION_MANAGER|PROCUREMENT|PLANNER)['\"]", t):
                    if ("RB-03", rel) not in allow:
                        bad("RB-03", f"{rel}:{node.lineno}", "decides by role name; check a permission")
        # RB-07: roles/permissions read from token claims (stale until refresh)
        for m in re.finditer(r"(claims|payload|token|jwt)\s*(\[|\.get\()\s*['\"](user_role|role|roles|permissions|app_metadata)['\"]", src):
            if ("RB-07", rel) not in allow:
                bad("RB-07", f"{rel}:{src.count(chr(10),0,m.start())+1}", "authz from JWT claims; load grants per request")
    # RB-08: front end decides by role names instead of can('perm')
    for p in walk(root, (".ts", ".tsx")):
        rel = os.path.relpath(p, root).replace("\\", "/"); src = open(p, encoding="utf-8").read()
        for m in re.finditer(r"(role|roles|orgRole)\s*(===|==|!==|\.includes\()\s*\(?\s*['\"][A-Z_]{2,}['\"]", src):
            if ("RB-08", rel) not in allow:
                bad("RB-08", f"{rel}:{src.count(chr(10),0,m.start())+1}", "UI gates on a role name; use can('perm')")

# ---------------------------------------------------------------- db rules
def psql(conn, sql):
    r = subprocess.run(["psql", conn, "-X", "-q", "-tA", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
    return r.returncode, (r.stdout.strip() + ("\n" + r.stderr.strip() if r.stderr.strip() else "")).strip()

def one(conn, sql):
    rc, out = psql(conn, sql); return out if rc == 0 else None

ORG = "00000000-0000-0000-0000-0000000000a0"
U = {k: f"00000000-0000-0000-0000-0000000000{k}" for k in ("b1", "b2", "b3", "b4")}  # owner, admin, member, support
def attack(conn, rule, setup, as_user, stmt, expect_error):
    """Seed inside one transaction as superuser, then act as shasmi_app; always ROLLBACK."""
    sql = f"""BEGIN; SET search_path=shasmi;
INSERT INTO orgs(id,name,currency) VALUES ('{ORG}','gate org','AED');
INSERT INTO org_settings(org_id) VALUES ('{ORG}');
INSERT INTO users(id,email,name) VALUES ('{U['b1']}','o@g','O'),('{U['b2']}','a@g','A'),('{U['b3']}','m@g','M'),('{U['b4']}','s@g','S');
INSERT INTO org_memberships(org_id,user_id,org_role,status) VALUES ('{ORG}','{U['b1']}','OWNER','ACTIVE'),('{ORG}','{U['b2']}','ADMIN','ACTIVE'),('{ORG}','{U['b3']}','MEMBER','ACTIVE');
INSERT INTO permissions(key,module,description) VALUES ('gate.prepare','gate','x'),('gate.certify','gate','x') ON CONFLICT DO NOTHING;
INSERT INTO projects(id,org_id,code,name,currency) VALUES ('00000000-0000-0000-0000-000000000cc1','{ORG}','G1','g1','AED'),('00000000-0000-0000-0000-000000000cc2','{ORG}','G2','g2','AED');
INSERT INTO roles(id,org_id,key,name) VALUES ('00000000-0000-0000-0000-000000000dd1','{ORG}','GATE_PREP','p'),('00000000-0000-0000-0000-000000000dd2','{ORG}','GATE_EXT','e');
{setup}
SET LOCAL ROLE shasmi_app;
SELECT set_config('app.org_id','{ORG}',true), set_config('app.user_id','{U[as_user]}',true);
{stmt}
ROLLBACK;"""
    rc, out = psql(conn, sql)
    if expect_error and rc == 0:
        bad(rule, "db", f"attack succeeded: {stmt.strip()[:110]}")
    if not expect_error:
        if rc != 0: bad(rule, "db", f"check could not run: {out.splitlines()[-1] if out else ''}")
        elif out.splitlines()[-1].strip() not in ("0", "t"):
            bad(rule, "db", f"attack succeeded ({out.splitlines()[-1]} rows): {stmt.strip()[:110]}")

def db(conn):
    def exists(sql): return one(conn, f"SELECT EXISTS({sql})") == "t"
    tables = ["role_assignments", "sod_rules", "approval_contributors", "access_policies", "authz_change_log", "org_units"]
    for t in tables:
        if not exists(f"SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='{t}'"):
            bad("RD-01", "db", f"table shasmi.{t} missing")
    if exists("SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='role_assignments'"):
        for col, nn in (("scope_kind", True), ("scope_id", True), ("valid_until", False), ("granted_by", True), ("reason", True), ("revoked_at", False)):
            r = one(conn, f"SELECT is_nullable FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='role_assignments' AND column_name='{col}'")
            if r is None or r == "": bad("RD-02", "role_assignments", f"column {col} missing")
            elif nn and r != "NO": bad("RD-02", "role_assignments", f"{col} must be NOT NULL")
    # RD-03 project visibility: every table with project_id has a RESTRICTIVE policy calling visible_project_ids()
    missing = one(conn, """SELECT string_agg(c.table_name, ',') FROM information_schema.columns c
      WHERE c.table_schema='shasmi' AND c.column_name='project_id' AND c.table_name NOT IN ('role_assignments')
      AND NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid=('shasmi.'||c.table_name)::regclass AND NOT p.polpermissive
                      AND pg_get_expr(p.polqual, p.polrelid) LIKE '%visible_project_ids%')""")
    if missing: bad("RD-03", "db", f"no project-visibility RESTRICTIVE policy on: {missing}")
    # RD-04 triggers
    for tbl, needle in (("role_permissions", "guard"), ("approval_requests", "guard")):
        if not exists(f"SELECT 1 FROM pg_trigger WHERE tgrelid='shasmi.{tbl}'::regclass AND NOT tgisinternal AND tgname LIKE '%{needle}%'"):
            bad("RD-04", tbl, f"no {needle} trigger")
    for tbl in ("roles", "role_permissions", "role_assignments", "org_memberships", "support_access_grants", "access_policies"):
        if exists(f"SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='{tbl}'") and not exists(
                f"SELECT 1 FROM pg_trigger t JOIN pg_proc f ON f.oid=t.tgfoid WHERE t.tgrelid='shasmi.{tbl}'::regclass AND NOT t.tgisinternal AND f.proname LIKE '%authz%'"):
            bad("RD-05", tbl, "authz changes not logged by a trigger")
    # RD-06 SECURITY DEFINER authz functions: search_path set, owner not superuser/bypassrls
    bad_defs = one(conn, """SELECT string_agg(n.nspname||'.'||p.proname, ',') FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN pg_roles r ON r.oid=p.proowner WHERE n.nspname IN ('shasmi','shasmi_priv') AND p.prosecdef
      AND (r.rolsuper OR r.rolbypassrls OR NOT coalesce(array_to_string(p.proconfig, ',') LIKE '%search_path%', false))""")
    if bad_defs: bad("RD-06", "db", f"unsafe SECURITY DEFINER: {bad_defs}")
    # RD-07 sod_rules seeds the platform pairs
    if exists("SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='sod_rules'"):
        need = [("ipc.prepare", "ipc.certify"), ("library.rate.propose", "library.rate.approve"),
                ("award.recommend", "award.approve"), ("variation.raise", "variation.approve")]
        for a, b in need:
            if not exists(f"SELECT 1 FROM shasmi.sod_rules WHERE (perm_a,perm_b) IN (('{a}','{b}'),('{b}','{a}'))"):
                bad("RD-07", "sod_rules", f"missing pair {a} / {b} (seed migration)")
    # ---- attack rules: each must fail or return 0 rows ----
    ra = exists("SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='role_assignments'")
    grant_c1 = (f"INSERT INTO role_assignments(id,org_id,user_id,role_id,scope_kind,scope_id,valid_until,granted_by,reason) VALUES "
                f"(gen_random_uuid(),'{ORG}','{U['b3']}','00000000-0000-0000-0000-000000000dd1','PROJECT','00000000-0000-0000-0000-000000000cc1',NULL,'{U['b1']}','gate');") if ra else ""
    attack(conn, "RD-08", grant_c1, "b3", "SELECT count(*) FROM projects WHERE code='G2';", expect_error=False)   # member of G1 sees G2
    expired = grant_c1.replace("NULL,", "now()-interval '1 day',") if ra else ""
    attack(conn, "RD-08", expired, "b3", "SELECT count(*) FROM projects WHERE code='G1';", expect_error=False)    # expired grant
    sod = "INSERT INTO sod_rules VALUES ('gate.prepare','gate.certify') ON CONFLICT DO NOTHING;" if exists("SELECT 1 FROM pg_tables WHERE schemaname='shasmi' AND tablename='sod_rules'") else ""
    attack(conn, "RD-09", sod + f"INSERT INTO role_permissions(role_id,permission_key,org_id) VALUES ('00000000-0000-0000-0000-000000000dd1','gate.prepare','{ORG}');",
           "b2", f"INSERT INTO role_permissions(role_id,permission_key,org_id) VALUES ('00000000-0000-0000-0000-000000000dd1','gate.certify','{ORG}');", expect_error=True)
    has_aud = exists("SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='roles' AND column_name='audience'")
    attack(conn, "RD-09", "UPDATE roles SET audience='EXTERNAL' WHERE key='GATE_EXT';" if has_aud else "",
           "b2", f"INSERT INTO role_permissions(role_id,permission_key,org_id) VALUES ('00000000-0000-0000-0000-000000000dd2','gate.certify','{ORG}');", expect_error=True)
    ins = ("INSERT INTO approval_requests(id,org_id,subject_type,subject_id,subject_hash,required_permission,state,requested_by,decided_by,decided_at{x}) "
           f"VALUES ('00000000-0000-0000-0000-000000000ee1','{ORG}','{{st}}',gen_random_uuid(),'h','gate.certify','APPROVED',"+"'{req}','{dec}',now(){y});")
    attack(conn, "RD-10", "", "b3", ins.format(st="IPC", x="", y="", req=U['b2'], dec=U['b3']), expect_error=True)              # decider lacks permission
    attack(conn, "RD-10", "", "b3", ins.format(st="AWARD", x=",self_approved,reason", y=",true,'busy'", req=U['b3'], dec=U['b3']), expect_error=True)  # STRICT org
    has_cm = exists("SELECT 1 FROM pg_proc WHERE proname='change_membership'")
    attack(conn, "RD-11", "", "b2", f"SELECT shasmi_priv.add_membership('{ORG}','{U['b4']}','OWNER');", expect_error=True)
    if has_cm:
        attack(conn, "RD-11", "", "b2", f"SELECT shasmi_priv.change_membership('{ORG}','{U['b1']}','OWNER','SUSPENDED');", expect_error=True)
    else:
        bad("RD-11", "db", "shasmi_priv.change_membership() missing: role change/suspension has no guarded path")
    has_sup = exists("SELECT 1 FROM pg_proc WHERE proname='current_support_scope'")
    grant = (f"INSERT INTO support_access_grants VALUES (gen_random_uuid(),'{ORG}','{U['b1']}','{U['b4']}','READ','gate',now()+interval '1 hour',NULL);")
    if not has_sup: bad("RD-12", "db", "no current_support_scope(): break-glass grants aren't honoured by RLS")
    attack(conn, "RD-12", grant, "b4", "UPDATE projects SET name='x' WHERE code='G1'; SELECT count(*) FROM projects WHERE name='x';", expect_error=False)

# ---------------------------------------------------------------- selftest
PLANTS = {
    "RB-01": ("shasmi/modules/boq/router.py", "from fastapi import APIRouter\nrouter=APIRouter()\n@router.get('/v1/x')\ndef x(): return 1\n"),
    "RB-02": ("shasmi/modules/boq/service.py", "def f(a): require('boq.delete_everything', a)\n"),
    "RB-03": ("shasmi/modules/ipc/service.py", "def f(m):\n    if m.org_role == 'ADMIN': return 1\n"),
    "RB-04": ("shasmi/modules/boq/repo.py", "def f(s): s.execute(\"select set_config('app.org_id', :o, true)\")\n"),
    "RB-05": ("shasmi/platform/authz/catalogue.py", None),
    "RB-06": ("shasmi/modules/boq/commands.py", "def f(): require('boq.edit')\n"),
    "RB-07": ("shasmi/platform/identity/claims.py", "def f(claims): return claims['user_role']\n"),
    "RB-08": ("web/src/Grid.tsx", "export const show = (role: string) => role === 'ESTIMATOR'\n"),
}
GOOD_CAT = ("class Perm:\n    def __init__(self, **k): pass\nPERMISSIONS = {\n"
            " 'boq.edit': Perm(scope='PROJECT', tier='LOW', external_ok=False),\n"
            " 'ipc.certify': Perm(scope='PROJECT', tier='CRITICAL', external_ok=False),\n}\n")
BAD_CAT = GOOD_CAT.replace("tier='CRITICAL'", "tier='HIGH'")
GOOD_ROUTE = ("from fastapi import APIRouter, Depends\nrouter=APIRouter()\n@router.get('/v1/projects/{p}/boq')\n"
              "def x(p, actor=Depends(require('boq.edit', 'project'))): return 1\n")

def selftest():
    ok = True
    for rule, (path, body) in PLANTS.items():
        with tempfile.TemporaryDirectory() as d:
            cat = pathlib.Path(d, "shasmi/platform/authz/catalogue.py"); cat.parent.mkdir(parents=True, exist_ok=True)
            cat.write_text(BAD_CAT if rule == "RB-05" else GOOD_CAT)
            r = pathlib.Path(d, "shasmi/modules/boq/router.py"); r.parent.mkdir(parents=True, exist_ok=True); r.write_text(GOOD_ROUTE)
            if body:
                f = pathlib.Path(d, path); f.parent.mkdir(parents=True, exist_ok=True); f.write_text(body)
            FAILS.clear(); static(d)
            hit = any(x.startswith(rule) for x in FAILS)
            print(f"{'caught' if hit else 'MISSED'}  {rule}"); ok &= hit
    with tempfile.TemporaryDirectory() as d:
        cat = pathlib.Path(d, "shasmi/platform/authz/catalogue.py"); cat.parent.mkdir(parents=True); cat.write_text(GOOD_CAT)
        r = pathlib.Path(d, "shasmi/modules/boq/router.py"); r.parent.mkdir(parents=True); r.write_text(GOOD_ROUTE)
        FAILS.clear(); static(d); print(f"clean tree: {len(FAILS)} findings {FAILS}"); ok &= not FAILS
    return ok

if __name__ == "__main__":
    if len(sys.argv) < 2: print(__doc__); sys.exit(2)
    mode = sys.argv[1]
    if mode == "selftest": sys.exit(0 if selftest() else 1)
    if mode == "static": static(sys.argv[2])
    elif mode == "db": db(sys.argv[2])
    else: print(__doc__); sys.exit(2)
    for f in FAILS: print(f)
    print(f"{len(FAILS)} finding(s)"); sys.exit(1 if FAILS else 0)
