"""Unit and integration tests for the human-solved Ragnarok M: Eternal Love redeemer."""

from __future__ import annotations

import aiohttp
import aiosqlite
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from bot.cogs.redeemer import parse_redeem_codes
from bot.redeemer import (
    DEFAULT_SERVER_ID,
    RedeemerManager,
    RedeemerNetworkError,
    classify_portal_response,
    get_server_name,
    resolve_server_id,
)
from bot.services import LegoMasterService
from config import Settings
from db import Database
from web.server import create_web_app


class FakePortalTransport:
    """In-memory portal transport avoiding live network requests during tests."""

    def __init__(self, responses: list[tuple[int | None, str] | Exception] | None = None) -> None:
        self.responses = list(responses or [])
        self.fetch_calls = 0
        self.submit_calls: list[dict[str, object]] = []

    async def fetch_captcha(self) -> tuple[str, bytes, str, dict[str, str]]:
        self.fetch_calls += 1
        return (
            f"0.1234567890{self.fetch_calls}",
            b"\x89PNG\r\n\x1a\nFAKEPNG",
            "image/png",
            {"ro_cdk_lang_2021feba": "EN", "PHPSESSID": f"sess-{self.fetch_calls}"},
        )

    async def submit_redemption(
        self,
        server_id: str,
        player_id: str,
        code: str,
        captcha: str,
        captcha_identifier: str,
        cookies: dict[str, str],
    ) -> tuple[int | None, str]:
        self.submit_calls.append(
            {
                "server_id": server_id,
                "player_id": player_id,
                "code": code,
                "captcha": captcha,
                "captcha_identifier": captcha_identifier,
                "cookies": cookies,
            }
        )
        if not self.responses:
            return 0, "Redemption successful!"
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest_asyncio.fixture
async def ctx(tmp_path):
    settings = Settings(
        sqlite_path=str(tmp_path / "redeemer_test.db"),
        admin_username="admin",
        admin_password="secret",
    )
    db = Database(settings)
    await db.connect()
    service = LegoMasterService(db)
    transport = FakePortalTransport()
    redeemer = RedeemerManager(db, transport=transport)
    try:
        yield settings, db, service, transport, redeemer
    finally:
        await db.close()


def test_redeemer_server_defaults_and_classification():
    assert DEFAULT_SERVER_ID == "90001"
    assert get_server_name(None) == "Eternal Love"
    assert get_server_name("90001") == "Eternal Love"
    assert get_server_name("90002003") == "Memory of Faith"
    assert get_server_name("90002") == "Midnight Party"

    assert resolve_server_id(None) == "90001"
    assert resolve_server_id("  ") == "90001"
    assert resolve_server_id("eternal love") == "90001"
    assert resolve_server_id("Memory of Faith") == "90002003"
    assert resolve_server_id("90002") == "90002"
    with pytest.raises(ValueError):
        resolve_server_id("Nonexistent Server")

    assert classify_portal_response(0, "Success") == "ok"
    assert classify_portal_response(1, "Redemption successful") == "ok"
    assert classify_portal_response(None, "Redemption successful") == "ok"
    assert classify_portal_response(-4, "Anything") == "captcha"
    assert classify_portal_response(105, "Wrong verification code") == "captcha"
    assert classify_portal_response(-1, "Verification code error") == "captcha"
    assert classify_portal_response(503, "The gift code has been used") == "skip"
    assert classify_portal_response(-2, "This code has already been claimed") == "skip"
    assert classify_portal_response(-2, "Duplicate redemption limit reached") == "skip"
    assert classify_portal_response(201, "The server is busy, please try again later") == "fail"
    assert classify_portal_response(-1, "Redemption unsuccessful") == "fail"
    assert classify_portal_response(-1, "Character ID not found") == "fail"

    assert parse_redeem_codes("CODE1, CODE2\nCODE3; CODE1  CODE4") == [
        "CODE1",
        "CODE2",
        "CODE3",
        "CODE4",
    ]


@pytest.mark.asyncio
async def test_user_server_preference_and_sqlite_migration(tmp_path):
    db_path = tmp_path / "legacy.db"
    # Create legacy users table without server_id column
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            """
            CREATE TABLE users (
                cid TEXT PRIMARY KEY,
                ign TEXT NOT NULL,
                discord_id INTEGER UNIQUE,
                discord_tag TEXT,
                verified_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            INSERT INTO users (cid, ign, discord_id, discord_tag, verified_at, created_at, updated_at)
            VALUES ('4298118914', 'LegacyPlayer', 4242, 'legacy#0001', '2026-12-24T00:00:00+00:00',
                    '2026-12-24T00:00:00+00:00', '2026-12-24T00:00:00+00:00')
            """
        )
        await conn.commit()

    settings = Settings(sqlite_path=str(db_path))
    db = Database(settings)
    await db.connect()
    try:
        user = await db.get_user_by_cid("4298118914")
        assert user is not None
        assert user["server_id"] == "90001"

        service = LegoMasterService(db)
        res = await service.update_server_for_discord(
            discord_id=4242, server_raw="Memory of Faith", actor="legacy#0001"
        )
        assert res.ok
        assert res.user is not None
        assert res.user["server_id"] == "90002003"

        bad = await service.update_server_for_discord(
            discord_id=4242, server_raw="InvalidSrv", actor="legacy#0001"
        )
        assert not bad.ok
        assert bad.reason == "invalid_server"

        logs = await db.list_audit_logs(limit=10)
        assert any(l["action"] == "server_updated" for l in logs)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_redeemer_manager_human_captcha_flow(ctx):
    _, db, service, transport, redeemer = ctx
    await service.upsert_user("1234567890", "BrickHero", actor="admin")

    # Owner check rejects another user's challenge
    ch1 = await redeemer.create_challenge(owner_key="discord:111")
    wrong_owner = await redeemer.submit_challenge(
        challenge_id=ch1.challenge_id,
        owner_key="discord:222",
        cid_raw="1234567890",
        server_id_raw=None,
        code_raw="GIFT1",
        captcha_raw="ABCD",
        actor="intruder",
    )
    assert not wrong_owner.ok
    assert wrong_owner.status == "captcha"

    # Empty captcha rejected without consuming challenge
    with pytest.raises(ValueError):
        await redeemer.submit_challenge(
            challenge_id=ch1.challenge_id,
            owner_key="discord:111",
            cid_raw="1234567890",
            server_id_raw=None,
            code_raw="GIFT1",
            captcha_raw="   ",
            actor="user111",
        )
    assert redeemer.get_challenge(ch1.challenge_id, owner_key="discord:111") is not None

    # Valid submission succeeds and defaults to Eternal Love (90001)
    transport.responses.append((0, "Redeemed! Sent via mail."))
    ok_res = await redeemer.submit_challenge(
        challenge_id=ch1.challenge_id,
        owner_key="discord:111",
        cid_raw="1234567890",
        server_id_raw=None,
        code_raw="GIFT1",
        captcha_raw="ABCD",
        actor="user111",
    )
    assert ok_res.ok
    assert ok_res.status == "ok"
    assert ok_res.server_id == "90001"
    assert transport.submit_calls[0]["server_id"] == "90001"

    # Single-use enforcement: reusing ch1 fails as expired/invalid session
    reuse = await redeemer.submit_challenge(
        challenge_id=ch1.challenge_id,
        owner_key="discord:111",
        cid_raw="1234567890",
        server_id_raw="90001",
        code_raw="GIFT1",
        captcha_raw="ABCD",
        actor="user111",
    )
    assert not reuse.ok
    assert reuse.status == "captcha"

    # Test skip, captcha, fail, and network error classifications
    for resp, expected_status in [
        ((-2, "Gift code already used"), "skip"),
        ((-4, "Wrong verification code"), "captcha"),
        ((-1, "Player not found"), "fail"),
        (RedeemerNetworkError("Connection timed out"), "error"),
    ]:
        transport.responses.append(resp)
        ch = await redeemer.create_challenge(owner_key="discord:111")
        r = await redeemer.submit_challenge(
            challenge_id=ch.challenge_id,
            owner_key="discord:111",
            cid_raw="1234567890",
            server_id_raw="90002",
            code_raw=f"CODE-{expected_status}",
            captcha_raw="WXYZ",
            actor="user111",
        )
        assert r.status == expected_status

    rows = await db.list_redemptions(cid="1234567890")
    assert len(rows) == 5
    assert {r["status"] for r in rows} == {"ok", "skip", "captcha", "fail", "error"}
    stats = await db.get_stats()
    assert stats["redeemed_count"] == 1
    logs = await db.list_audit_logs(limit=20)
    assert any(l["action"] == "code_redeemed" for l in logs)


@pytest.mark.asyncio
async def test_web_redeem_api_endpoints(ctx):
    settings, _, service, transport, redeemer = ctx
    await service.upsert_user("1000000099", "WebTester", actor="admin")
    app = create_web_app(
        settings=settings, db=service.db, service=service, bot=None, redeemer=redeemer
    )
    headers = {"Authorization": aiohttp.encode_basic_auth("admin", "secret")}

    async with TestClient(TestServer(app)) as client:
        # Protected endpoints require Basic Auth
        assert (await client.get("/api/redeem/servers")).status == 401
        assert (await client.post("/api/redeem/captcha")).status == 401
        assert (await client.post("/api/redeem/submit", json={})).status == 401
        assert (await client.get("/api/redemptions")).status == 401

        # GET /api/redeem/servers defaults to Eternal Love (90001)
        resp = await client.get("/api/redeem/servers", headers=headers)
        assert resp.status == 200
        srv = await resp.json()
        assert srv["default"] == "90001"
        assert any(s["id"] == "90001" and s["name"] == "Eternal Love" for s in srv["servers"])

        # POST /api/redeem/captcha returns challenge_id + base64 PNG data URL
        resp = await client.post("/api/redeem/captcha", headers=headers)
        assert resp.status == 200
        cap = await resp.json()
        assert cap["ok"] is True
        assert cap["image_data_url"].startswith("data:image/png;base64,")

        # POST /api/redeem/submit validates CID and records redemption
        bad_resp = await client.post(
            "/api/redeem/submit",
            headers=headers,
            json={
                "challenge_id": cap["challenge_id"],
                "server_id": "90001",
                "cid": "BAD",
                "code": "ABC123",
                "captcha": "1234",
            },
        )
        assert bad_resp.status == 400

        transport.responses.append((1, "Redemption successful"))
        ok_resp = await client.post(
            "/api/redeem/submit",
            headers=headers,
            json={
                "challenge_id": cap["challenge_id"],
                "server_id": "90001",
                "cid": "1000000099",
                "code": "ABC123",
                "captcha": "1234",
            },
        )
        assert ok_resp.status == 200
        sub = await ok_resp.json()
        assert sub["ok"] is True
        assert sub["status"] == "ok"

        # GET /api/redemptions returns recorded attempt joined with IGN
        hist_resp = await client.get("/api/redemptions", headers=headers)
        assert hist_resp.status == 200
        hist = await hist_resp.json()
        assert len(hist["redemptions"]) == 1
        assert hist["redemptions"][0]["ign"] == "WebTester"
        assert hist["redemptions"][0]["code"] == "ABC123"
        assert hist["redemptions"][0]["status"] == "ok"


@pytest.mark.asyncio
async def test_redemption_status_backfill_on_connect(tmp_path):
    db_path = tmp_path / "backfill.db"
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            """
            CREATE TABLE redemptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cid TEXT NOT NULL,
                server_id TEXT NOT NULL,
                code TEXT NOT NULL,
                status TEXT NOT NULL,
                portal_code INTEGER,
                message TEXT,
                actor TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        await conn.executemany(
            """
            INSERT INTO redemptions (cid, server_id, code, status, portal_code, message, actor, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("4298118914", "90001", "OKCODE1", "fail", 1, "Redemption successful", "u1", "2026-12-28T06:03:31+00:00"),
                ("4295225185", "90001", "BUSYCODE", "fail", 201, "The server is busy, please try again later", "u2", "2026-12-27T15:16:38+00:00"),
                ("4295061804", "90001", "USEDCODE", "skip", 503, "The gift code has been used", "u3", "2026-12-27T16:16:54+00:00"),
            ],
        )
        await conn.commit()

    settings = Settings(sqlite_path=str(db_path))
    db = Database(settings)
    await db.connect()
    try:
        rows = await db.list_redemptions(limit=10)
        by_code = {r["code"]: r["status"] for r in rows}
        assert by_code["OKCODE1"] == "ok"
        assert by_code["BUSYCODE"] == "fail"
        assert by_code["USEDCODE"] == "skip"
        stats = await db.get_stats()
        assert stats["redeemed_count"] == 1
    finally:
        await db.close()
