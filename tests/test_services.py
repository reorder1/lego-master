"""Unit tests for lego-master database, verification, IGN updates, reverts, and rewards."""

from __future__ import annotations

import pytest
import pytest_asyncio

from aiohttp.test_utils import TestClient, TestServer

from bot.services import (
    LegoMasterService,
    group_rewards_by_event,
    parse_code_list,
    parse_rewards_csv,
    parse_users_csv,
)
from config import Settings
from db import Database
from web.server import create_web_app


@pytest_asyncio.fixture
async def ctx(tmp_path):
    settings = Settings(
        sqlite_path=str(tmp_path / "test.db"),
        admin_username="admin",
        admin_password="secret",
    )
    db = Database(settings)
    await db.connect()
    service = LegoMasterService(db)
    try:
        yield settings, db, service
    finally:
        await db.close()


def test_parse_users_csv_and_codes():
    raw = "CID,IGN\ncid-1,Alice\nCID-2,Bob Builder\nbadline\n"
    rows, errors = parse_users_csv(raw)
    assert rows == [("CID-1", "Alice"), ("CID-2", "Bob Builder")]
    assert len(errors) == 1

    codes = parse_code_list("AAA-1, BBB-2\nCCC-3; AAA-1")
    assert codes == ["AAA-1", "BBB-2", "CCC-3"]


def test_parse_rewards_csv_multi_code():
    raw = (
        "CID,Event,Code\n"
        "cid-1,Launch Event,CODE-1;CODE-2\n"
        "CID-1,Launch Event,CODE-3\n"
        "CID-2,Bonus,CODE-4\n"
    )
    rows, errors = parse_rewards_csv(raw)
    assert not errors
    assert rows == [
        ("CID-1", "Launch Event", "CODE-1"),
        ("CID-1", "Launch Event", "CODE-2"),
        ("CID-1", "Launch Event", "CODE-3"),
        ("CID-2", "Bonus", "CODE-4"),
    ]


@pytest.mark.asyncio
async def test_one_time_claim_update_ign_and_revert(ctx):
    _, db, service = ctx
    await service.upsert_user("cid-100", "InitialName", actor="test-admin")
    await service.upsert_user("cid-200", "OtherUser", actor="test-admin")

    # Unknown CID rejected
    res = await service.claim_cid("UNKNOWN", discord_id=111, discord_tag="alice#0001")
    assert not res.ok
    assert res.reason == "cid_not_found"

    # First valid claim succeeds
    res = await service.claim_cid("CID-100", discord_id=111, discord_tag="alice#0001")
    assert res.ok
    assert res.user is not None
    assert res.user["ign"] == "InitialName"

    # Another Discord user cannot claim the same CID
    res = await service.claim_cid("cid-100", discord_id=222, discord_tag="bob#0002")
    assert not res.ok
    assert res.reason == "cid_already_claimed"

    # Same Discord user cannot claim a second CID
    res = await service.claim_cid("CID-200", discord_id=111, discord_tag="alice#0001")
    assert not res.ok
    assert res.reason == "discord_already_linked"

    # User can update their IGN
    ign_res = await service.update_ign_for_discord(111, "  New   BrickName  ", actor="alice#0001")
    assert ign_res.ok
    assert ign_res.user is not None
    assert ign_res.user["ign"] == "New BrickName"

    # Admin manually reverts link -> CID can be claimed again
    rev = await service.revert_cid_link("cid-100", actor="admin")
    assert rev.ok
    reclaim = await service.claim_cid("CID-100", discord_id=222, discord_tag="bob#0002")
    assert reclaim.ok
    assert reclaim.user is not None
    assert reclaim.user["discord_id"] == 222

    # Verify audit log captured all events
    logs = await db.list_audit_logs(limit=20)
    actions = {l["action"] for l in logs}
    assert {"user_created", "cid_claimed", "ign_updated", "cid_reverted"}.issubset(actions)


@pytest.mark.asyncio
async def test_multi_code_rewards_and_claim_flow(ctx):
    _, db, service = ctx
    await service.upsert_user("CID-10", "Builder10", actor="admin")
    await service.claim_cid("CID-10", discord_id=999, discord_tag="builder10")

    # Add multiple codes for the same event + one for another event
    await service.add_rewards("CID-10", "Winter Event", ["W1", "W2"], created_by="admin")
    await service.add_rewards("CID-10", "Referral Bonus", ["R1"], created_by="admin")

    user, pending = await service.get_pending_rewards_for_discord(999)
    assert user is not None
    assert len(pending) == 3

    grouped = group_rewards_by_event(pending)
    assert [r["code"] for r in grouped["Winter Event"]] == ["W1", "W2"]
    assert [r["code"] for r in grouped["Referral Bonus"]] == ["R1"]

    # Mark delivered / claimed
    await service.mark_rewards_delivered(pending, actor="builder10", target_cid="CID-10")
    _, pending_after = await service.get_pending_rewards_for_discord(999)
    assert pending_after == []

    stats = await db.get_stats()
    assert stats["pending_rewards"] == 0
    assert stats["claimed_rewards"] == 3


@pytest.mark.asyncio
async def test_web_admin_auth_and_api(ctx):
    settings, _, service = ctx
    app = create_web_app(settings=settings, db=service.db, service=service, bot=None)
    async with TestClient(TestServer(app)) as client:
        # /health is public
        resp = await client.get("/health")
        assert resp.status == 200
        health = await resp.json()
        assert health["status"] == "ok"
        assert health["database"] == "sqlite"

        # Protected endpoints require Basic Auth
        resp = await client.get("/api/stats")
        assert resp.status == 401

        import aiohttp

        auth = aiohttp.BasicAuth("admin", "secret")
        resp = await client.post(
            "/api/users/bulk",
            json={"csv": "CID,IGN\nCID-50,LegoFan\nCID-51,BrickPro"},
            auth=auth,
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["summary"]["created"] == 2

        resp = await client.post(
            "/api/rewards",
            json={"cid": "CID-50", "event": "Contest", "codes": "C1, C2"},
            auth=auth,
        )
        assert resp.status == 200
        r_data = await resp.json()
        assert len(r_data["created"]) == 2

        # Claim + revert via web API
        await service.claim_cid("CID-50", discord_id=555, discord_tag="fan50")
        resp = await client.post("/api/users/CID-50/revert", auth=auth)
        assert resp.status == 200
        rev_data = await resp.json()
        assert rev_data["user"]["discord_id"] is None


@pytest.mark.asyncio
async def test_preview_and_rename_ign_during_claim(ctx):
    _, db, service = ctx
    await service.upsert_user("CID-77", "WrongOldIGN", actor="admin")

    # Preview validates eligibility without linking
    preview = await service.preview_cid_claim("cid-77", discord_id=777)
    assert preview.ok
    assert preview.user is not None
    assert preview.user["ign"] == "WrongOldIGN"
    assert preview.user["discord_id"] is None
    assert await db.get_user_by_discord_id(777) is None

    # Empty IGN during linking is rejected and does not link
    bad = await service.claim_cid("CID-77", discord_id=777, discord_tag="user77", new_ign_raw="   ")
    assert not bad.ok
    assert bad.reason == "invalid_ign"
    assert await db.get_user_by_discord_id(777) is None

    # Claim with exact IGN records the renamed IGN and links atomically
    res = await service.claim_cid(
        "CID-77", discord_id=777, discord_tag="user77", new_ign_raw="  Exact_LegoIGN  "
    )
    assert res.ok
    assert res.user is not None
    assert res.user["ign"] == "Exact_LegoIGN"
    assert res.user["discord_id"] == 777

    logs = await db.list_audit_logs(limit=10)
    actions = {l["action"] for l in logs}
    assert {"cid_claimed", "ign_updated"}.issubset(actions)


@pytest.mark.asyncio
async def test_only_previous_linker_can_unlink_no_overwrite(ctx):
    _, db, service = ctx
    await service.upsert_user("CID-88", "OwnerIGN", actor="admin")

    # Owner links CID-88
    res = await service.claim_cid("CID-88", discord_id=888, discord_tag="owner88")
    assert res.ok

    # Atomic DB layer refuses to overwrite an already-linked CID
    overwrote = await db.link_discord_user("CID-88", discord_id=999, discord_tag="intruder99")
    assert not overwrote
    current = await db.get_user_by_cid("CID-88")
    assert current is not None
    assert current["discord_id"] == 888

    # Another user cannot unlink CID-88
    denied = await service.unlink_own_cid(discord_id=999, actor="intruder99", cid_raw="CID-88")
    assert not denied.ok
    assert denied.reason == "not_owner"
    still_linked = await db.get_user_by_cid("CID-88")
    assert still_linked is not None
    assert still_linked["discord_id"] == 888

    # Another user cannot claim/overwrite CID-88
    claim_denied = await service.claim_cid("CID-88", discord_id=999, discord_tag="intruder99")
    assert not claim_denied.ok
    assert claim_denied.reason == "cid_already_claimed"

    # Previous linker (888) CAN unlink their own CID
    ok = await service.unlink_own_cid(discord_id=888, actor="owner88", cid_raw="CID-88")
    assert ok.ok
    assert ok.user is not None
    assert ok.user["discord_id"] is None

    logs = await db.list_audit_logs(limit=10)
    assert any(l["action"] == "cid_unlinked_by_owner" for l in logs)


