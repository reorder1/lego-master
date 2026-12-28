"""Core Discord bot client for lego-master."""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord.ext import commands

from bot.redeemer import RedeemerManager
from bot.services import LegoMasterService, group_rewards_by_event
from config import Settings
from db import Database

logger = logging.getLogger(__name__)


def _format_reward_line(reward: dict[str, Any], show_claimed_date: bool = False) -> str:
    line = f"`{reward['code']}`"
    if show_claimed_date:
        ts = reward.get("claimed_at") or reward.get("sent_at")
        if ts:
            line = f"{line} *({str(ts)[:10]})*"
    return line


def _join_reward_lines(lines: list[str], max_len: int = 1024) -> str:
    full = "\n".join(lines)
    if len(full) <= max_len:
        return full

    kept: list[str] = []
    used_len = 0
    for idx, line in enumerate(lines):
        remaining = len(lines) - idx
        suffix = f"\n... (+{remaining} more code{'s' if remaining != 1 else ''})"
        added_len = len(line) if not kept else len(line) + 1
        if used_len + added_len + len(suffix) > max_len:
            if not kept:
                return line[: max_len - 3] + "..."
            return "\n".join(kept) + suffix
        kept.append(line)
        used_len += added_len
    return "\n".join(kept)


def _format_event_field_name(event_name: str, count: int) -> str:
    display_event = event_name if len(event_name) <= 200 else event_name[:197] + "..."
    return f"{display_event} ({count} code{'s' if count != 1 else ''})"


def build_rewards_embed(
    cid: str,
    ign: str,
    rewards: list[dict[str, Any]],
    title: str = "Your Reward Codes",
    description: str | None = None,
    color: discord.Color | None = None,
    show_claimed_date: bool = False,
    footer_text: str | None = None,
) -> discord.Embed:
    """Build a Discord embed grouping multiple reward codes under their event/reason."""
    embed = discord.Embed(
        title=title,
        description=description
        if description is not None
        else f"Rewards issued for **CID `{cid}`** (IGN: **{ign}**).",
        color=color if color is not None else discord.Color.gold(),
    )
    grouped = group_rewards_by_event(rewards)
    for event_name, items in grouped.items():
        lines = [
            _format_reward_line(item, show_claimed_date=show_claimed_date)
            for item in items
        ]
        value = _join_reward_lines(lines, max_len=1024)
        embed.add_field(
            name=_format_event_field_name(event_name, len(items)),
            value=value,
            inline=False,
        )
    embed.set_footer(
        text=footer_text
        if footer_text is not None
        else "Keep your reward codes private • lego-master"
    )
    return embed


def build_rewards_embeds(
    cid: str,
    ign: str,
    rewards: list[dict[str, Any]],
    title: str = "Your Reward Codes",
    description: str | None = None,
    color: discord.Color | None = None,
    show_claimed_date: bool = False,
    footer_text: str | None = None,
    max_events_per_embed: int = 10,
    max_embed_chars: int = 5000,
) -> list[discord.Embed]:
    """Pack grouped reward events into one or more embeds within Discord's size limits."""
    if not rewards:
        return []

    first_desc = (
        description
        if description is not None
        else f"Rewards issued for **CID `{cid}`** (IGN: **{ign}**)."
    )
    cont_title = f"{title} (cont.)"
    cont_desc = f"Continued for **CID `{cid}`** (IGN: **{ign}**)."
    resolved_color = color if color is not None else discord.Color.gold()
    resolved_footer = (
        footer_text
        if footer_text is not None
        else "Keep your reward codes private • lego-master"
    )

    grouped = group_rewards_by_event(rewards)
    embeds: list[discord.Embed] = []
    current_fields: list[tuple[str, str]] = []
    current_chars = 0

    def _flush() -> None:
        is_first = not embeds
        embed = discord.Embed(
            title=title if is_first else cont_title,
            description=first_desc if is_first else cont_desc,
            color=resolved_color,
        )
        for name, value in current_fields:
            embed.add_field(name=name, value=value, inline=False)
        embed.set_footer(text=resolved_footer)
        embeds.append(embed)

    for event_name, items in grouped.items():
        field_name = _format_event_field_name(event_name, len(items))
        lines = [
            _format_reward_line(item, show_claimed_date=show_claimed_date)
            for item in items
        ]
        field_value = _join_reward_lines(lines, max_len=1024)
        field_chars = len(field_name) + len(field_value)

        if not current_fields:
            is_first = not embeds
            base_chars = (
                len(title if is_first else cont_title)
                + len(first_desc if is_first else cont_desc)
                + len(resolved_footer)
            )
            current_chars = base_chars
        elif (
            len(current_fields) >= max_events_per_embed
            or current_chars + field_chars > max_embed_chars
        ):
            _flush()
            current_fields = []
            current_chars = len(cont_title) + len(cont_desc) + len(resolved_footer)

        current_fields.append((field_name, field_value))
        current_chars += field_chars

    if current_fields:
        _flush()
    return embeds


def build_past_rewards_embeds(
    cid: str,
    ign: str,
    claimed: list[dict[str, Any]],
    has_new_rewards: bool,
    claimed_limit: int = 100,
) -> list[discord.Embed]:
    """Build embeds showing previously claimed reward codes."""
    if not claimed:
        return []
    if has_new_rewards:
        description = f"Past reward codes previously claimed for **CID `{cid}`** (IGN: **{ign}**)."
    else:
        description = (
            f"There are currently no new unclaimed reward codes for **CID `{cid}`** (IGN: **{ign}**).\n"
            "Here are your previously claimed codes:"
        )
    footer_text = (
        f"Showing latest {claimed_limit} claimed codes • Use /redeem <code> to redeem"
        if len(claimed) >= claimed_limit
        else "Use /redeem <code> to redeem any past code • lego-master"
    )
    return build_rewards_embeds(
        cid=cid,
        ign=ign,
        rewards=claimed,
        title="📜 Previously Claimed Codes",
        description=description,
        color=discord.Color.blurple(),
        show_claimed_date=True,
        footer_text=footer_text,
    )


def batch_embeds_for_messages(
    embeds: list[discord.Embed],
    max_embeds: int = 10,
    max_chars: int = 5800,
) -> list[list[discord.Embed]]:
    """Group embeds so each Discord message stays within 10 embeds and 6000 total chars."""
    if not embeds:
        return []
    batches: list[list[discord.Embed]] = []
    current: list[discord.Embed] = []
    current_chars = 0
    for embed in embeds:
        size = len(embed)
        if current and (len(current) >= max_embeds or current_chars + size > max_chars):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(embed)
        current_chars += size
    if current:
        batches.append(current)
    return batches


def build_claim_message_payloads(
    new_embeds: list[discord.Embed],
    past_embeds: list[discord.Embed],
) -> list[tuple[list[discord.Embed], bool]]:
    """Return (embeds, attach_redeem_view) payloads respecting Discord message limits."""
    if (
        new_embeds
        and past_embeds
        and len(new_embeds) + len(past_embeds) <= 10
        and sum(len(e) for e in new_embeds + past_embeds) <= 5800
    ):
        return [(new_embeds + past_embeds, True)]

    payloads: list[tuple[list[discord.Embed], bool]] = []
    new_batches = batch_embeds_for_messages(new_embeds)
    for idx, batch in enumerate(new_batches):
        payloads.append((batch, idx == len(new_batches) - 1))
    for batch in batch_embeds_for_messages(past_embeds):
        payloads.append((batch, False))
    return payloads


class LegoMasterBot(commands.Bot):
    """Discord bot combining CID verification, code rewards, and shared DB service."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        service: LegoMasterService,
        redeemer: RedeemerManager | None = None,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True

        super().__init__(
            command_prefix=settings.command_prefix,
            intents=intents,
            help_command=commands.DefaultHelpCommand(no_category="General"),
        )
        self.settings = settings
        self.db = db
        self.service = service
        self.redeemer = redeemer if redeemer is not None else RedeemerManager(db)

    def is_admin_user(self, user: discord.abc.User, guild: discord.Guild | None = None) -> bool:
        """Check if a Discord user is configured as an admin or has Manage Guild/Administrator permission."""
        if user.id in self.settings.admin_user_ids:
            return True
        if guild is not None and isinstance(user, discord.Member):
            perms = user.guild_permissions
            if perms.administrator or perms.manage_guild:
                return True
        return False

    async def setup_hook(self) -> None:
        await self.load_extension("bot.cogs.verification")
        await self.load_extension("bot.cogs.rewards")
        await self.load_extension("bot.cogs.admin")
        await self.load_extension("bot.cogs.redeemer")

        if self.settings.guild_id:
            guild = discord.Object(id=self.settings.guild_id)
            try:
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                logger.info("Synced %d slash commands to guild %s", len(synced), self.settings.guild_id)
            except discord.Forbidden:
                logger.warning(
                    "Missing access to sync slash commands to guild %s (403 / 50001). "
                    "Make sure the bot is invited to that server with both 'bot' and "
                    "'applications.commands' scopes, and that GUILD_ID is correct. "
                    "Falling back to global command sync.",
                    self.settings.guild_id,
                )
                synced = await self.tree.sync()
                logger.info("Synced %d global slash commands", len(synced))
        else:
            synced = await self.tree.sync()
            logger.info("Synced %d global slash commands", len(synced))

    async def on_ready(self) -> None:
        assert self.user is not None
        logger.info("lego-master connected as %s (ID: %s)", self.user, self.user.id)
        activity = discord.Activity(
            type=discord.ActivityType.watching,
            name=f"DMs for CIDs & {self.settings.command_prefix}claim",
        )
        await self.change_presence(activity=activity)

    async def assign_verified_role(self, discord_id: int) -> None:
        """If GUILD_ID and VERIFIED_ROLE_ID are configured, assign the verified role."""
        if not self.settings.guild_id or not self.settings.verified_role_id:
            return
        guild = self.get_guild(self.settings.guild_id)
        if guild is None:
            return
        member = guild.get_member(discord_id)
        if member is None:
            try:
                member = await guild.fetch_member(discord_id)
            except discord.HTTPException:
                return
        role = guild.get_role(self.settings.verified_role_id)
        if role is None:
            return
        try:
            await member.add_roles(role, reason="lego-master CID verified")
        except discord.HTTPException as exc:
            logger.warning("Could not assign verified role to %s: %s", discord_id, exc)

    async def send_rewards_dm(
        self,
        discord_id: int,
        cid: str,
        ign: str,
        rewards: list[dict[str, Any]],
        title: str = "Your Reward Codes",
        actor: str = "bot",
        mark_action: str = "rewards_claimed",
        past_rewards: list[dict[str, Any]] | None = None,
    ) -> tuple[bool, str]:
        """Deliver pending reward codes via DM and mark them claimed only on successful delivery."""
        if not rewards:
            return False, "No rewards to send."

        user = self.get_user(discord_id)
        if user is None:
            try:
                user = await self.fetch_user(discord_id)
            except discord.HTTPException as exc:
                return False, f"Could not fetch Discord user {discord_id}: {exc}"

        new_embeds = build_rewards_embeds(cid, ign, rewards, title=title)
        past_embeds = (
            build_past_rewards_embeds(cid, ign, past_rewards, has_new_rewards=True)
            if past_rewards
            else []
        )
        payloads = build_claim_message_payloads(new_embeds, past_embeds)

        from bot.cogs.redeemer import ClaimRedeemButtonView

        redeem_view = ClaimRedeemButtonView(
            bot=self,
            owner_id=discord_id,
            codes=[str(r["code"]) for r in rewards],
        )

        delivered_new = False
        try:
            for batch, attach_view in payloads:
                if attach_view:
                    await user.send(embeds=batch, view=redeem_view)
                    delivered_new = True
                else:
                    await user.send(embeds=batch)
        except discord.Forbidden:
            if not delivered_new:
                return False, "DMs are disabled for this user."
            logger.warning(
                "Could not send remaining previously claimed rewards DM to %s (DMs disabled).",
                discord_id,
            )
        except discord.HTTPException as exc:
            if not delivered_new:
                return False, f"Failed to send DM: {exc}"
            logger.warning(
                "Could not send remaining previously claimed rewards DM to %s: %s",
                discord_id,
                exc,
            )

        await self.service.mark_rewards_delivered(
            rewards,
            actor=actor,
            target_cid=cid,
            action=mark_action,
        )
        return True, f"Sent {len(rewards)} reward code(s) via DM."
