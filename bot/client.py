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


def build_rewards_embed(
    cid: str,
    ign: str,
    rewards: list[dict[str, Any]],
    title: str = "Your Reward Codes",
) -> discord.Embed:
    """Build a Discord embed grouping multiple reward codes under their event/reason."""
    embed = discord.Embed(
        title=title,
        description=f"Rewards issued for **CID `{cid}`** (IGN: **{ign}**).",
        color=discord.Color.gold(),
    )
    grouped = group_rewards_by_event(rewards)
    for event_name, items in grouped.items():
        lines = [f"`{item['code']}`" for item in items]
        value = "\n".join(lines)
        if len(value) > 1024:
            # Truncate cleanly if an event has an unusually massive batch of codes
            value = value[:1000] + "\n... (additional codes truncated)"
        embed.add_field(
            name=f"{event_name} ({len(items)} code{'s' if len(items) != 1 else ''})",
            value=value,
            inline=False,
        )
    embed.set_footer(text="Keep your reward codes private • lego-master")
    return embed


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

        grouped = group_rewards_by_event(rewards)
        embeds: list[discord.Embed] = []
        # Split into chunks of up to 10 fields per embed (Discord limit is 25; 10 is clean & readable)
        event_items = list(grouped.items())
        for idx in range(0, len(event_items), 10):
            chunk_rewards = [r for _, rows in event_items[idx : idx + 10] for r in rows]
            chunk_title = title if idx == 0 else f"{title} (cont.)"
            embeds.append(build_rewards_embed(cid, ign, chunk_rewards, title=chunk_title))

        from bot.cogs.redeemer import ClaimRedeemButtonView

        redeem_view = ClaimRedeemButtonView(
            bot=self,
            owner_id=discord_id,
            codes=[str(r["code"]) for r in rewards],
        )

        try:
            for idx, embed in enumerate(embeds):
                if idx == len(embeds) - 1:
                    await user.send(embed=embed, view=redeem_view)
                else:
                    await user.send(embed=embed)
        except discord.Forbidden:
            return False, "DMs are disabled for this user."
        except discord.HTTPException as exc:
            return False, f"Failed to send DM: {exc}"

        await self.service.mark_rewards_delivered(
            rewards,
            actor=actor,
            target_cid=cid,
            action=mark_action,
        )
        return True, f"Sent {len(rewards)} reward code(s) via DM."
