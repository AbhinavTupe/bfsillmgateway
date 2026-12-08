"""Postgres and Redis integration tests for team limits and usage administration."""

from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


async def test_admin_limits_usage_validation_and_auth(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    team_response = await client.post(
        "/admin/teams",
        headers=headers,
        json={"name": f"limits-{uuid4()}", "rpm": 20, "burst": 30},
    )
    assert team_response.status_code == 201
    team_id = team_response.json()["id"]

    updated = await client.put(
        f"/admin/teams/{team_id}/limits",
        headers=headers,
        json={"rpm": 12, "burst": 8, "monthly_budget_usd": "1.25"},
    )
    assert updated.status_code == 200
    assert updated.json()["rpm"] == 12
    assert updated.json()["burst"] == 8
    assert updated.json()["monthly_budget_usd"] == 1.25

    usage = await client.get(f"/admin/teams/{team_id}/usage", headers=headers)
    assert usage.status_code == 200
    assert usage.json()["spend_usd"] == 0
    assert usage.json()["remaining_budget_usd"] == 1.25
    assert usage.json()["bucket_level"] == 8

    invalid = await client.put(
        f"/admin/teams/{team_id}/limits",
        headers=headers,
        json={"rpm": 0, "burst": 8, "monthly_budget_usd": -1},
    )
    assert invalid.status_code == 422

    unknown_id = str(uuid4())
    assert (
        await client.put(
            f"/admin/teams/{unknown_id}/limits",
            headers=headers,
            json={"rpm": 1, "burst": 1, "monthly_budget_usd": None},
        )
    ).status_code == 404
    assert (
        await client.get(f"/admin/teams/{unknown_id}/usage", headers=headers)
    ).status_code == 404
    unauthorized_update = await client.put(
        f"/admin/teams/{team_id}/limits",
        json={"rpm": 4, "burst": 4, "monthly_budget_usd": None},
    )
    assert unauthorized_update.status_code == 401
    assert (await client.get(f"/admin/teams/{team_id}/usage")).status_code == 401
