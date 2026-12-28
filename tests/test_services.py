"""Unit tests for lego-master database, verification, IGN updates, reverts, and rewards."""

from __future__ import annotations

import aiohttp
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from bot.services import (
    LegoMasterService,
    group_rewards_by_event,
    is_valid_cid,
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


def test_cid_format_validation():
    assert is_valid_cid("1234567890")
    assert is_valid_cid("0000000001")
    assert is_valid_cid(" 4298118914 ")
    assert not is_valid_cid("CID-1001")
    assert not is_valid_cid("123456789")       # 9 digits
    assert not is_valid_cid("12345678901")     # 11 digits
    assert not is_valid_cid("12345abcde")      # letters
    assert not is_valid_cid("")


def test_parse_users_csv_and_codes():
    raw = (
        "CID,IGN\n"
        "1000000001,Alice\n"
        "1000000002,Bob Builder\n"
        "AliceWrongOrder,1000000003\n"
        "12345,TooShort\n"
        "badline\n"
    )
    rows, errors = parse_users_csv(raw)
    assert rows == [("1000000001", "Alice"), ("1000000002", "Bob Builder")]
    assert len(errors) == 3

    codes = parse_code_list("AAA-1, BBB-2\nCCC-3; AAA-1")
    assert codes == ["AAA-1", "BBB-2", "CCC-3"]


def test_parse_rewards_csv_multi_code():
    raw = (
        "CID,Event,Code\n"
        "1000000001,Launch Event,CODE-1;CODE-2\n"
        "1000000001,Launch Event,CODE-3\n"
        "1000000002,Bonus,CODE-4\n"
        "NOTNUMBERS,Bonus,CODE-5\n"
    )
    rows, errors = parse_rewards_csv(raw)
    assert len(errors) == 1
    assert rows == [
        ("1000000001", "Launch Event", "CODE-1"),
        ("1000000001", "Launch Event", "CODE-2"),
        ("1000000001", "Launch Event", "CODE-3"),
        ("1000000002", "Bonus", "CODE-4"),
    ]


@pytest.mark.asyncio
async def test_one_time_claim_update_ign_and_revert(ctx):
    _, db, service = ctx
    await service.upsert_user("1000000100", "InitialName", actor="test-admin")
    await service.upsert_user("1000000200", "OtherUser", actor="test-admin")

    # Invalid CID format rejected
    with pytest.raises(ValueError):
        await service.upsert_user("BAD-CID", "Name", actor="test-admin")

    res_bad = await service.claim_cid("12345", discord_id=111, discord_tag="alice#0001")
    assert not res_bad.ok
    assert res_bad.reason == "invalid_cid"

    # Unknown 10-digit CID rejected
    res = await service.claim_cid("9999999999", discord_id=111, discord_tag="alice#0001")
    assert not res.ok
    assert res.reason == "cid_not_found"

    # First valid claim succeeds
    res = await service.claim_cid("1000000100", discord_id=111, discord_tag="alice#0001")
    assert res.ok
    assert res.user is not None
    assert res.user["ign"] == "InitialName"

    # Another Discord user cannot claim the same CID
    res = await service.claim_cid("1000000100", discord_id=222, discord_tag="bob#0002")
    assert not res.ok
    assert res.reason == "cid_already_claimed"

    # Same Discord user cannot claim a second CID
    res = await service.claim_cid("1000000200", discord_id=111, discord_tag="alice#0001")
    assert not res.ok
    assert res.reason == "discord_already_linked"

    # User can update their IGN
    ign_res = await service.update_ign_for_discord(111, "  New   BrickName  ", actor="alice#0001")
    assert ign_res.ok
    assert ign_res.user is not None
    assert ign_res.user["ign"] == "New BrickName"

    # Admin manually reverts link -> CID can be claimed again
    rev = await service.revert_cid_link("1000000100", actor="admin")
    assert rev.ok
    reclaim = await service.claim_cid("1000000100", discord_id=222, discord_tag="bob#0002")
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
    await service.upsert_user("1000000010", "Builder10", actor="admin")
    await service.claim_cid("1000000010", discord_id=999, discord_tag="builder10")

    # Add multiple codes for the same event + one for another event
    await service.add_rewards("1000000010", "Winter Event", ["W1", "W2"], created_by="admin")
    await service.add_rewards("1000000010", "Referral Bonus", ["R1"], created_by="admin")

    user, pending = await service.get_pending_rewards_for_discord(999)
    assert user is not None
    assert len(pending) == 3

    grouped = group_rewards_by_event(pending)
    assert [r["code"] for r in grouped["Winter Event"]] == ["W1", "W2"]
    assert [r["code"] for r in grouped["Referral Bonus"]] == ["R1"]

    # Mark delivered / claimed
    await service.mark_rewards_delivered(pending, actor="builder10", target_cid="1000000010")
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
        # /health, /terms, and /privacy are public
        resp = await client.get("/health")
        assert resp.status == 200
        health = await resp.json()
        assert health["status"] == "ok"
        assert health["database"] == "sqlite"

        resp = await client.get("/terms")
        assert resp.status == 200
        assert "Terms of Service" in await resp.text()

        resp = await client.get("/privacy")
        assert resp.status == 200
        assert "Privacy Policy" in await resp.text()

        for short_path in ("/bot", "/dm", "/discord"):
            resp = await client.get(short_path, allow_redirects=False)
            assert resp.status == 302
            assert resp.headers["Location"] == "https://discord.com/users/1585566566991396938"

        # Protected endpoints require Basic Auth
        resp = await client.get("/api/stats")
        assert resp.status == 401

        auth = aiohttp.BasicAuth("admin", "secret")
        resp = await client.post(
            "/api/users/bulk",
            json={"csv": "CID,IGN\n1000000050,LegoFan\n1000000051,BrickPro\nWrongOrder,123"},
            auth=auth,
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["summary"]["created"] == 2
        assert len(data["errors"]) == 1

        resp = await client.post(
            "/api/rewards",
            json={"cid": "1000000050", "event": "Contest", "codes": "C1, C2"},
            auth=auth,
        )
        assert resp.status == 200
        r_data = await resp.json()
        assert len(r_data["created"]) == 2

        # Claim + revert via web API
        await service.claim_cid("1000000050", discord_id=555, discord_tag="fan50")
        resp = await client.post("/api/users/1000000050/revert", auth=auth)
        assert resp.status == 200
        rev_data = await resp.json()
        assert rev_data["user"]["discord_id"] is None

        # Authenticated dashboard renders homepage, navigation, and sortable User Directory table
        headers = {"Authorization": aiohttp.encode_basic_auth("admin", "secret")}
        page = await client.get("/", headers=headers)
        assert page.status == 200
        html = await page.text()
        assert 'id="tab-home"' in html
        assert 'id="tab-users" class="tab-panel" hidden' in html
        assert "What do you want to do?" in html
        for label in (
            "Update users",
            "Distribute code rewards",
            "Redeem codes",
            "Audit",
            "Users",
            "Code Rewards",
            "Code Redeemer",
            "Audit Log",
        ):
            assert label in html
        assert 'ok: "success"' in html
        assert 'id="usersTable"' in html
        assert html.count('commandfor="usersTable" command="--sort"') == 5
        assert 'aria-sort="ascending"' in html
        assert "usersSortStatus" in html


@pytest.mark.asyncio
async def test_preview_and_rename_ign_during_claim(ctx):
    _, db, service = ctx
    await service.upsert_user("1000000077", "WrongOldIGN", actor="admin")

    # Preview validates eligibility without linking
    preview = await service.preview_cid_claim("1000000077", discord_id=777)
    assert preview.ok
    assert preview.user is not None
    assert preview.user["ign"] == "WrongOldIGN"
    assert preview.user["discord_id"] is None
    assert await db.get_user_by_discord_id(777) is None

    # Empty IGN during linking is rejected and does not link
    bad = await service.claim_cid(
        "1000000077", discord_id=777, discord_tag="user77", new_ign_raw="   "
    )
    assert not bad.ok
    assert bad.reason == "invalid_ign"
    assert await db.get_user_by_discord_id(777) is None

    # Claim with exact IGN records the renamed IGN and links atomically
    res = await service.claim_cid(
        "1000000077", discord_id=777, discord_tag="user77", new_ign_raw="  Exact_LegoIGN  "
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
    await service.upsert_user("1000000088", "OwnerIGN", actor="admin")

    # Owner links 1000000088
    res = await service.claim_cid("1000000088", discord_id=888, discord_tag="owner88")
    assert res.ok

    # Atomic DB layer refuses to overwrite an already-linked CID
    overwrote = await db.link_discord_user("1000000088", discord_id=999, discord_tag="intruder99")
    assert not overwrote
    current = await db.get_user_by_cid("1000000088")
    assert current is not None
    assert current["discord_id"] == 888

    # Another user cannot unlink 1000000088
    denied = await service.unlink_own_cid(discord_id=999, actor="intruder99", cid_raw="1000000088")
    assert not denied.ok
    assert denied.reason == "not_owner"
    still_linked = await db.get_user_by_cid("1000000088")
    assert still_linked is not None
    assert still_linked["discord_id"] == 888

    # Another user cannot claim/overwrite 1000000088
    claim_denied = await service.claim_cid("1000000088", discord_id=999, discord_tag="intruder99")
    assert not claim_denied.ok
    assert claim_denied.reason == "cid_already_claimed"

    # Previous linker (888) CAN unlink their own CID
    ok = await service.unlink_own_cid(discord_id=888, actor="owner88", cid_raw="1000000088")
    assert ok.ok
    assert ok.user is not None
    assert ok.user["discord_id"] is None

    logs = await db.list_audit_logs(limit=10)
    assert any(l["action"] == "cid_unlinked_by_owner" for l in logs)


@pytest.mark.asyncio
async def test_edit_user_ign_server_and_cid_rename(ctx):
    settings, db, service = ctx
    await service.upsert_user("1000000060", "OldName", actor="admin")
    await service.upsert_user("1000000062", "ExistingOther", actor="admin")
    await service.claim_cid("1000000060", discord_id=606, discord_tag="player60")
    await service.add_rewards("1000000060", "Test Event", ["GIFT-XYZ"], created_by="admin")
    await db.create_redemption(
        cid="1000000060",
        server_id="90001",
        code="PORTAL-1",
        status="ok",
        portal_code=0,
        message="Success",
        actor="player60",
    )

    app = create_web_app(settings=settings, db=db, service=service, bot=None)
    headers = {"Authorization": aiohttp.encode_basic_auth("admin", "secret")}

    async with TestClient(TestServer(app)) as client:
        # Requires auth
        assert (
            await client.put(
                "/api/users/1000000060",
                json={"cid": "1000000060", "ign": "NoAuth", "server_id": "90001"},
            )
        ).status == 401

        # Edit IGN and server without changing CID
        resp = await client.put(
            "/api/users/1000000060",
            headers=headers,
            json={"cid": "1000000060", "ign": "  NewName  ", "server_id": "90002003"},
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["user"]["ign"] == "NewName"
        assert body["user"]["server_id"] == "90002003"
        assert body["user"]["discord_id"] == 606

        # Validation error cases
        assert (
            await client.put(
                "/api/users/9999999999",
                headers=headers,
                json={"cid": "9999999999", "ign": "Missing", "server_id": "90001"},
            )
        ).status == 404
        assert (
            await client.put(
                "/api/users/1000000060",
                headers=headers,
                json={"cid": "BAD", "ign": "NewName", "server_id": "90001"},
            )
        ).status == 400
        assert (
            await client.put(
                "/api/users/1000000060",
                headers=headers,
                json={"cid": "1000000060", "ign": "NewName", "server_id": "12345"},
            )
        ).status == 400
        assert (
            await client.put(
                "/api/users/1000000060",
                headers=headers,
                json={"cid": "1000000062", "ign": "NewName", "server_id": "90001"},
            )
        ).status == 400

        # Rename CID on a verified user with rewards + redemptions
        resp = await client.put(
            "/api/users/1000000060",
            headers=headers,
            json={"cid": "1000000061", "ign": "RenamedHero", "server_id": "90002"},
        )
        assert resp.status == 200
        renamed = (await resp.json())["user"]
        assert renamed["cid"] == "1000000061"
        assert renamed["ign"] == "RenamedHero"
        assert renamed["server_id"] == "90002"
        assert renamed["discord_id"] == 606
        assert renamed["discord_tag"] == "player60"
        assert renamed["verified_at"] is not None

    assert await db.get_user_by_cid("1000000060") is None
    rewards = await db.get_pending_rewards_for_cid("1000000061")
    assert len(rewards) == 1
    assert rewards[0]["code"] == "GIFT-XYZ"

    redemptions = await db.list_redemptions(cid="1000000061")
    assert len(redemptions) == 1
    assert redemptions[0]["code"] == "PORTAL-1"
    assert redemptions[0]["ign"] == "RenamedHero"

    logs = await db.list_audit_logs(limit=20)
    assert any(l["action"] == "user_edited" and l["target_cid"] == "1000000061" for l in logs)


@pytest.mark.asyncio
async def test_claim_prefix_redirects_to_slash_in_guild_channel():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.cogs.rewards import RewardsCog

    fake_service = SimpleNamespace(
        get_pending_rewards_for_discord=AsyncMock(),
        get_rewards_for_discord=AsyncMock(),
    )
    fake_bot = SimpleNamespace(
        service=fake_service,
        settings=SimpleNamespace(command_prefix="!"),
    )
    cog = RewardsCog(fake_bot)  # type: ignore[arg-type]

    fake_ctx = SimpleNamespace(
        guild=object(),
        author=SimpleNamespace(id=123, mention="<@123>"),
        send=AsyncMock(),
    )

    await cog.claim_prefix.callback(cog, fake_ctx)  # type: ignore[arg-type]

    fake_service.get_pending_rewards_for_discord.assert_not_awaited()
    fake_service.get_rewards_for_discord.assert_not_awaited()
    fake_ctx.send.assert_awaited_once()
    call_args, call_kwargs = fake_ctx.send.await_args
    assert "/claim" in call_args[0]
    assert call_kwargs.get("delete_after") == 15


@pytest.mark.asyncio
async def test_claimed_rewards_query_and_non_overwrite(ctx):
    _, db, service = ctx
    await service.upsert_user("1000000020", "HistoryUser", actor="admin")
    await service.claim_cid("1000000020", discord_id=220, discord_tag="history220")

    old1 = (await service.add_rewards("1000000020", "Event A", ["OLD-1"], created_by="admin"))[0]
    old2 = (await service.add_rewards("1000000020", "Event B", ["OLD-2"], created_by="admin"))[0]
    new1 = (await service.add_rewards("1000000020", "Event C", ["NEW-1"], created_by="admin"))[0]

    await db.execute(
        "UPDATE rewards SET status = 'claimed', sent_at = ?, claimed_at = ? WHERE id = ?",
        ("2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00+00:00", old1["id"]),
    )
    await db.execute(
        "UPDATE rewards SET status = 'claimed', sent_at = ?, claimed_at = ? WHERE id = ?",
        ("2026-12-05T10:00:00+00:00", "2026-12-05T10:00:00+00:00", old2["id"]),
    )

    claimed = await db.get_claimed_rewards_for_cid("1000000020")
    assert [r["code"] for r in claimed] == ["OLD-2", "OLD-1"]

    user, pending, claimed_svc = await service.get_rewards_for_discord(220)
    assert user is not None
    assert [r["code"] for r in pending] == ["NEW-1"]
    assert [r["code"] for r in claimed_svc] == ["OLD-2", "OLD-1"]

    # Unverified user returns empty tuple lists
    assert await service.get_rewards_for_discord(999999) == (None, [], [])

    # Marking mixed IDs must only update pending rows and preserve existing claimed_at
    await db.mark_rewards_claimed([int(old1["id"]), int(new1["id"])], mark_sent=True)
    old1_after = await db.fetch_one("SELECT * FROM rewards WHERE id = ?", (old1["id"],))
    new1_after = await db.fetch_one("SELECT * FROM rewards WHERE id = ?", (new1["id"],))
    assert old1_after is not None and old1_after["claimed_at"] == "2026-12-01T10:00:00+00:00"
    assert new1_after is not None and new1_after["status"] == "claimed"


@pytest.mark.asyncio
async def test_claim_prefix_and_slash_show_past_claimed_codes(ctx):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.client import LegoMasterBot
    from bot.cogs.rewards import RewardsCog

    settings, db, service = ctx
    bot = LegoMasterBot(settings=settings, db=db, service=service)
    cog = RewardsCog(bot)

    await service.upsert_user("1000000030", "ClaimTester", actor="admin")
    await service.claim_cid("1000000030", discord_id=330, discord_tag="tester330")

    def _make_interaction():
        return SimpleNamespace(
            user=SimpleNamespace(id=330, __str__=lambda self: "tester330"),
            response=SimpleNamespace(send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    def _make_dm_ctx():
        return SimpleNamespace(
            guild=None,
            author=SimpleNamespace(id=330, mention="<@330>", __str__=lambda self: "tester330"),
            send=AsyncMock(),
        )

    # State 1: 0 pending, 0 claimed -> "No Rewards Available"
    inter_empty = _make_interaction()
    await cog.claim_slash.callback(cog, inter_empty)  # type: ignore[arg-type]
    inter_empty.response.send_message.assert_awaited_once()
    assert inter_empty.response.send_message.await_args.kwargs["embed"].title == "No Rewards Available"
    assert inter_empty.response.send_message.await_args.kwargs["ephemeral"] is True

    ctx_empty = _make_dm_ctx()
    await cog.claim_prefix.callback(cog, ctx_empty)  # type: ignore[arg-type]
    ctx_empty.send.assert_awaited_once()
    assert ctx_empty.send.await_args.kwargs["embed"].title == "No Rewards Available"

    # Seed past claimed code + new pending code for /claim
    past1 = (await service.add_rewards("1000000030", "Launch Event", ["PAST-1"], created_by="admin"))[0]
    await db.execute(
        "UPDATE rewards SET status = 'claimed', sent_at = ?, claimed_at = ? WHERE id = ?",
        ("2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00", past1["id"]),
    )
    await service.add_rewards("1000000030", "Winter Event", ["NEW-1"], created_by="admin")

    # State 2a: /claim with new pending + past claimed
    inter_both = _make_interaction()
    await cog.claim_slash.callback(cog, inter_both)  # type: ignore[arg-type]
    inter_both.response.send_message.assert_awaited_once()
    both_kwargs = inter_both.response.send_message.await_args.kwargs
    assert both_kwargs["ephemeral"] is True
    assert len(both_kwargs["embeds"]) == 2
    assert both_kwargs["embeds"][0].title == "🎁 Your Claimed Reward Codes"
    assert "NEW-1" in both_kwargs["embeds"][0].fields[0].value
    assert both_kwargs["embeds"][1].title == "📜 Previously Claimed Codes"
    assert "PAST-1" in both_kwargs["embeds"][1].fields[0].value
    assert "2026-12-01" in both_kwargs["embeds"][1].fields[0].value
    assert both_kwargs["view"].codes == ["NEW-1"]

    past1_check = await db.fetch_one("SELECT claimed_at FROM rewards WHERE id = ?", (past1["id"],))
    assert past1_check is not None and past1_check["claimed_at"] == "2026-12-01T00:00:00+00:00"

    # State 2b: !claim (DM) with new pending + past claimed
    await service.add_rewards("1000000030", "Spring Event", ["NEW-2"], created_by="admin")
    fake_dm_user = SimpleNamespace(send=AsyncMock())
    bot.get_user = lambda uid: fake_dm_user if uid == 330 else None  # type: ignore[method-assign]

    ctx_both = _make_dm_ctx()
    await cog.claim_prefix.callback(cog, ctx_both)  # type: ignore[arg-type]
    fake_dm_user.send.assert_awaited_once()
    dm_kwargs = fake_dm_user.send.await_args.kwargs
    assert len(dm_kwargs["embeds"]) == 2
    assert dm_kwargs["embeds"][0].title == "🎁 Your Claimed Reward Codes"
    assert "NEW-2" in dm_kwargs["embeds"][0].fields[0].value
    assert dm_kwargs["embeds"][1].title == "📜 Previously Claimed Codes"
    past_text = "\n".join(f.value for f in dm_kwargs["embeds"][1].fields)
    assert "NEW-1" in past_text and "PAST-1" in past_text
    assert dm_kwargs["view"].codes == ["NEW-2"]

    past1_check2 = await db.fetch_one("SELECT claimed_at FROM rewards WHERE id = ?", (past1["id"],))
    assert past1_check2 is not None and past1_check2["claimed_at"] == "2026-12-01T00:00:00+00:00"

    # State 3: 0 pending + past claimed -> shows past codes, no "No Rewards Available", no new audit log
    logs_before = await db.list_audit_logs(limit=50)
    inter_past = _make_interaction()
    await cog.claim_slash.callback(cog, inter_past)  # type: ignore[arg-type]
    inter_past.response.send_message.assert_awaited_once()
    past_kwargs = inter_past.response.send_message.await_args.kwargs
    assert past_kwargs["ephemeral"] is True
    assert "view" not in past_kwargs
    assert past_kwargs["embeds"][0].title == "📜 Previously Claimed Codes"
    assert "no new unclaimed" in past_kwargs["embeds"][0].description.lower()

    ctx_past = _make_dm_ctx()
    await cog.claim_prefix.callback(cog, ctx_past)  # type: ignore[arg-type]
    ctx_past.send.assert_awaited_once()
    ctx_past_kwargs = ctx_past.send.await_args.kwargs
    assert ctx_past_kwargs["embeds"][0].title == "📜 Previously Claimed Codes"
    assert "no new unclaimed" in ctx_past_kwargs["embeds"][0].description.lower()
    assert len(await db.list_audit_logs(limit=50)) == len(logs_before)


@pytest.mark.asyncio
async def test_send_rewards_dm_admin_push_excludes_past_rewards(ctx):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.client import LegoMasterBot

    settings, db, service = ctx
    bot = LegoMasterBot(settings=settings, db=db, service=service)
    await service.upsert_user("1000000040", "PushUser", actor="admin")
    await service.claim_cid("1000000040", discord_id=440, discord_tag="push440")

    old_push = (await service.add_rewards("1000000040", "Old Event", ["OLD-PUSH"], created_by="admin"))[0]
    await db.execute(
        "UPDATE rewards SET status = 'claimed', sent_at = ?, claimed_at = ? WHERE id = ?",
        ("2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00", old_push["id"]),
    )
    pending = await service.add_rewards("1000000040", "New Event", ["NEW-PUSH"], created_by="admin")

    fake_dm_user = SimpleNamespace(send=AsyncMock())
    bot.get_user = lambda uid: fake_dm_user if uid == 440 else None  # type: ignore[method-assign]

    ok, _ = await bot.send_rewards_dm(
        discord_id=440,
        cid="1000000040",
        ign="PushUser",
        rewards=pending,
        actor="admin",
    )
    assert ok is True
    fake_dm_user.send.assert_awaited_once()
    embeds = fake_dm_user.send.await_args.kwargs["embeds"]
    assert len(embeds) == 1
    assert embeds[0].title == "Your Reward Codes"
    assert all("Previously Claimed" not in (e.title or "") for e in embeds)


def test_reward_embed_batching_respects_discord_limits():
    from bot.client import (
        batch_embeds_for_messages,
        build_claim_message_payloads,
        build_past_rewards_embeds,
        build_rewards_embeds,
    )

    rewards = []
    for ev_idx in range(25):
        event_name = f"Event {ev_idx} " + ("X" * 210)
        for code_idx in range(15):
            rewards.append(
                {
                    "event": event_name,
                    "code": f"CODE-{ev_idx:02d}-{code_idx:02d}-" + ("A" * 30),
                    "claimed_at": "2026-12-20T12:00:00+00:00",
                }
            )

    new_embeds = build_rewards_embeds("1000000099", "LimitTester", rewards, title="New Rewards")
    past_embeds = build_past_rewards_embeds(
        "1000000099", "LimitTester", rewards, has_new_rewards=True
    )

    for embed in new_embeds + past_embeds:
        assert len(embed.fields) <= 25
        assert len(embed) <= 6000
        for field in embed.fields:
            assert len(field.name) <= 256
            assert len(field.value) <= 1024

    for batch in batch_embeds_for_messages(past_embeds):
        assert len(batch) <= 10
        assert sum(len(e) for e in batch) <= 6000

    payloads = build_claim_message_payloads(new_embeds, past_embeds)
    assert len(payloads) >= 2
    assert sum(1 for _, attach in payloads if attach) == 1
    for batch, _ in payloads:
        assert len(batch) <= 10
        assert sum(len(e) for e in batch) <= 6000



@pytest.mark.asyncio
async def test_bulk_load_users_undo(ctx):
    settings, db, service = ctx
    await service.upsert_user("1000000001", "OriginalIGN", actor="admin")

    app = create_web_app(settings=settings, db=db, service=service, bot=None)
    headers = {"Authorization": aiohttp.encode_basic_auth("admin", "secret")}

    async with TestClient(TestServer(app)) as client:
        # Endpoints require Basic Auth
        assert (await client.get("/api/users/bulk/batches")).status == 401
        assert (await client.post("/api/users/bulk/undo")).status == 401

        # Upload CSV containing duplicate CID, unlinked new CID, soon-verified CID, and soon-rewarded CID
        csv_text = (
            "CID,IGN\n"
            "1000000001,UpdatedOnce\n"
            "1000000001,UpdatedTwice\n"
            "1000000002,TempNewUser\n"
            "1000000003,VerifiedNewUser\n"
            "1000000004,RewardedNewUser\n"
        )
        resp = await client.post(
            "/api/users/bulk",
            headers=headers,
            json={"csv": csv_text},
        )
        assert resp.status == 200
        data = await resp.json()
        batch_id = data["summary"]["batch_id"]
        assert batch_id is not None

        # Verify batch appears as latest undoable
        b_resp = await client.get("/api/users/bulk/batches", headers=headers)
        assert b_resp.status == 200
        b_data = await b_resp.json()
        assert b_data["latest"] is not None
        assert b_data["latest"]["id"] == batch_id

        # Link 1000000003 and add a reward to 1000000004 so undo must protect them
        await service.claim_cid("1000000003", discord_id=303, discord_tag="user303")
        await service.add_rewards("1000000004", "Protect Event", ["SAFE-1"], created_by="admin")

        # Undo batch
        u_resp = await client.post(
            "/api/users/bulk/undo",
            headers=headers,
            json={"batch_id": batch_id},
        )
        assert u_resp.status == 200
        u_data = await u_resp.json()
        assert u_data["ok"] is True
        undo = u_data["undo"]
        assert undo["batch_id"] == batch_id
        assert undo["deleted"] == 1
        assert undo["restored"] == 1
        assert len(undo["skipped"]) == 2

        # Double-undo rejected with 400
        dup_resp = await client.post(
            "/api/users/bulk/undo",
            headers=headers,
            json={"batch_id": batch_id},
        )
        assert dup_resp.status == 400

        # No remaining undoable batch -> 404
        empty_resp = await client.post("/api/users/bulk/undo", headers=headers)
        assert empty_resp.status == 404

    restored = await db.get_user_by_cid("1000000001")
    assert restored is not None
    assert restored["ign"] == "OriginalIGN"
    assert await db.get_user_by_cid("1000000002") is None
    assert await db.get_user_by_cid("1000000003") is not None
    assert await db.get_user_by_cid("1000000004") is not None

    logs = await db.list_audit_logs(limit=20)
    assert any(l["action"] == "bulk_users_undone" for l in logs)



