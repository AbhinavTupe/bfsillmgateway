"""Postgres/Redis integration tests for provider resilience and audit metadata."""

import asyncio
import csv
import io
import json
from uuid import uuid4

import pytest

from app.config import get_settings
from app.providers.mock import set_mock_settings

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def fast_resilience_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROVIDER_BACKOFF_BASE_SECONDS", "0")
    monkeypatch.setenv("PROVIDER_BREAKER_FAILURE_THRESHOLD", "3")
    monkeypatch.setenv("PROVIDER_BREAKER_COOLDOWN_SECONDS", "0.2")
    get_settings.cache_clear()
    for provider in ("mock-cloud", "mock-local"):
        set_mock_settings(
            provider=provider,
            latency_ms=0,
            error_rate=0,
            down=False,
            fail_count=0,
            fail_always=False,
            stream_fail_before_first_chunk=False,
            stream_fail_after_chunks=0,
            stream_first_chunk_delay_ms=0,
            stream_chunk_delay_ms=0,
        )
    yield
    for provider in ("mock-cloud", "mock-local"):
        set_mock_settings(
            provider=provider,
            latency_ms=0,
            error_rate=0,
            down=False,
            fail_count=0,
            fail_always=False,
            stream_fail_before_first_chunk=False,
            stream_fail_after_chunks=0,
            stream_first_chunk_delay_ms=0,
            stream_chunk_delay_ms=0,
        )
    get_settings.cache_clear()


async def _create_team_and_key(client, admin_token: str) -> tuple[str, str]:
    team_response = await client.post(
        "/admin/teams",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"name": f"resilience-{uuid4()}", "rpm": 60, "burst": 120},
    )
    assert team_response.status_code == 201
    team_id = team_response.json()["id"]
    key_response = await client.post(
        f"/admin/teams/{team_id}/keys",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert key_response.status_code == 201
    return team_id, key_response.json()["key"]


async def _audit_rows(client, admin_token: str, team_id: str) -> list[dict]:
    for _ in range(50):
        response = await client.get(
            "/admin/audit",
            headers={"Authorization": f"Bearer {admin_token}"},
            params={"team_id": team_id},
        )
        assert response.status_code == 200
        rows = response.json()["data"]
        if rows:
            return rows
        await asyncio.sleep(0.1)
    raise AssertionError("Audit event was not flushed")


async def test_real_chat_retry_persists_attempt_metadata_without_prompt(
    client, admin_token: str
) -> None:
    team_id, key = await _create_team_and_key(client, admin_token)
    private_marker = "integration-private-prompt-marker"
    set_mock_settings(provider="mock-cloud", fail_count=1, fail_always=False)
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": private_marker}],
        },
    )

    assert response.status_code == 200
    assert response.headers["X-Gateway-Provider"] == "mock-cloud"
    assert response.headers["X-Gateway-Attempts"] == "2"
    rows = await _audit_rows(client, admin_token, team_id)
    row = next(item for item in rows if item["status_code"] == 200)
    assert row["attempts"] == 2
    assert row["providers_tried"] == ["mock-cloud"]
    assert private_marker not in repr(rows)


async def test_standard_failover_audit_rows_and_csv_are_metadata_only(
    client, admin_token: str
) -> None:
    first_team_id, first_key = await _create_team_and_key(client, admin_token)
    first_marker = "audit-private-retry-prompt"
    set_mock_settings(provider="mock-cloud", fail_count=1, fail_always=False)
    first_response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {first_key}"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": first_marker}],
        },
    )

    assert first_response.status_code == 200
    first_rows = await _audit_rows(client, admin_token, first_team_id)
    first_row = next(item for item in first_rows if item["status_code"] == 200)
    assert first_row["attempts"] == 2
    assert first_row["providers_tried"] == ["mock-cloud"]
    assert first_row["provider"] == "mock-cloud"
    assert first_row["error_code"] is None

    second_team_id, second_key = await _create_team_and_key(client, admin_token)
    second_marker = "audit-private-failover-prompt"
    set_mock_settings(provider="mock-cloud", fail_always=True)
    second_response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {second_key}"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": second_marker}],
        },
    )

    assert second_response.status_code == 200
    assert second_response.headers["X-Gateway-Provider"] == "mock-local"
    second_rows = await _audit_rows(client, admin_token, second_team_id)
    second_row = next(item for item in second_rows if item["status_code"] == 200)
    assert second_row["attempts"] == 3
    assert second_row["providers_tried"] == ["mock-cloud", "mock-local"]
    assert second_row["provider"] == "mock-local"
    assert second_row["status_code"] == 200
    assert second_row["error_code"] is None

    for team_id, marker, attempts, providers, final_provider in (
        (first_team_id, first_marker, 2, ["mock-cloud"], "mock-cloud"),
        (
            second_team_id,
            second_marker,
            3,
            ["mock-cloud", "mock-local"],
            "mock-local",
        ),
    ):
        exported = await client.get(
            "/admin/audit/export.csv",
            headers={"Authorization": f"Bearer {admin_token}"},
            params={"team_id": team_id},
        )
        assert exported.status_code == 200
        assert marker not in exported.text
        csv_rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert len(csv_rows) == 1
        assert int(csv_rows[0]["attempts"]) == attempts
        assert json.loads(csv_rows[0]["providers_tried"]) == providers
        assert csv_rows[0]["provider"] == final_provider
        assert csv_rows[0]["status_code"] == "200"
        assert csv_rows[0]["error_code"] == ""


async def test_sensitive_failure_is_audited_without_cloud_fallback(
    client, admin_token: str
) -> None:
    team_id, key = await _create_team_and_key(client, admin_token)
    private_marker = "sensitive-private-prompt-marker"
    set_mock_settings(provider="mock-local", fail_always=True)
    response = await client.post(
        "/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {key}",
            "x-gateway-sensitivity": "sensitive",
        },
        json={
            "model": "default",
            "messages": [{"role": "user", "content": private_marker}],
        },
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_error"
    assert private_marker not in response.text
    rows = await _audit_rows(client, admin_token, team_id)
    row = next(item for item in rows if item["error_code"] == "upstream_error")
    assert row["attempts"] == 2
    assert row["providers_tried"] == ["mock-local"]
    assert row["provider"] == "mock-local"
    assert private_marker not in repr(rows)


async def test_breaker_opens_skips_provider_then_recovers_after_cooldown(
    client, admin_token: str
) -> None:
    team_id, key = await _create_team_and_key(client, admin_token)
    set_mock_settings(provider="mock-local", fail_always=True)
    headers = {
        "Authorization": f"Bearer {key}",
        "x-gateway-sensitivity": "sensitive",
    }
    payload = {"model": "default", "messages": [{"role": "user", "content": "hello"}]}

    first = await client.post("/v1/chat/completions", headers=headers, json=payload)
    second = await client.post("/v1/chat/completions", headers=headers, json=payload)
    fast_fail = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert first.status_code == 502
    assert second.status_code == 502
    assert fast_fail.status_code == 503
    assert fast_fail.json()["error"]["code"] == "no_eligible_provider"

    set_mock_settings(provider="mock-local", fail_always=False, fail_count=0)
    await asyncio.sleep(0.21)
    recovered = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert recovered.status_code == 200
    assert recovered.headers["X-Gateway-Provider"] == "mock-local"
    rows = await _audit_rows(client, admin_token, team_id)
    codes = {row["error_code"] for row in rows}
    assert {"upstream_error", "no_eligible_provider", None} <= codes


async def test_real_stream_interruption_and_sensitive_stream_audit_are_metadata_only(
    client, admin_token: str
) -> None:
    team_id, key = await _create_team_and_key(client, admin_token)
    private_marker = "stream-private-audit-marker"
    set_mock_settings(provider="mock-cloud", stream_fail_after_chunks=1)
    interrupted = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": private_marker}],
            "stream": True,
        },
    )

    assert interrupted.status_code == 200
    assert interrupted.headers["content-type"].startswith("text/event-stream")
    assert interrupted.headers["X-Gateway-Provider"] == "mock-cloud"
    assert '"code":"upstream_error"' in interrupted.text
    assert interrupted.text.rstrip().endswith("data: [DONE]")

    rows = await _audit_rows(client, admin_token, team_id)
    interrupted_row = next(
        row for row in rows if row["streamed"] and row["error_code"] == "stream_interrupted"
    )
    assert interrupted_row["provider"] == "mock-cloud"
    assert interrupted_row["status_code"] == 200
    assert private_marker not in repr(rows)

    raw_pan = "ABCPH1234D"
    sensitive = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": f"PAN {raw_pan}"}],
            "stream": True,
        },
    )
    assert sensitive.status_code == 200
    assert sensitive.headers["X-Gateway-Provider"] == "mock-local"
    assert raw_pan not in sensitive.text

    sensitive_rows = []
    for _ in range(50):
        sensitive_rows = await _audit_rows(client, admin_token, team_id)
        if any(row["streamed"] and row["provider"] == "mock-local" for row in sensitive_rows):
            break
        await asyncio.sleep(0.1)
    sensitive_row = next(
        row
        for row in sensitive_rows
        if row["streamed"] and row["provider"] == "mock-local"
    )
    assert sensitive_row["sensitivity"] == "SENSITIVE"
    assert raw_pan not in repr(sensitive_rows)
