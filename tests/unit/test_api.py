from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from shasmi.api.app import create_app
from shasmi.api.types import Amount, Rate, StrictModel


class Line(StrictModel):
    rate: Rate
    total: Amount


def test_numbers_travel_as_strings() -> None:
    line = Line(rate="12.5", total="100.0000")
    assert line.rate == Decimal("12.5")
    assert line.model_dump(mode="json") == {"rate": "12.5", "total": "100.0000"}
    schema = Line.model_json_schema()["properties"]["rate"]
    assert schema["type"] == "string" and schema["x-scale"] == 8


@pytest.mark.parametrize("bad", [12.5, 12, True, "1e400", "-1"])
def test_wire_rejects_numbers_and_out_of_range(bad: object) -> None:
    with pytest.raises(ValidationError):
        Line(rate=bad, total="1")  # type: ignore[arg-type]


def test_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        Line(rate="1", total="1", note="x")  # type: ignore[call-arg]


def test_health_and_problem_json() -> None:
    client = TestClient(create_app())
    ok = client.get("/health")
    assert ok.status_code == 200 and ok.json()["status"] == "ok"
    assert ok.headers["x-request-id"]
    missing = client.get("/v1/nope")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    body = missing.json()
    assert body["type"] == "https://shasmi.app/errors/not-found" and body["instance"]


def test_openapi_contract() -> None:
    spec = create_app().openapi()
    op = spec["paths"]["/health"]["get"]
    assert op["operationId"] == "ops_health"
    assert "application/problem+json" in op["responses"]["default"]["content"]
