#!/usr/bin/env python3
"""Shasmi auth-layer CI gate (24 Dec 2026). Complements review/stack_gate.py (A5, A9, U*, W2) without repeating it.

Usage:
  python3 -I auth_gate.py static <repo_root>      # code + Supabase/GoTrue config rules
  python3 -I auth_gate.py db "<psql conninfo>"    # schema rules on a migrated database (superuser or shasmi_owner)
  python3 -I auth_gate.py selftest                 # plants faults in a temp tree and checks each is caught
Exit 1 on any failure. Allow-list: tools/gate-allow.txt lines "RULE path reason" (same file as stack_gate).
Rule ids match checklist.md (AU-xx).
"""
import os, re, sys, subprocess, tempfile, textwrap, pathlib

FAILS = []
def bad(rule, where, msg): FAILS.append(f"{rule}  {where}: {msg}")

def allow(root):
    f = pathlib.Path(root, "tools", "gate-allow.txt")
    out = set()
    if f.exists():
        for line in f.read_text().splitlines():
            body, _, reason = line.partition("#")
            parts = body.split()
            if len(parts) >= 2 and reason.strip() and parts[0].startswith("AU-"): out.add((parts[0], parts[1]))
    return out

def files(root, exts, skip=("node_modules", ".git", "scratch", ".venv", "dist", "build")):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in skip]
        for n in fn:
            if n.endswith(exts): yield os.path.join(dp, n)

def call_args(src, fname):
    """Yield (lineno, argtext) for each call fname(...) with balanced parentheses."""
    for m in re.finditer(r"\b" + re.escape(fname) + r"\s*\(", src):
        i, depth = m.end(), 1
        while i < len(src) and depth:
            depth += {"(": 1, ")": -1}.get(src[i], 0); i += 1
        yield src.count("\n", 0, m.start()) + 1, src[m.end():i - 1]

# ---------------------------------------------------------------- static rules
def static(root):
    al = allow(root)
    def b(rule, f, line, msg):
        rel = os.path.relpath(f, root)
        if (rule, rel) not in al: bad(rule, f"{rel}:{line}", msg)
    for f in files(root, (".py",)):
        src = open(f, encoding="utf-8", errors="replace").read()
        if "/tests/" in f.replace("\\", "/") or os.path.basename(f).startswith("test_"):
            continue
        # AU-01 JWT decode: pinned asymmetric algorithms, issuer, audience, no verification switched off
        for ln, a in call_args(src, "jwt.decode"):
            if "algorithms" not in a: b("AU-01", f, ln, "jwt.decode without algorithms=")
            elif re.search(r"algorithms\s*=\s*[^\[\(]", a) and not re.search(r"algorithms\s*=\s*(ALLOWED|settings\.|cfg\.)", a):
                b("AU-01", f, ln, "algorithms not a literal list or ALLOWED_* constant (header-driven alg?)")
            if re.search(r"[\"'](HS256|HS384|HS512|none)[\"']", a): b("AU-01", f, ln, "symmetric or none algorithm allowed")
            if "issuer" not in a: b("AU-01", f, ln, "no issuer=")
            if "audience" not in a: b("AU-01", f, ln, "no audience=")
            if re.search(r"verify_(signature|aud|iss|exp)[\"']\s*:\s*False", a): b("AU-01", f, ln, "verification switched off")
        if re.search(r"get_unverified_header\([^)]*\)\s*\[\s*[\"']alg", src):
            b("AU-01", f, src.count("\n", 0, src.find("get_unverified_header")) + 1, "alg read from the token header")
        # AU-02 the API never holds the service_role / secret key (bypasses RLS)
        for m in re.finditer(r"SERVICE_ROLE|service_role_key|sb_secret_", src):
            fp = f.replace("\\", "/")
            if "apps/api" in fp and "/adapters/identity/" not in fp:   # only the auth adapter may hold it (IP forwarding needs sb_secret)
                b("AU-02", f, src.count("\n", 0, m.start()) + 1, "service_role/secret key outside adapters/identity")
        # AU-03 cookie flags
        for ln, a in call_args(src, "set_cookie"):
            name = re.search(r"(?:key\s*=\s*)?[\"']([^\"']+)[\"']", a)
            name = name.group(1) if name else "?"
            if "httponly=True" not in a.replace(" ", ""): b("AU-03", f, ln, f"cookie {name}: httponly not True")
            if "secure=True" not in a.replace(" ", ""): b("AU-03", f, ln, f"cookie {name}: secure not True")
            if re.search(r"\bdomain\s*=", a): b("AU-03", f, ln, f"cookie {name}: Domain set (use __Host- and no Domain)")
            ss = re.search(r"samesite\s*=\s*[\"'](\w+)", a, re.I)
            ss = ss.group(1).lower() if ss else None
            if ss is None or ss == "none": b("AU-03", f, ln, f"cookie {name}: SameSite missing or None")
            if re.search(r"pkce|state|verifier|nonce", name, re.I):
                if ss == "strict": b("AU-04", f, ln, f"cookie {name}: Strict is dropped on the IdP's redirect back (probe B); use Lax, max_age<=600")
                if not re.search(r"max_age\s*=\s*([1-9]\d{0,2}|600)\b", a): b("AU-04", f, ln, f"cookie {name}: needs max_age <= 600")
            elif ss and not name.startswith("__Host-"): b("AU-03", f, ln, f"session cookie {name}: name must start with __Host-")
        # AU-05 org id from the client must not reach set_config before a membership check
        for m in re.finditer(r"set_config\(\s*['\"]app\.org_id", src):
            window = src[max(0, m.start() - 1200):m.start()]
            if re.search(r"headers|path_params|query_params|cookies", window) and not re.search(r"membership|require_member|assert_member", window):
                b("AU-05", f, src.count("\n", 0, m.start()) + 1, "org id from the request set without a visible membership check")
        # AU-06 email equality in auth code must be case-folded; identity is by sub, never email
        if re.search(r"/(auth|authz|identity)/", f.replace("\\", "/")):
            for m in re.finditer(r"\.email\s*==|==\s*\w+\.email\b", src):
                b("AU-06", f, src.count("\n", 0, m.start()) + 1, "email compared in auth code (match users by sub; invites by token)")
        # AU-07 grace / expiry maths on wall clock alone
        if re.search(r"/(offline|grace|desktop)", f.replace("\\", "/")) and re.search(r"(datetime\.now|time\.time)\(", src) \
                and not re.search(r"monotonic|last_seen_max|clock_rollback", src):
            b("AU-07", f, 1, "offline grace uses wall clock with no rollback guard")
    # AU-08 web: no Supabase JS session in the browser (BFF owns it)
    for f in files(os.path.join(root, "apps", "web"), (".ts", ".tsx", ".js")) if os.path.isdir(os.path.join(root, "apps", "web")) else []:
        src = open(f, encoding="utf-8", errors="replace").read()
        if re.search(r"createClient\(|@supabase/(supabase-js|ssr)", src):
            b("AU-08", f, 1, "Supabase client in the web bundle: the BFF owns sign-in and tokens")
    config_checks(root, b)

def config_checks(root, b):
    # Supabase CLI config (hosted / local dev)
    for f in files(root, ("config.toml",)):
        if "supabase" not in f: continue
        try:
            import tomllib
            c = tomllib.loads(open(f, "rb").read().decode())
        except Exception as e:
            b("AU-10", f, 1, f"unreadable: {e}"); continue
        a = c.get("auth", {}); em = a.get("email", {}); se = a.get("sessions", {})
        need = [
            (a.get("enable_refresh_token_rotation") is True, "auth.enable_refresh_token_rotation = true"),
            (a.get("refresh_token_reuse_interval", 10) <= 10, "auth.refresh_token_reuse_interval <= 10"),
            (a.get("jwt_expiry", 3600) <= 900, "auth.jwt_expiry <= 900 (short token; revocation check covers the rest)"),
            (a.get("enable_anonymous_sign_ins") is not True, "auth.enable_anonymous_sign_ins off"),
            (a.get("minimum_password_length", 6) >= 8, "auth.minimum_password_length >= 8 (ASVS 5.0 V6.2; 15 recommended)"),
            (em.get("enable_confirmations") is True, "auth.email.enable_confirmations = true"),
            (em.get("double_confirm_changes") is True, "auth.email.double_confirm_changes = true"),
            (em.get("secure_password_change") is True, "auth.email.secure_password_change = true"),
            (bool(se.get("timebox")) and bool(se.get("inactivity_timeout")), "auth.sessions timebox + inactivity_timeout set (Pro plan)"),
            (not any("**" in u or u.startswith("http://") and "localhost" not in u for u in a.get("additional_redirect_urls", [])),
             "auth.additional_redirect_urls: no ** wildcards, https only"),
        ]
        for ok, msg in need:
            if not ok: b("AU-10", f, 1, msg)
    # Self-hosted GoTrue env (UAE profile); names per supabase/auth README, check against the deployed version
    for f in files(root, (".env", ".env.example", ".env.prod", "gotrue.env")):
        src = open(f, encoding="utf-8", errors="replace").read()
        if "GOTRUE_" not in src: continue
        env = dict(re.findall(r"^\s*(GOTRUE_[A-Z_]+)\s*=\s*\"?([^\"\n#]*)", src, re.M))
        rules = [
            (env.get("GOTRUE_MAILER_AUTOCONFIRM", "false").lower() == "false", "GOTRUE_MAILER_AUTOCONFIRM=false"),
            (env.get("GOTRUE_SECURITY_REFRESH_TOKEN_ROTATION_ENABLED", "").lower() == "true", "GOTRUE_SECURITY_REFRESH_TOKEN_ROTATION_ENABLED=true"),
            (env.get("GOTRUE_EXTERNAL_ANONYMOUS_USERS_ENABLED", "false").lower() == "false", "anonymous users off"),
            (bool(env.get("GOTRUE_SESSIONS_TIMEBOX")) and bool(env.get("GOTRUE_SESSIONS_INACTIVITY_TIMEOUT")), "session timebox + inactivity timeout"),
            (bool(env.get("GOTRUE_RATE_LIMIT_HEADER")), "GOTRUE_RATE_LIMIT_HEADER set (else every user shares the BFF's IP limit)"),
            (env.get("GOTRUE_MAILER_SECURE_EMAIL_CHANGE_ENABLED", "true").lower() == "true", "secure email change on"),
            (env.get("GOTRUE_SECURITY_UPDATE_PASSWORD_REQUIRE_REAUTHENTICATION", "").lower() == "true", "password change needs reauthentication"),
            ("**" not in env.get("GOTRUE_URI_ALLOW_LIST", ""), "GOTRUE_URI_ALLOW_LIST without ** wildcards"),
        ]
        for ok, msg in rules:
            if not ok: b("AU-11", f, 1, msg)

# ---------------------------------------------------------------- database rules
DB_SQL = r"""
WITH s AS (SELECT 'shasmi'::text n)
SELECT 'AU-20', 'one person, several sign-ins: user_identities(idp_subject UNIQUE, user_id, provider), linked only after the user proves both',
  (SELECT count(*) FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='user_identities'
     AND column_name IN ('idp_subject','user_id','provider','linked_at')) = 4
UNION ALL
SELECT 'AU-21', 'email is not a unique key (Supabase: emails not unique; SSO makes a 2nd user) and is stored case-folded',
  NOT EXISTS (SELECT 1 FROM pg_indexes WHERE schemaname='shasmi' AND tablename='users' AND indexdef ~* 'UNIQUE.*\((lower\()?email\)?\)$')
  AND (EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='users' AND column_name='email' AND udt_name='citext')
       OR EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='shasmi.users'::regclass AND contype='c' AND pg_get_constraintdef(oid) ILIKE '%lower(email)%'))
UNION ALL
SELECT 'AU-22', 'tenant tables require an ACTIVE membership in the database (restrictive policy or checked current_org_id)',
  NOT EXISTS (
    SELECT 1 FROM pg_policies p WHERE p.schemaname='shasmi' AND p.policyname='org_isolation' AND p.tablename<>'org_memberships'
      AND NOT EXISTS (SELECT 1 FROM pg_policies r WHERE r.schemaname='shasmi' AND r.tablename=p.tablename AND r.permissive='RESTRICTIVE'
                      AND r.qual ILIKE '%member%'))
  OR EXISTS (SELECT 1 FROM pg_proc WHERE proname='current_org_id' AND prosrc ILIKE '%org_memberships%' AND prosrc ILIKE '%ACTIVE%')
UNION ALL
SELECT 'AU-23', 'server-side session table (shasmi_priv.auth_sessions) with revoked_at, aal, idle and absolute expiry',
  (SELECT count(*) FROM information_schema.columns WHERE table_schema='shasmi_priv' AND table_name='auth_sessions'
     AND column_name IN ('revoked_at','aal','idle_expires_at','absolute_expires_at','idp_session_id','user_id')) = 6
UNION ALL
SELECT 'AU-24', 'device registry (devices) with public key, revoked_at, last_online_at, grace_until',
  (SELECT count(*) FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='devices'
     AND column_name IN ('public_key','revoked_at','last_online_at','grace_until','user_id','org_id')) = 6
UNION ALL
SELECT 'AU-25', 'invitations store a token hash with expiry and single use, not a plain token or email match',
  (SELECT count(*) FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='invitations'
     AND column_name IN ('token_hash','expires_at','accepted_at','accepted_by','email')) = 5
  AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='invitations' AND column_name='token')
UNION ALL
SELECT 'AU-26', 'provision_user takes no email argument (email comes from the verified token claim)',
  NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
              WHERE n.nspname='shasmi_priv' AND p.proname='provision_user' AND pg_get_function_arguments(p.oid) ILIKE '%email%')
UNION ALL
SELECT 'AU-27', 'org_settings carries session policy (idle/absolute minutes, offline_grace_days <= 14)',
  (SELECT count(*) FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='org_settings'
     AND column_name IN ('session_idle_minutes','session_absolute_hours','offline_grace_days')) = 3
UNION ALL
SELECT 'AU-28', 'identity_providers domains need proof of ownership (verified_at per domain)',
  EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name IN ('identity_providers','sso_domains')
          AND column_name IN ('domain_verified_at','verified_at'))
UNION ALL
SELECT 'AU-29', 'support access needs a reason and is checked per request (reason column, not only expires_at)',
  EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name='support_access_grants' AND column_name='reason');
"""

def db(conninfo):
    r = subprocess.run(["psql", conninfo, "-X", "-At", "-F", "\t", "-c", DB_SQL], capture_output=True, text=True)
    if r.returncode:
        bad("AU-DB", "psql", r.stderr.strip()); return
    for line in r.stdout.strip().splitlines():
        rule, msg, ok = line.split("\t")
        print(("PASS " if ok == "t" else "FAIL ") + rule + "  " + msg)
        if ok != "t": bad(rule, "db", msg)

# ---------------------------------------------------------------- self-test
PLANTS = {
    "apps/api/shasmi/adapters/identity/supabase_jwt.py": ("""
        import jwt
        def bad1(t, k): return jwt.decode(t, k, algorithms=["RS256", "HS256"], audience="authenticated", issuer=ISS)
        def bad2(t, k): return jwt.decode(t, k, algorithms=jwt.get_unverified_header(t)["alg"])
        def bad3(t, k): return jwt.decode(t, k, algorithms=["ES256"], issuer=ISS, options={"verify_aud": False})
        """, {"AU-01"}),
    "apps/api/shasmi/auth/bff.py": ("""
        KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
        def login(resp):
            resp.set_cookie("__Host-pkce", v, httponly=True, secure=True, samesite="strict", max_age=600)
            resp.set_cookie("sid", s, httponly=True, secure=True, samesite="strict")
            resp.set_cookie("__Host-sid", s, httponly=False, secure=True, samesite="lax", domain=".shasmi.app")
        def invite_match(user, inv): return user.email == inv.email
        """, {"AU-02", "AU-03", "AU-04", "AU-06"}),
    "apps/api/shasmi/db/tenant.py": ("""
        def set_org(conn, request):
            org = request.headers["X-Org-Id"]
            conn.execute("select set_config('app.org_id', %s, true)", [org])
        """, {"AU-05"}),
    "apps/api/shasmi/adapters/identity/offline/grace.py": ("""
        import time
        def ok(last): return time.time() - last < 14*86400
        """, {"AU-07"}),
    "apps/web/src/auth.ts": ("import { createClient } from '@supabase/supabase-js'\n", {"AU-08"}),
    "supabase/config.toml": ("""
        [auth]
        jwt_expiry = 3600
        enable_refresh_token_rotation = true
        additional_redirect_urls = ["https://*.shasmi.app/**"]
        [auth.email]
        enable_confirmations = false
        """, {"AU-10"}),
    "deploy/uae/gotrue.env": ("GOTRUE_MAILER_AUTOCONFIRM=true\nGOTRUE_SECURITY_REFRESH_TOKEN_ROTATION_ENABLED=true\n", {"AU-11"}),
}
GOOD = {
    "apps/api/shasmi/adapters/identity/verify.py": """
        import jwt
        def ok(t, k): return jwt.decode(t, k, algorithms=ALLOWED_ALGS, audience="authenticated", issuer=settings.jwt_issuer, leeway=30)
        """,
    "apps/api/shasmi/auth/cookies.py": """
        def set(resp):
            resp.set_cookie("__Host-sid", s, httponly=True, secure=True, samesite="lax", path="/")
            resp.set_cookie("__Host-pkce", v, httponly=True, secure=True, samesite="lax", max_age=600)
        """,
    "apps/api/shasmi/db/tenant_ok.py": """
        def set_org(conn, request, actor):
            org = request.path_params["org_id"]
            assert_member(actor, org)
            conn.execute("select set_config('app.org_id', %s, true)", [org])
        """,
}

def selftest():
    global FAILS
    ok = True
    with tempfile.TemporaryDirectory() as d:
        for rel, body in GOOD.items():
            p = pathlib.Path(d, rel); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(textwrap.dedent(body))
        FAILS = []; static(d)
        print(f"clean tree: {len(FAILS)} findings" + ("" if not FAILS else "  <-- false positives: " + "; ".join(FAILS)))
        ok &= not FAILS
        for rel, (body, rules) in PLANTS.items():
            p = pathlib.Path(d, rel); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(textwrap.dedent(body))
            FAILS = []; static(d)
            hit = {f.split()[0] for f in FAILS if rel in f}
            miss = rules - hit
            print(f"plant {rel}: expected {sorted(rules)} caught {sorted(hit)} findings={sum(rel in f for f in FAILS)}" + (f"  MISSED {sorted(miss)}" if miss else ""))
            ok &= not miss
            p.unlink()
    FAILS = [] if ok else ["selftest failed"]

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "selftest"
    {"static": lambda: static(sys.argv[2]), "db": lambda: db(sys.argv[2]), "selftest": selftest}[mode]()
    for f in FAILS: print("FAIL", f)
    print("auth_gate:", "OK" if not FAILS else f"{len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)
