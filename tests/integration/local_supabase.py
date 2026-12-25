"""The local Supabase stack (`supabase start`, config in supabase/config.jsonc) for CLOUD adapter tests.

Tests that need it skip unless the Supabase CLI answers `supabase status` with a running stack. Keys
come from that answer each run (the local stack's own demo keys), never from the repo.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from shasmi.adapters.cloud.storage import S3Storage, make_s3_client

ROOT = Path(__file__).resolve().parents[2]
BUCKET = "shasmi"  # created by `supabase start` from supabase/config.jsonc


@dataclass(frozen=True)
class Local:
    """What the local stack reports."""

    api_url: str
    publishable_key: str
    s3_url: str
    s3_key_id: str
    s3_secret: str
    s3_region: str
    mailpit_url: str
    smtp_port: int

    def storage(self) -> S3Storage:
        """S3Storage on the local bucket."""
        client = make_s3_client(region=self.s3_region, endpoint=self.s3_url, access_key_id=self.s3_key_id,
                                secret_access_key=self.s3_secret)  # fmt: skip
        return S3Storage(client, BUCKET)


def local_supabase() -> Local:
    """The running local stack, or skip."""
    cli = shutil.which("supabase")
    if cli is None:
        pytest.skip("Supabase CLI not installed (local stack tests)")
    out = subprocess.run(
        [cli, "status", "-o", "json"], check=False, cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    start = out.stdout.find("{")
    if out.returncode != 0 or start < 0:
        pytest.skip("local Supabase stack is not running (supabase start)")
    s, _ = json.JSONDecoder().raw_decode(out.stdout[start:])
    return Local(
        api_url=s["API_URL"], publishable_key=s["PUBLISHABLE_KEY"], s3_url=s["STORAGE_S3_URL"],
        s3_key_id=s["S3_PROTOCOL_ACCESS_KEY_ID"], s3_secret=s["S3_PROTOCOL_ACCESS_KEY_SECRET"],
        s3_region=s["S3_PROTOCOL_REGION"], mailpit_url=s["MAILPIT_URL"],
        smtp_port=int(os.environ.get("SHASMI_LOCAL_SMTP_PORT", "54325")),
    )  # fmt: skip
