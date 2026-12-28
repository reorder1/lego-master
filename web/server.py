"""aiohttp web server providing /health and the password-protected admin dashboard."""

from __future__ import annotations

import base64
import hmac
import logging
from pathlib import Path
from typing import Any, Callable

from aiohttp import web

from bot.client import LegoMasterBot
from bot.redeemer import (
    DEFAULT_SERVER_ID,
    OFFICIAL_PORTAL_URL,
    SERVERS,
    RedeemerManager,
    RedeemerNetworkError,
)
from bot.services import (
    LegoMasterService,
    normalize_cid,
    parse_code_list,
    parse_rewards_csv,
    parse_users_csv,
)
from config import Settings
from db import Database

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"


def _check_basic_auth(request: web.Request, settings: Settings) -> bool:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Basic "):
        return False
    encoded = auth_header[6:].strip()
    try:
        decoded = base64.b64decode(encoded).decode("utf-8")
    except Exception:
        return False
    if ":" not in decoded:
        return False
    username, password = decoded.split(":", 1)
    user_ok = hmac.compare_digest(username.encode("utf-8"), settings.admin_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), settings.admin_password.encode("utf-8"))
    return user_ok and pass_ok


BOT_PROFILE_URL = "https://discord.com/users/1585566566991396938"
PUBLIC_PATHS = {"/health", "/terms", "/privacy", "/bot", "/dm", "/discord"}


@web.middleware
async def auth_middleware(request: web.Request, handler: Callable) -> web.StreamResponse:
    if request.path in PUBLIC_PATHS:
        return await handler(request)

    settings: Settings = request.app["settings"]
    if not settings.admin_password:
        return web.json_response(
            {
                "error": (
                    "Web admin dashboard is locked because ADMIN_PASSWORD is not set. "
                    "Set ADMIN_PASSWORD in your environment variables (or Railway Variables) to enable access."
                )
            },
            status=503,
        )

    if not _check_basic_auth(request, settings):
        return web.Response(
            text="Authentication required",
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="lego-master Admin"'},
        )

    return await handler(request)


def _json_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": message}, status=status)


def create_web_app(
    settings: Settings,
    db: Database,
    service: LegoMasterService,
    bot: LegoMasterBot | None = None,
    redeemer: RedeemerManager | None = None,
) -> web.Application:
    app = web.Application(middlewares=[auth_middleware], client_max_size=10 * 1024 * 1024)
    app["settings"] = settings
    app["db"] = db
    app["service"] = service
    app["bot"] = bot
    app["redeemer"] = redeemer if redeemer is not None else RedeemerManager(db)

    dashboard_path = TEMPLATES_DIR / "dashboard.html"
    terms_path = TEMPLATES_DIR / "terms.html"
    privacy_path = TEMPLATES_DIR / "privacy.html"

    async def health(request: web.Request) -> web.Response:
        bot_instance: LegoMasterBot | None = request.app["bot"]
        return web.json_response(
            {
                "status": "ok",
                "database": db.backend_name,
                "bot_ready": bool(bot_instance and bot_instance.is_ready()),
            }
        )

    async def terms(request: web.Request) -> web.Response:
        html = terms_path.read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html")

    async def privacy(request: web.Request) -> web.Response:
        html = privacy_path.read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html")

    async def bot_redirect(request: web.Request) -> web.Response:
        bot_instance: LegoMasterBot | None = request.app["bot"]
        if bot_instance is not None and bot_instance.user is not None:
            target = f"https://discord.com/users/{bot_instance.user.id}"
        else:
            target = BOT_PROFILE_URL
        raise web.HTTPFound(location=target)

    async def index(request: web.Request) -> web.Response:
        html = dashboard_path.read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html")

    async def api_stats(request: web.Request) -> web.Response:
        stats = await db.get_stats()
        bot_instance: LegoMasterBot | None = request.app["bot"]
        stats["bot_ready"] = bool(bot_instance and bot_instance.is_ready())
        return web.json_response(stats)

    # ------------------------------------------------------------------
    # Users API
    # ------------------------------------------------------------------

    async def api_list_users(request: web.Request) -> web.Response:
        search = request.query.get("search", "")
        users = await db.list_users(search=search)
        return web.json_response({"users": users})

    async def api_upsert_user(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")
        cid = str(body.get("cid", ""))
        ign = str(body.get("ign", ""))
        try:
            created, user = await service.upsert_user(cid, ign, actor=f"web:{settings.admin_username}")
        except ValueError as exc:
            return _json_error(str(exc))
        return web.json_response({"ok": True, "created": created, "user": user})

    async def api_edit_user(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")
        try:
            user = await service.edit_user(
                current_cid_raw=request.match_info["cid"],
                new_cid_raw=body.get("cid"),
                ign_raw=str(body.get("ign", "")),
                server_id_raw=body.get("server_id"),
                actor=f"web:{settings.admin_username}",
            )
        except LookupError as exc:
            return _json_error(str(exc), status=404)
        except ValueError as exc:
            return _json_error(str(exc), status=400)
        return web.json_response({"ok": True, "user": user})

    async def api_bulk_users(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")
        raw_csv = str(body.get("csv", ""))
        entries, parse_errors = parse_users_csv(raw_csv)
        if not entries:
            return _json_error("No valid user rows found. " + " ".join(parse_errors[:3]))
        summary = await service.bulk_upsert_users(entries, actor=f"web:{settings.admin_username}")
        return web.json_response({"ok": True, "summary": summary, "errors": parse_errors})

    async def api_list_bulk_user_batches(request: web.Request) -> web.Response:
        batches = await db.list_bulk_user_batches(limit=10)
        latest = next((b for b in batches if b["undone_at"] is None), None)
        return web.json_response({"latest": latest, "batches": batches})

    async def api_undo_bulk_users(request: web.Request) -> web.Response:
        batch_id: int | None = None
        raw_body = await request.text()
        if raw_body.strip():
            try:
                import json as _json

                body = _json.loads(raw_body)
            except Exception:
                return _json_error("Invalid JSON body.")
            if isinstance(body, dict) and body.get("batch_id") is not None:
                try:
                    batch_id = int(body["batch_id"])
                except (TypeError, ValueError):
                    return _json_error("Invalid batch_id.")
        try:
            result = await service.undo_bulk_user_batch(
                actor=f"web:{settings.admin_username}",
                batch_id=batch_id,
            )
        except LookupError as exc:
            return _json_error(str(exc), status=404)
        except ValueError as exc:
            return _json_error(str(exc), status=400)
        return web.json_response({"ok": True, "undo": result})

    async def api_revert_user(request: web.Request) -> web.Response:
        cid = request.match_info["cid"]
        result = await service.revert_cid_link(cid, actor=f"web:{settings.admin_username}")
        if not result.ok:
            return _json_error(result.message, status=404 if result.reason == "cid_not_found" else 400)
        return web.json_response({"ok": True, "message": result.message, "user": result.user})

    async def api_delete_user(request: web.Request) -> web.Response:
        cid = normalize_cid(request.match_info["cid"])
        deleted = await db.delete_user(cid)
        if not deleted:
            return _json_error(f"CID '{cid}' not found.", status=404)
        await db.log_audit(action="user_deleted", actor=f"web:{settings.admin_username}", target_cid=cid)
        return web.json_response({"ok": True})

    # ------------------------------------------------------------------
    # Rewards API
    # ------------------------------------------------------------------

    async def api_list_rewards(request: web.Request) -> web.Response:
        status = request.query.get("status") or None
        search = request.query.get("search", "")
        rewards = await db.list_rewards(status=status, search=search, limit=1000)
        return web.json_response({"rewards": rewards})

    async def api_add_rewards(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")
        cid = str(body.get("cid", ""))
        event = str(body.get("event", ""))
        codes_raw = str(body.get("codes", ""))
        send_now = bool(body.get("send_now", False))
        codes = parse_code_list(codes_raw)

        try:
            created = await service.add_rewards(
                cid, event, codes, created_by=f"web:{settings.admin_username}"
            )
        except ValueError as exc:
            return _json_error(str(exc))

        dm_status = None
        if send_now:
            dm_status = await _try_send_dm(
                bot=request.app["bot"],
                db=db,
                cid=created[0]["cid"],
                rewards=created,
                actor=f"web:{settings.admin_username}",
            )
        return web.json_response({"ok": True, "created": created, "dm_status": dm_status})

    async def api_bulk_rewards(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")
        raw_csv = str(body.get("csv", ""))
        send_now = bool(body.get("send_now", False))
        entries, parse_errors = parse_rewards_csv(raw_csv)
        if not entries:
            return _json_error("No valid reward rows found. " + " ".join(parse_errors[:3]))

        summary = await service.bulk_add_rewards(entries, created_by=f"web:{settings.admin_username}")
        dm_summary: dict[str, int] | None = None
        if send_now and summary["created_rewards"]:
            dm_summary = await _dispatch_grouped(
                bot=request.app["bot"],
                db=db,
                rewards=summary["created_rewards"],
                actor=f"web:{settings.admin_username}",
            )
        return web.json_response(
            {
                "ok": True,
                "created_count": summary["created_count"],
                "errors": parse_errors + summary["errors"],
                "dm_summary": dm_summary,
            }
        )

    async def api_send_pending_rewards(request: web.Request) -> web.Response:
        bot_instance: LegoMasterBot | None = request.app["bot"]
        if bot_instance is None or not bot_instance.is_ready():
            return _json_error("Discord bot is not connected right now. Rewards remain pending.", status=503)

        cid_filter: str | None = None
        try:
            body = await request.json()
            raw_cid = str(body.get("cid", "")).strip()
            if raw_cid:
                cid_filter = normalize_cid(raw_cid)
        except Exception:
            pass

        pending = await db.list_rewards(status="pending", cid=cid_filter, limit=2000)
        if not pending:
            return web.json_response(
                {"ok": True, "message": "No pending rewards found.", "dm_summary": {"sent": 0, "unlinked": 0, "failed": 0}}
            )

        dm_summary = await _dispatch_grouped(
            bot=bot_instance,
            db=db,
            rewards=pending,
            actor=f"web:{settings.admin_username}",
        )
        return web.json_response({"ok": True, "dm_summary": dm_summary})

    async def api_delete_reward(request: web.Request) -> web.Response:
        try:
            reward_id = int(request.match_info["reward_id"])
        except ValueError:
            return _json_error("Invalid reward ID.")
        deleted = await db.delete_reward(reward_id)
        if not deleted:
            return _json_error("Reward not found.", status=404)
        await db.log_audit(
            action="reward_deleted",
            actor=f"web:{settings.admin_username}",
            details=f"reward_id={reward_id}",
        )
        return web.json_response({"ok": True})

    # ------------------------------------------------------------------
    # Redeemer API (human-solved CAPTCHA)
    # ------------------------------------------------------------------

    async def api_redeem_servers(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "default": DEFAULT_SERVER_ID,
                "portal_url": OFFICIAL_PORTAL_URL,
                "servers": [{"id": sid, "name": name} for sid, name in SERVERS.items()],
            }
        )

    async def api_redeem_captcha(request: web.Request) -> web.Response:
        redeemer_inst: RedeemerManager = request.app["redeemer"]
        try:
            challenge = await redeemer_inst.create_challenge(
                owner_key=f"web:{settings.admin_username}"
            )
        except RedeemerNetworkError as exc:
            return _json_error(str(exc), status=502)
        b64 = base64.b64encode(challenge.image_bytes).decode("ascii")
        return web.json_response(
            {
                "ok": True,
                "challenge_id": challenge.challenge_id,
                "image_data_url": f"data:{challenge.content_type};base64,{b64}",
            }
        )

    async def api_redeem_submit(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error("Invalid JSON body.")

        redeemer_inst: RedeemerManager = request.app["redeemer"]
        try:
            result = await redeemer_inst.submit_challenge(
                challenge_id=str(body.get("challenge_id", "")),
                owner_key=f"web:{settings.admin_username}",
                cid_raw=str(body.get("cid", "")),
                server_id_raw=body.get("server_id"),
                code_raw=str(body.get("code", "")),
                captcha_raw=str(body.get("captcha", "")),
                actor=f"web:{settings.admin_username}",
            )
        except ValueError as exc:
            return _json_error(str(exc), status=400)

        return web.json_response(
            {
                "ok": result.ok,
                "status": result.status,
                "portal_code": result.portal_code,
                "message": result.message,
                "cid": result.cid,
                "code": result.code,
                "server_id": result.server_id,
            }
        )

    async def api_list_redemptions(request: web.Request) -> web.Response:
        status = request.query.get("status") or None
        search = request.query.get("search", "")
        redemptions = await db.list_redemptions(status=status, search=search, limit=200)
        return web.json_response({"redemptions": redemptions})

    # ------------------------------------------------------------------
    # Audit API
    # ------------------------------------------------------------------

    async def api_audit_logs(request: web.Request) -> web.Response:
        logs = await db.list_audit_logs(limit=100)
        return web.json_response({"logs": logs})

    app.add_routes(
        [
            web.get("/health", health),
            web.get("/terms", terms),
            web.get("/privacy", privacy),
            web.get("/bot", bot_redirect),
            web.get("/dm", bot_redirect),
            web.get("/discord", bot_redirect),
            web.get("/", index),
            web.get("/api/stats", api_stats),
            web.get("/api/users", api_list_users),
            web.post("/api/users", api_upsert_user),
            web.put("/api/users/{cid}", api_edit_user),
            web.post("/api/users/bulk", api_bulk_users),
            web.get("/api/users/bulk/batches", api_list_bulk_user_batches),
            web.post("/api/users/bulk/undo", api_undo_bulk_users),
            web.post("/api/users/{cid}/revert", api_revert_user),
            web.delete("/api/users/{cid}", api_delete_user),
            web.get("/api/rewards", api_list_rewards),
            web.post("/api/rewards", api_add_rewards),
            web.post("/api/rewards/bulk", api_bulk_rewards),
            web.post("/api/rewards/send-pending", api_send_pending_rewards),
            web.delete("/api/rewards/{reward_id}", api_delete_reward),
            web.get("/api/redeem/servers", api_redeem_servers),
            web.post("/api/redeem/captcha", api_redeem_captcha),
            web.post("/api/redeem/submit", api_redeem_submit),
            web.get("/api/redemptions", api_list_redemptions),
            web.get("/api/audit", api_audit_logs),
        ]
    )
    return app


async def _try_send_dm(
    bot: LegoMasterBot | None,
    db: Database,
    cid: str,
    rewards: list[dict[str, Any]],
    actor: str,
) -> dict[str, Any]:
    if bot is None or not bot.is_ready():
        return {"sent": False, "message": "Bot is offline — saved as pending for !claim."}
    user = await db.get_user_by_cid(cid)
    if user is None or user["discord_id"] is None:
        return {"sent": False, "message": "User is not verified yet — saved as pending for !claim."}
    ok, detail = await bot.send_rewards_dm(
        discord_id=int(user["discord_id"]),
        cid=user["cid"],
        ign=user["ign"],
        rewards=rewards,
        title="🎁 New Reward Codes!",
        actor=actor,
        mark_action="rewards_sent",
    )
    return {"sent": ok, "message": detail}


async def _dispatch_grouped(
    bot: LegoMasterBot | None,
    db: Database,
    rewards: list[dict[str, Any]],
    actor: str,
) -> dict[str, int]:
    if bot is None or not bot.is_ready():
        return {"sent": 0, "unlinked": 0, "failed": 0}
    by_cid: dict[str, list[dict[str, Any]]] = {}
    for row in rewards:
        by_cid.setdefault(str(row["cid"]), []).append(row)

    sent = 0
    unlinked = 0
    failed = 0
    for target_cid, rows in by_cid.items():
        user = await db.get_user_by_cid(target_cid)
        if user is None or user["discord_id"] is None:
            unlinked += 1
            continue
        ok, _ = await bot.send_rewards_dm(
            discord_id=int(user["discord_id"]),
            cid=user["cid"],
            ign=user["ign"],
            rewards=rows,
            title="🎁 New Reward Codes!",
            actor=actor,
            mark_action="rewards_sent",
        )
        if ok:
            sent += 1
        else:
            failed += 1
    return {"sent": sent, "unlinked": unlinked, "failed": failed}
