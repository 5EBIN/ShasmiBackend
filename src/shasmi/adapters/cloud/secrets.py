"""Secrets from the environment (SecretsPort).

On AWS the ECS task definition injects Secrets Manager or Parameter Store values as environment
variables; with Docker or Kubernetes secrets the value is a mounted file named by NAME_FILE (the
convention of the official postgres image). A secret is read when asked for, so a rotation that
restarts the task needs no code change. Missing secrets are an INTERNAL error naming only the secret.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["EnvSecrets"]


class EnvSecrets:
    """NAME from the environment, or the contents of the file at NAME_FILE (one trailing newline dropped)."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = env if env is not None else os.environ

    def get(self, name: str) -> str:
        """Return a secret value by name."""
        value = self.find(name)
        if value is None:
            raise ShasmiError(ProblemType.INTERNAL, "Missing secret", f"{name} is not set")
        return value

    def find(self, name: str) -> str | None:
        """The secret, or None when neither NAME nor NAME_FILE is set."""
        if path := self._env.get(f"{name}_FILE"):
            return Path(path).read_text(encoding="utf-8").removesuffix("\n")
        value = self._env.get(name)
        return value if value else None
