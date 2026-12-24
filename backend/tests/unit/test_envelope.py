import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from shasmi.platform.envelope import Command


def _cmd(**kw: object) -> Command:
    base: dict[str, object] = dict(
        type="boq.line.update",
        version=1,
        client_command_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        issued_at=datetime.now(UTC),
        payload={},
    )
    base.update(kw)
    return Command(**base)  # type: ignore[arg-type]


def test_command_ok() -> None:
    assert _cmd().type == "boq.line.update"


@pytest.mark.parametrize("bad", ["Boq.Line", "boq", "boq..x", "boq.line;drop"])
def test_command_type_pattern(bad: str) -> None:
    with pytest.raises(ValidationError):
        _cmd(type=bad)


def test_command_frozen() -> None:
    with pytest.raises(ValidationError):
        _cmd().version = 2  # type: ignore[misc]
