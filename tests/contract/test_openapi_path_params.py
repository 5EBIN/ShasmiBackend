"""Every {var} in a path is declared as an `in: path` parameter on each of its operations (OpenAPI 3.1
section 4.8.9.1: path template variables must have a matching path parameter, or generated clients break)."""

import re

from shasmi.api.app import create_app

METHODS = {"get", "post", "put", "patch", "delete"}


def test_path_variables_are_declared() -> None:
    spec = create_app().openapi()
    missing = []
    for path, item in spec["paths"].items():
        wanted = set(re.findall(r"\{([^}]+)\}", path))
        for method, op in item.items():
            if method not in METHODS:
                continue
            params = item.get("parameters", []) + op.get("parameters", [])
            have = {p["name"] for p in params if p.get("in") == "path" and p.get("required")}
            if wanted - have:
                missing.append(f"{method.upper()} {path}: {sorted(wanted - have)}")
    assert not missing, "\n".join(missing)
