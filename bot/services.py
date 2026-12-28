"""Shared business logic for CID verification, IGN updates, CSV imports, and rewards."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from db import Database

MAX_IGN_LENGTH = 64
MAX_EVENT_LENGTH = 150
MAX_CODE_LENGTH = 128
CID_LENGTH = 10
CID_RE = re.compile(r"^\d{10}$")
CID_FORMAT_ERROR = "CID must be numbers only and exactly 10 digits (e.g. 1234567890)."


def normalize_cid(raw: str) -> str:
    """Normalize a CID by trimming whitespace."""
    return raw.strip()


def is_valid_cid(cid: str) -> bool:
    """Return True if CID is numbers only and exactly 10 characters."""
    return bool(CID_RE.fullmatch(cid.strip()))


def clean_ign(raw: str) -> str:
    """Trim and collapse whitespace in an IGN."""
    return " ".join(raw.strip().split())


def parse_code_list(raw: str) -> list[str]:
    """Split a string of one or more codes separated by newlines, commas, or semicolons."""
    tokens = re.split(r"[\r\n,;]+", raw)
    seen: set[str] = set()
    codes: list[str] = []
    for token in tokens:
        code = token.strip()
        if not code:
            continue
        if code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def parse_users_csv(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Parse CID,IGN rows from CSV/TSV text (optional header row)."""
    rows: list[tuple[str, str]] = []
    errors: list[str] = []
    cleaned = text.strip()
    if not cleaned:
        return rows, ["Input is empty."]

    sample = cleaned.splitlines()[0]
    delimiter = "\t" if "\t" in sample and "," not in sample else ","
    reader = csv.reader(io.StringIO(cleaned), delimiter=delimiter)

    for line_no, cols in enumerate(reader, start=1):
        if not cols or all(not c.strip() for c in cols):
            continue
        if len(cols) < 2:
            errors.append(f"Line {line_no}: expected 'CID, IGN' (got {len(cols)} column).")
            continue
        cid_raw, ign_raw = cols[0].strip(), cols[1].strip()
        if line_no == 1 and cid_raw.lower() == "cid" and ign_raw.lower() in {"ign", "name", "username"}:
            continue
        cid = normalize_cid(cid_raw)
        ign = clean_ign(ign_raw)
        if not cid:
            errors.append(f"Line {line_no}: CID is empty.")
            continue
        if not is_valid_cid(cid):
            errors.append(f"Line {line_no}: invalid CID '{cid}' — must be exactly 10 digits.")
            continue
        if not ign:
            errors.append(f"Line {line_no}: IGN for CID {cid} is empty.")
            continue
        if len(ign) > MAX_IGN_LENGTH:
            errors.append(f"Line {line_no}: IGN for CID {cid} exceeds {MAX_IGN_LENGTH} characters.")
            continue
        rows.append((cid, ign))
    return rows, errors


def parse_rewards_csv(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Parse CID,Event,Code rows from CSV/TSV text (optional header row).

    Supports multiple rows per (CID, Event) as well as semicolon/pipe-separated codes in column 3.
    """
    rows: list[tuple[str, str, str]] = []
    errors: list[str] = []
    cleaned = text.strip()
    if not cleaned:
        return rows, ["Input is empty."]

    sample = cleaned.splitlines()[0]
    delimiter = "\t" if "\t" in sample and "," not in sample else ","
    reader = csv.reader(io.StringIO(cleaned), delimiter=delimiter)

    for line_no, cols in enumerate(reader, start=1):
        if not cols or all(not c.strip() for c in cols):
            continue
        if len(cols) < 3:
            errors.append(f"Line {line_no}: expected 'CID, Event, Code' (got {len(cols)} columns).")
            continue
        cid_raw, event_raw, codes_raw = cols[0].strip(), cols[1].strip(), cols[2].strip()
        if (
            line_no == 1
            and cid_raw.lower() == "cid"
            and event_raw.lower() in {"event", "reason", "title"}
            and codes_raw.lower() in {"code", "codes", "reward"}
        ):
            continue
        cid = normalize_cid(cid_raw)
        event = event_raw.strip()
        if not cid:
            errors.append(f"Line {line_no}: CID is empty.")
            continue
        if not is_valid_cid(cid):
            errors.append(f"Line {line_no}: invalid CID '{cid}' — must be exactly 10 digits.")
            continue
        if not event:
            errors.append(f"Line {line_no}: Event/reason for CID {cid} is empty.")
            continue
        if len(event) > MAX_EVENT_LENGTH:
            errors.append(f"Line {line_no}: Event exceeds {MAX_EVENT_LENGTH} characters.")
            continue
        codes = [c.strip() for c in re.split(r"[;|]+", codes_raw) if c.strip()]
        if not codes:
            errors.append(f"Line {line_no}: Code for CID {cid} is empty.")
            continue
        for code in codes:
            if len(code) > MAX_CODE_LENGTH:
                errors.append(f"Line {line_no}: Code exceeds {MAX_CODE_LENGTH} characters.")
                continue
            rows.append((cid, event, code))
    return rows, errors


def group_rewards_by_event(rewards: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group reward rows by event name while preserving insertion order."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for reward in rewards:
        grouped[str(reward["event"])].append(reward)
    return dict(grouped)


@dataclass
class ClaimResult:
    ok: bool
    message: str
    user: dict[str, Any] | None = None
    reason: str = ""


class LegoMasterService:
    """Core domain operations shared by Discord cogs and the web admin backend."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def upsert_user(self, cid_raw: str, ign_raw: str, actor: str) -> tuple[bool, dict[str, Any]]:
        cid = normalize_cid(cid_raw)
        ign = clean_ign(ign_raw)
        if not cid:
            raise ValueError("CID cannot be empty.")
        if not is_valid_cid(cid):
            raise ValueError(CID_FORMAT_ERROR)
        if not ign:
            raise ValueError("IGN cannot be empty.")
        if len(ign) > MAX_IGN_LENGTH:
            raise ValueError(f"IGN cannot exceed {MAX_IGN_LENGTH} characters.")

        created = await self.db.upsert_user(cid, ign)
        user = await self.db.get_user_by_cid(cid)
        assert user is not None
        await self.db.log_audit(
            action="user_created" if created else "user_updated",
            actor=actor,
            target_cid=cid,
            details=f"IGN={ign}",
        )
        return created, user

    async def edit_user(
        self,
        current_cid_raw: str,
        ign_raw: str,
        actor: str,
        new_cid_raw: str | None = None,
        server_id_raw: str | None = None,
    ) -> dict[str, Any]:
        from bot.redeemer import DEFAULT_SERVER_ID, get_server_name, resolve_server_id

        current_cid = normalize_cid(current_cid_raw)
        existing = await self.db.get_user_by_cid(current_cid)
        if existing is None:
            raise LookupError(f"CID '{current_cid}' not found.")

        if new_cid_raw is not None and str(new_cid_raw).strip():
            new_cid = normalize_cid(str(new_cid_raw))
        else:
            new_cid = current_cid
        if not is_valid_cid(new_cid):
            raise ValueError(CID_FORMAT_ERROR)

        ign = clean_ign(ign_raw)
        if not ign:
            raise ValueError("IGN cannot be empty.")
        if len(ign) > MAX_IGN_LENGTH:
            raise ValueError(f"IGN cannot exceed {MAX_IGN_LENGTH} characters.")

        if server_id_raw is not None and str(server_id_raw).strip():
            server_id = resolve_server_id(str(server_id_raw))
        else:
            server_id = existing.get("server_id") or DEFAULT_SERVER_ID

        if new_cid != current_cid and await self.db.get_user_by_cid(new_cid) is not None:
            raise ValueError(f"CID '{new_cid}' already exists.")

        updated = await self.db.update_user(current_cid, new_cid, ign, server_id)
        assert updated is not None

        changes: list[str] = []
        if new_cid != current_cid:
            changes.append(f"CID: {current_cid} -> {new_cid}")
        if ign != existing["ign"]:
            changes.append(f"IGN: {existing['ign']} -> {ign}")
        old_server = existing.get("server_id") or DEFAULT_SERVER_ID
        if server_id != old_server:
            changes.append(f"server: {old_server} -> {server_id} ({get_server_name(server_id)})")

        await self.db.log_audit(
            action="user_edited",
            actor=actor,
            target_cid=new_cid,
            details=", ".join(changes) or "no changes",
        )
        return updated

    async def bulk_upsert_users(
        self, entries: list[tuple[str, str]], actor: str
    ) -> dict[str, Any]:
        created_count = 0
        updated_count = 0
        snapshots: dict[str, dict[str, Any]] = {}
        for cid_raw, ign_raw in entries:
            cid = normalize_cid(cid_raw)
            ign = clean_ign(ign_raw)
            if cid not in snapshots:
                existing = await self.db.get_user_by_cid(cid)
                snapshots[cid] = {
                    "cid": cid,
                    "existed": existing is not None,
                    "previous_ign": existing["ign"] if existing is not None else None,
                    "new_ign": ign,
                }
            else:
                snapshots[cid]["new_ign"] = ign
            created, _ = await self.upsert_user(cid, ign, actor=actor)
            if created:
                created_count += 1
            else:
                updated_count += 1

        batch_id: int | None = None
        if entries:
            batch = await self.db.create_bulk_user_batch(
                actor=actor,
                created_count=created_count,
                updated_count=updated_count,
                total_count=len(entries),
                changes_json=json.dumps(list(snapshots.values())),
            )
            batch_id = int(batch["id"])

        return {
            "created": created_count,
            "updated": updated_count,
            "total": len(entries),
            "batch_id": batch_id,
        }

    async def undo_bulk_user_batch(
        self, actor: str, batch_id: int | None = None
    ) -> dict[str, Any]:
        if batch_id is not None:
            batch = await self.db.get_bulk_user_batch(batch_id)
            if batch is None:
                raise LookupError(f"Bulk upload batch #{batch_id} not found.")
            if batch["undone_at"] is not None:
                raise ValueError(f"Bulk upload batch #{batch_id} has already been undone.")
        else:
            batch = await self.db.get_latest_undoable_bulk_user_batch()
            if batch is None:
                raise LookupError("There is no bulk user upload to undo.")

        target_id = int(batch["id"])
        marked = await self.db.mark_bulk_user_batch_undone(target_id, undone_by=actor)
        if not marked:
            raise ValueError(f"Bulk upload batch #{target_id} has already been undone.")

        changes: list[dict[str, Any]] = json.loads(batch["changes_json"])
        deleted_count = 0
        restored_count = 0
        skipped: list[dict[str, str]] = []

        for item in changes:
            cid = str(item["cid"])
            current = await self.db.get_user_by_cid(cid)
            if item["existed"]:
                if current is None:
                    skipped.append({"cid": cid, "reason": "user was already deleted"})
                    continue
                await self.db.update_user_ign(cid, str(item["previous_ign"]))
                restored_count += 1
            else:
                if current is None:
                    skipped.append({"cid": cid, "reason": "already deleted"})
                    continue
                if current["discord_id"] is not None:
                    skipped.append({"cid": cid, "reason": "already verified/linked to Discord"})
                    continue
                if await self.db.count_rewards_for_cid(cid) > 0:
                    skipped.append({"cid": cid, "reason": "has reward records"})
                    continue
                await self.db.delete_user(cid)
                deleted_count += 1

        await self.db.log_audit(
            action="bulk_users_undone",
            actor=actor,
            details=(
                f"batch=#{target_id}, deleted={deleted_count}, "
                f"restored={restored_count}, skipped={len(skipped)}"
            ),
        )
        return {
            "batch_id": target_id,
            "deleted": deleted_count,
            "restored": restored_count,
            "skipped": skipped,
        }

    async def preview_cid_claim(self, cid_raw: str, discord_id: int) -> ClaimResult:
        """Validate whether a Discord user may claim a CID without linking it yet."""
        cid = normalize_cid(cid_raw)
        if not cid or not is_valid_cid(cid):
            return ClaimResult(False, CID_FORMAT_ERROR, reason="invalid_cid")

        existing_for_discord = await self.db.get_user_by_discord_id(discord_id)
        if existing_for_discord is not None:
            if existing_for_discord["cid"] == cid:
                return ClaimResult(
                    False,
                    f"You are already verified with CID `{cid}` (IGN: **{existing_for_discord['ign']}**).",
                    user=existing_for_discord,
                    reason="already_linked_same",
                )
            return ClaimResult(
                False,
                f"Your Discord account is already linked to CID `{existing_for_discord['cid']}`. "
                "Matching is one-time — contact an admin if this needs to be reverted.",
                user=existing_for_discord,
                reason="discord_already_linked",
            )

        target = await self.db.get_user_by_cid(cid)
        if target is None:
            return ClaimResult(
                False,
                f"CID `{cid}` was not found in the user list. Please double-check your CID or contact an admin.",
                reason="cid_not_found",
            )

        if target["discord_id"] is not None:
            return ClaimResult(
                False,
                f"CID `{cid}` has already been claimed by another Discord user. "
                "Matching is one-time — contact an admin if you believe this is a mistake.",
                reason="cid_already_claimed",
            )

        return ClaimResult(True, "CID is available to claim.", user=target, reason="ok")

    async def claim_cid(
        self,
        cid_raw: str,
        discord_id: int,
        discord_tag: str,
        new_ign_raw: str | None = None,
    ) -> ClaimResult:
        preview = await self.preview_cid_claim(cid_raw, discord_id)
        if not preview.ok or preview.user is None:
            return preview

        target = preview.user
        cid = target["cid"]
        old_ign = target["ign"]
        recorded_ign = old_ign

        if new_ign_raw is not None:
            cleaned = clean_ign(new_ign_raw)
            if not cleaned:
                return ClaimResult(False, "IGN cannot be empty.", reason="invalid_ign")
            if len(cleaned) > MAX_IGN_LENGTH:
                return ClaimResult(
                    False,
                    f"IGN cannot exceed {MAX_IGN_LENGTH} characters.",
                    reason="ign_too_long",
                )
            recorded_ign = cleaned

        linked = await self.db.link_discord_user(cid, discord_id, discord_tag)
        if not linked:
            return ClaimResult(
                False,
                f"CID `{cid}` has already been claimed by another Discord user. "
                "Overwriting an existing link is not allowed.",
                reason="cid_already_claimed",
            )
        if recorded_ign != old_ign:
            await self.db.update_user_ign(cid, recorded_ign)
            await self.db.log_audit(
                action="ign_updated",
                actor=f"{discord_tag} ({discord_id})",
                target_cid=cid,
                details=f"{old_ign} -> {recorded_ign} (during linking)",
            )

        updated = await self.db.get_user_by_cid(cid)
        await self.db.log_audit(
            action="cid_claimed",
            actor=f"{discord_tag} ({discord_id})",
            target_cid=cid,
            details=f"IGN={updated['ign'] if updated else recorded_ign}",
        )
        return ClaimResult(
            True,
            f"Successfully verified! Your Discord account is now linked to CID `{cid}`.",
            user=updated,
            reason="ok",
        )

    async def unlink_own_cid(
        self,
        discord_id: int,
        actor: str,
        cid_raw: str | None = None,
    ) -> ClaimResult:
        """Allow ONLY the Discord account that previously linked a CID to unlink it."""
        if cid_raw is not None and cid_raw.strip():
            cid = normalize_cid(cid_raw)
            target = await self.db.get_user_by_cid(cid)
            if target is None:
                return ClaimResult(False, f"CID `{cid}` was not found.", reason="cid_not_found")
            if target["discord_id"] is None:
                return ClaimResult(
                    False,
                    f"CID `{cid}` is not currently linked to any Discord account.",
                    user=target,
                    reason="not_linked",
                )
            if int(target["discord_id"]) != discord_id:
                return ClaimResult(
                    False,
                    f"Only the Discord account that previously linked CID `{cid}` can unlink it. "
                    "You cannot unlink or overwrite another user's account.",
                    reason="not_owner",
                )
        else:
            target = await self.db.get_user_by_discord_id(discord_id)
            if target is None:
                return ClaimResult(
                    False,
                    "Your Discord account is not currently linked to any CID.",
                    reason="not_linked",
                )
            cid = target["cid"]

        unlinked = await self.db.unlink_discord_user(cid, expected_discord_id=discord_id)
        if not unlinked:
            return ClaimResult(
                False,
                f"Could not unlink CID `{cid}` because it is no longer linked to your Discord account.",
                reason="not_owner",
            )
        updated = await self.db.get_user_by_cid(cid)
        await self.db.log_audit(
            action="cid_unlinked_by_owner",
            actor=actor,
            target_cid=cid,
            details=f"Unlinked by previous linker ({discord_id})",
        )
        return ClaimResult(
            True,
            f"Unlinked CID `{cid}` from your Discord account. You can re-link it later if needed.",
            user=updated,
            reason="ok",
        )

    async def update_ign_for_discord(
        self, discord_id: int, new_ign_raw: str, actor: str
    ) -> ClaimResult:
        user = await self.db.get_user_by_discord_id(discord_id)
        if user is None:
            return ClaimResult(
                False,
                "You haven't verified a CID yet. Message the bot with your CID first.",
                reason="not_linked",
            )
        new_ign = clean_ign(new_ign_raw)
        if not new_ign:
            return ClaimResult(False, "IGN cannot be empty.", reason="invalid_ign")
        if len(new_ign) > MAX_IGN_LENGTH:
            return ClaimResult(
                False,
                f"IGN cannot exceed {MAX_IGN_LENGTH} characters.",
                reason="ign_too_long",
            )
        old_ign = user["ign"]
        await self.db.update_user_ign(user["cid"], new_ign)
        updated = await self.db.get_user_by_cid(user["cid"])
        await self.db.log_audit(
            action="ign_updated",
            actor=actor,
            target_cid=user["cid"],
            details=f"{old_ign} -> {new_ign}",
        )
        return ClaimResult(
            True,
            f"Updated your IGN for CID `{user['cid']}` from **{old_ign}** to **{new_ign}**.",
            user=updated,
            reason="ok",
        )

    async def update_server_for_discord(
        self, discord_id: int, server_raw: str, actor: str
    ) -> ClaimResult:
        from bot.redeemer import get_server_name, resolve_server_id

        user = await self.db.get_user_by_discord_id(discord_id)
        if user is None:
            return ClaimResult(
                False,
                "You haven't verified a CID yet. Message the bot with your CID first.",
                reason="not_linked",
            )
        try:
            server_id = resolve_server_id(server_raw)
        except ValueError as exc:
            return ClaimResult(False, str(exc), reason="invalid_server")

        old_server = user.get("server_id") or "90001"
        await self.db.update_user_server(user["cid"], server_id)
        updated = await self.db.get_user_by_cid(user["cid"])
        server_name = get_server_name(server_id)
        await self.db.log_audit(
            action="server_updated",
            actor=actor,
            target_cid=user["cid"],
            details=f"{old_server} -> {server_id} ({server_name})",
        )
        return ClaimResult(
            True,
            f"Updated your server for CID `{user['cid']}` to **{server_name}** (`{server_id}`).",
            user=updated,
            reason="ok",
        )

    async def revert_cid_link(self, cid_raw: str, actor: str) -> ClaimResult:
        cid = normalize_cid(cid_raw)
        user = await self.db.get_user_by_cid(cid)
        if user is None:
            return ClaimResult(False, f"CID `{cid}` not found.", reason="cid_not_found")
        if user["discord_id"] is None:
            return ClaimResult(
                False,
                f"CID `{cid}` is not currently linked to any Discord account.",
                user=user,
                reason="not_linked",
            )
        prev_tag = user["discord_tag"] or str(user["discord_id"])
        prev_id = user["discord_id"]
        await self.db.unlink_discord_user(cid)
        updated = await self.db.get_user_by_cid(cid)
        await self.db.log_audit(
            action="cid_reverted",
            actor=actor,
            target_cid=cid,
            details=f"Unlinked {prev_tag} ({prev_id})",
        )
        return ClaimResult(
            True,
            f"Reverted verification link for CID `{cid}` (previously linked to {prev_tag}).",
            user=updated,
            reason="ok",
        )

    async def add_rewards(
        self,
        cid_raw: str,
        event_raw: str,
        codes: list[str],
        created_by: str,
    ) -> list[dict[str, Any]]:
        cid = normalize_cid(cid_raw)
        event = event_raw.strip()
        if not cid:
            raise ValueError("CID cannot be empty.")
        if not is_valid_cid(cid):
            raise ValueError(CID_FORMAT_ERROR)
        if not event:
            raise ValueError("Event/reason cannot be empty.")
        if len(event) > MAX_EVENT_LENGTH:
            raise ValueError(f"Event/reason cannot exceed {MAX_EVENT_LENGTH} characters.")
        cleaned_codes = [c.strip() for c in codes if c.strip()]
        if not cleaned_codes:
            raise ValueError("At least one reward code is required.")

        user = await self.db.get_user_by_cid(cid)
        if user is None:
            raise ValueError(f"CID '{cid}' does not exist in the user list. Add the user first.")

        created: list[dict[str, Any]] = []
        for code in cleaned_codes:
            if len(code) > MAX_CODE_LENGTH:
                raise ValueError(f"Code '{code[:20]}...' exceeds {MAX_CODE_LENGTH} characters.")
            reward = await self.db.create_reward(cid, event, code, created_by=created_by)
            created.append(reward)

        await self.db.log_audit(
            action="rewards_created",
            actor=created_by,
            target_cid=cid,
            details=f"Event='{event}', count={len(created)}",
        )
        return created

    async def bulk_add_rewards(
        self, entries: list[tuple[str, str, str]], created_by: str
    ) -> dict[str, Any]:
        """Insert multiple (cid, event, code) rows; collects per-CID missing errors without aborting valid rows."""
        created_rewards: list[dict[str, Any]] = []
        errors: list[str] = []
        for cid, event, code in entries:
            try:
                user = await self.db.get_user_by_cid(cid)
                if user is None:
                    errors.append(f"CID '{cid}' not found in user list (skipped code for '{event}').")
                    continue
                reward = await self.db.create_reward(cid, event, code, created_by=created_by)
                created_rewards.append(reward)
            except ValueError as exc:
                errors.append(str(exc))

        if created_rewards:
            await self.db.log_audit(
                action="rewards_bulk_created",
                actor=created_by,
                details=f"count={len(created_rewards)}, errors={len(errors)}",
            )
        return {
            "created_count": len(created_rewards),
            "created_rewards": created_rewards,
            "errors": errors,
        }

    async def get_pending_rewards_for_discord(
        self, discord_id: int
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        user = await self.db.get_user_by_discord_id(discord_id)
        if user is None:
            return None, []
        pending = await self.db.get_pending_rewards_for_cid(user["cid"])
        return user, pending

    async def get_rewards_for_discord(
        self, discord_id: int, claimed_limit: int = 100
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
        user = await self.db.get_user_by_discord_id(discord_id)
        if user is None:
            return None, [], []
        pending = await self.db.get_pending_rewards_for_cid(user["cid"])
        claimed = await self.db.get_claimed_rewards_for_cid(
            user["cid"], limit=claimed_limit
        )
        return user, pending, claimed

    async def mark_rewards_delivered(
        self,
        rewards: list[dict[str, Any]],
        actor: str,
        target_cid: str | None = None,
        action: str = "rewards_claimed",
    ) -> None:
        if not rewards:
            return
        ids = [int(r["id"]) for r in rewards]
        await self.db.mark_rewards_claimed(ids, mark_sent=True)
        await self.db.log_audit(
            action=action,
            actor=actor,
            target_cid=target_cid or str(rewards[0]["cid"]),
            details=f"count={len(ids)}, events={sorted({str(r['event']) for r in rewards})}",
        )
