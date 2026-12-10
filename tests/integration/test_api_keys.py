"""Postgres integration tests for team isolation and API-key lifecycle."""

import hashlib
import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import inspect

from app.db.models import ApiKey
from app.db.session import async_session, engine
from app.repositories import api_keys

pytestmark = pytest.mark.integration


async def _create_team(client, admin_token: str, suffix: str) -> dict:
    response = await client.post(
        "/admin/teams",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"name": f"{suffix}-{uuid4()}", "rpm": 60, "burst": 120},
    )
    assert response.status_code == 201
    return response.json()


async def _create_key(client, admin_token: str, team_id: str) -> dict:
    response = await client.post(
        f"/admin/teams/{team_id}/keys",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 201
    return response.json()


async def test_key_creation_chat_authentication_and_revocation(client, admin_token, caplog):
    team = await _create_team(client, admin_token, "lifecycle")

    with caplog.at_level(logging.INFO):
        created_key = await _create_key(client, admin_token, team["id"])
        key_value = created_key["key"]

        chat = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key_value}"},
            json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
        )

    assert chat.status_code == 200
    assert chat.json()["choices"][0]["message"]["content"] == "Mock response: hello"
    assert key_value not in caplog.text
    assert admin_token not in caplog.text

    async with async_session() as session:
        stored_key = await session.get(ApiKey, UUID(created_key["id"]))
        assert stored_key is not None
        assert stored_key.key_hash == hashlib.sha256(key_value.encode("utf-8")).hexdigest()
        assert stored_key.prefix == created_key["prefix"]
        assert "key" not in ApiKey.__table__.columns
        assert key_value not in repr(stored_key)

    revoked = await client.delete(
        f"/admin/keys/{created_key['id']}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert revoked.status_code == 204

    unauthorized = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key_value}"},
        json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"] == {
        "message": "Invalid or missing API key",
        "type": "invalid_api_key",
        "code": "invalid_api_key",
        "request_id": unauthorized.headers["X-Request-ID"],
    }


async def test_missing_and_wrong_keys_return_openai_style_401(client):
    for headers in ({}, {"Authorization": "Bearer not-a-gateway-key"}):
        response = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert response.status_code == 401
        assert response.json()["error"]["type"] == "invalid_api_key"
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


async def test_admin_and_team_credentials_are_not_interchangeable(
    client, admin_token
):
    team = await _create_team(client, admin_token, "cross-auth")
    key = await _create_key(client, admin_token, team["id"])

    admin_attempt = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
    )
    team_attempt = await client.post(
        "/admin/teams",
        headers={"Authorization": f"Bearer {key['key']}"},
        json={"name": f"must-not-create-{uuid4()}", "rpm": 1, "burst": 1},
    )

    assert admin_attempt.status_code == 401
    assert admin_attempt.json()["error"]["type"] == "invalid_api_key"
    assert team_attempt.status_code == 401
    assert team_attempt.json()["error"]["type"] == "invalid_admin_token"


async def test_team_key_cannot_revoke_or_see_another_teams_key(
    client, admin_token
):
    team_a = await _create_team(client, admin_token, "tenant-a")
    team_b = await _create_team(client, admin_token, "tenant-b")
    key_a = await _create_key(client, admin_token, team_a["id"])
    key_b = await _create_key(client, admin_token, team_b["id"])

    revoke_attempt = await client.delete(
        f"/admin/keys/{key_b['id']}",
        headers={"Authorization": f"Bearer {key_a['key']}"},
    )
    assert revoke_attempt.status_code == 401

    async with async_session() as session:
        assert (
            await api_keys.get_for_team(
                session,
                key_id=UUID(key_b["id"]),
                team_id=UUID(team_a["id"]),
            )
        ) is None
        assert (
            await api_keys.revoke_for_team(
                session,
                key_id=UUID(key_b["id"]),
                team_id=UUID(team_a["id"]),
                revoked_at=datetime.now(UTC),
            )
        ) is None
        stored_b_key = await api_keys.get_by_id(session, UUID(key_b["id"]))
        assert stored_b_key is not None
        assert stored_b_key.revoked_at is None

async def test_migration_indexes_are_present():
    async with engine.connect() as connection:
        indexes = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_indexes("api_keys")
        )
        audit_indexes = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_indexes("audit_events")
        )
        audit_columns = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_columns("audit_events")
        )
        constraints = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_unique_constraints(
                "api_keys"
            )
        )
        revision_result = await connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        )
        current_revision = revision_result.scalar_one()

    index_names = {index["name"] for index in indexes}
    constraint_names = {constraint["name"] for constraint in constraints}
    assert {"ix_api_keys_team_id", "ix_api_keys_prefix"} <= index_names
    assert "uq_api_keys_key_hash" in constraint_names
    assert {
        "ix_audit_events_created_at",
        "ix_audit_events_team_created_at",
    } <= {index["name"] for index in audit_indexes}
    assert {
        "id",
        "created_at",
        "request_id",
        "team_id",
        "key_prefix",
        "model_alias",
        "provider",
        "sensitivity",
        "redaction_count",
        "redaction_types",
        "status_code",
        "error_code",
        "latency_ms",
        "prompt_tokens",
        "completion_tokens",
        "streamed",
        "cost_usd",
        "injection_action",
        "injection_rule_ids",
        "attempts",
        "providers_tried",
    } == {column["name"] for column in audit_columns}
    assert current_revision == "20261210_0005"
    await engine.dispose()
