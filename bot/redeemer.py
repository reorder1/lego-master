"""Human-solved Ragnarok M: Eternal Love (SEA) Gift Code Redeemer.

Displays the official image CAPTCHA from party.xd.com directly to a human user
and submits their manually entered verification code to the official endpoint.
No OCR or automated CAPTCHA bypassing is performed.
"""

from __future__ import annotations

import logging
import random
import secrets
import time
from dataclasses import dataclass, field
from typing import Protocol

import aiohttp
from yarl import URL

from bot.services import CID_FORMAT_ERROR, is_valid_cid, normalize_cid
from db import Database

logger = logging.getLogger(__name__)

DEFAULT_SERVER_ID = "90001"
SERVERS: dict[str, str] = {
    "90001": "Eternal Love",
    "90002003": "Memory of Faith",
    "90002": "Midnight Party",
}

OFFICIAL_PORTAL_URL = "https://party.xd.com/event/2021feba"
OFFICIAL_CAPTCHA_URL = "https://party.xd.com/captcha/captcha/{identifier}"
OFFICIAL_SUBMIT_URL = "https://party.xd.com/event/2021feba/ajax_submit"
CHALLENGE_TTL_SECONDS = 300

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)


class RedeemerNetworkError(RuntimeError):
    """Raised when communicating with the official redemption portal fails."""


def is_valid_server_id(server_id: str) -> bool:
    return server_id.strip() in SERVERS


def get_server_name(server_id: str | None) -> str:
    if not server_id:
        return SERVERS[DEFAULT_SERVER_ID]
    cleaned = server_id.strip()
    return SERVERS.get(cleaned, cleaned)


def resolve_server_id(raw: str | None) -> str:
    """Resolve a server ID or case-insensitive server name to a known server ID.

    Defaults to Eternal Love (90001) when raw is None or blank.
    """
    if raw is None or not raw.strip():
        return DEFAULT_SERVER_ID
    cleaned = raw.strip()
    if cleaned in SERVERS:
        return cleaned
    lowered = cleaned.lower()
    for server_id, name in SERVERS.items():
        if name.lower() == lowered:
            return server_id
    supported = ", ".join(f"{name} ({sid})" for sid, name in SERVERS.items())
    raise ValueError(f"Unknown server '{cleaned}'. Choose one of: {supported}.")


def classify_portal_response(portal_code: int | None, msg: str) -> str:
    """Classify the official portal response into ok / captcha / skip / fail."""
    lowered = (msg or "").strip().lower()
    if portal_code in (0, 1):
        return "ok"
    if portal_code in (-4, 105) or any(
        kw in lowered
        for kw in ("captcha", "verification code", "verify code", "验证码")
    ):
        return "captcha"
    if portal_code == 503 or any(
        kw in lowered
        for kw in (
            "already",
            "used",
            "claimed",
            "duplicate",
            "limit",
            "redeemed",
            "重复",
            "已使用",
            "已领取",
        )
    ):
        return "skip"
    if (
        ("success" in lowered or "成功" in lowered)
        and not any(
            neg in lowered
            for neg in ("unsuccess", "not success", "fail", "error", "失败")
        )
    ):
        return "ok"
    return "fail"


@dataclass
class CaptchaChallenge:
    challenge_id: str
    captcha_identifier: str
    image_bytes: bytes
    content_type: str
    created_at: float
    owner_key: str
    cookies: dict[str, str] = field(default_factory=dict)


@dataclass
class RedeemResult:
    ok: bool
    status: str  # ok | skip | captcha | fail | error
    portal_code: int | None
    message: str
    cid: str
    server_id: str
    code: str


class PortalTransport(Protocol):
    async def fetch_captcha(self) -> tuple[str, bytes, str, dict[str, str]]:
        """Fetch an official CAPTCHA image and session cookies."""
        ...

    async def submit_redemption(
        self,
        server_id: str,
        player_id: str,
        code: str,
        captcha: str,
        captcha_identifier: str,
        cookies: dict[str, str],
    ) -> tuple[int | None, str]:
        """Submit a redemption form with a human-entered CAPTCHA code."""
        ...


class AiohttpPortalTransport:
    """Default HTTP transport talking to party.xd.com using aiohttp."""

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self.timeout_seconds = timeout_seconds

    async def fetch_captcha(self) -> tuple[str, bytes, str, dict[str, str]]:
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        jar = aiohttp.CookieJar(unsafe=True)
        portal_url = URL(OFFICIAL_PORTAL_URL)
        jar.update_cookies({"ro_cdk_lang_2021feba": "EN"}, response_url=portal_url)
        headers = {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Referer": OFFICIAL_PORTAL_URL,
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            async with aiohttp.ClientSession(cookie_jar=jar, timeout=timeout) as session:
                async with session.get(OFFICIAL_PORTAL_URL, headers=headers) as page_resp:
                    await page_resp.read()

                identifier = f"{random.random():.16f}"
                captcha_url = OFFICIAL_CAPTCHA_URL.format(identifier=identifier)
                img_headers = {
                    **headers,
                    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                }
                async with session.get(captcha_url, headers=img_headers) as resp:
                    if resp.status != 200:
                        raise RedeemerNetworkError(
                            f"Official portal returned HTTP {resp.status} when fetching CAPTCHA."
                        )
                    image_bytes = await resp.read()
                    if not image_bytes:
                        raise RedeemerNetworkError("Official portal returned an empty CAPTCHA image.")
                    raw_ct = resp.headers.get("Content-Type", "image/png")
                    content_type = raw_ct.split(";", 1)[0].strip() or "image/png"

                cookies: dict[str, str] = {}
                for key, morsel in session.cookie_jar.filter_cookies(portal_url).items():
                    cookies[key] = morsel.value
                cookies["ro_cdk_lang_2021feba"] = "EN"
                return identifier, image_bytes, content_type, cookies
        except RedeemerNetworkError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RedeemerNetworkError(f"Could not reach official portal to fetch CAPTCHA: {exc}") from exc

    async def submit_redemption(
        self,
        server_id: str,
        player_id: str,
        code: str,
        captcha: str,
        captcha_identifier: str,
        cookies: dict[str, str],
    ) -> tuple[int | None, str]:
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        headers = {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Referer": OFFICIAL_PORTAL_URL,
            "Origin": "https://party.xd.com",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "en-US,en;q=0.9",
        }
        form_data = {
            "server_id": server_id,
            "playerid": player_id,
            "code": code,
            "captcha": captcha,
            "captcha_identifier": captcha_identifier,
        }
        try:
            async with aiohttp.ClientSession(cookies=cookies, timeout=timeout) as session:
                async with session.post(OFFICIAL_SUBMIT_URL, data=form_data, headers=headers) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except Exception as exc:
                        raise RedeemerNetworkError(
                            f"Unexpected non-JSON portal response (HTTP {resp.status})."
                        ) from exc

                    if resp.status == 422 and isinstance(data, dict):
                        msg = "; ".join(str(v) for v in data.values())
                        return None, msg or "Validation error from portal."

                    if isinstance(data, dict) and ("code" in data or "msg" in data):
                        raw_code = data.get("code")
                        portal_code: int | None
                        if raw_code is None:
                            portal_code = None
                        else:
                            try:
                                portal_code = int(raw_code)
                            except (TypeError, ValueError):
                                portal_code = None
                        return portal_code, str(data.get("msg") or "")

                    raise RedeemerNetworkError(
                        f"Unexpected portal response (HTTP {resp.status})."
                    )
        except RedeemerNetworkError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RedeemerNetworkError(f"Could not submit redemption to official portal: {exc}") from exc


class RedeemerManager:
    """Manages short-lived, single-use human CAPTCHA challenges and logs redemption attempts."""

    def __init__(
        self,
        db: Database,
        transport: PortalTransport | None = None,
        ttl_seconds: int = CHALLENGE_TTL_SECONDS,
    ) -> None:
        self.db = db
        self.transport: PortalTransport = transport if transport is not None else AiohttpPortalTransport()
        self.ttl_seconds = ttl_seconds
        self._challenges: dict[str, CaptchaChallenge] = {}

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [
            cid
            for cid, ch in self._challenges.items()
            if (now - ch.created_at) >= self.ttl_seconds
        ]
        for cid in expired:
            self._challenges.pop(cid, None)

    async def create_challenge(self, owner_key: str) -> CaptchaChallenge:
        self._prune_expired()
        identifier, image_bytes, content_type, cookies = await self.transport.fetch_captcha()
        challenge_id = secrets.token_urlsafe(16)
        challenge = CaptchaChallenge(
            challenge_id=challenge_id,
            captcha_identifier=identifier,
            image_bytes=image_bytes,
            content_type=content_type,
            created_at=time.monotonic(),
            owner_key=owner_key,
            cookies=cookies,
        )
        self._challenges[challenge_id] = challenge
        return challenge

    def get_challenge(
        self, challenge_id: str, owner_key: str | None = None
    ) -> CaptchaChallenge | None:
        self._prune_expired()
        challenge = self._challenges.get(challenge_id)
        if challenge is None:
            return None
        if owner_key is not None and challenge.owner_key != owner_key:
            return None
        return challenge

    async def submit_challenge(
        self,
        challenge_id: str,
        owner_key: str,
        cid_raw: str,
        server_id_raw: str | None,
        code_raw: str,
        captcha_raw: str,
        actor: str,
    ) -> RedeemResult:
        cid = normalize_cid(cid_raw)
        if not cid or not is_valid_cid(cid):
            raise ValueError(CID_FORMAT_ERROR)

        server_id = resolve_server_id(server_id_raw)
        code = code_raw.strip()
        if not code:
            raise ValueError("Gift code cannot be empty.")

        captcha = captcha_raw.strip()
        if not captcha:
            raise ValueError("Verification code cannot be empty.")

        self._prune_expired()
        challenge = self._challenges.get(challenge_id)
        if challenge is None or challenge.owner_key != owner_key:
            return RedeemResult(
                ok=False,
                status="captcha",
                portal_code=-4,
                message="Verification code expired or invalid session. Please refresh the CAPTCHA image.",
                cid=cid,
                server_id=server_id,
                code=code,
            )

        # Single-use challenge consumption
        self._challenges.pop(challenge_id, None)

        try:
            portal_code, msg = await self.transport.submit_redemption(
                server_id=server_id,
                player_id=cid,
                code=code,
                captcha=captcha,
                captcha_identifier=challenge.captcha_identifier,
                cookies=challenge.cookies,
            )
            status = classify_portal_response(portal_code, msg)
        except RedeemerNetworkError as exc:
            portal_code = None
            msg = str(exc)
            status = "error"

        await self.db.create_redemption(
            cid=cid,
            server_id=server_id,
            code=code,
            status=status,
            portal_code=portal_code,
            message=msg,
            actor=actor,
        )
        await self.db.log_audit(
            action="code_redeemed",
            actor=actor,
            target_cid=cid,
            details=f"server={server_id}, code={code}, status={status}, msg={msg[:120]}",
        )
        return RedeemResult(
            ok=(status == "ok"),
            status=status,
            portal_code=portal_code,
            message=msg,
            cid=cid,
            server_id=server_id,
            code=code,
        )
