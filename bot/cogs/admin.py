"""Administrator commands for loading CIDs/IGNs, reverting links, and issuing code rewards."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.client import LegoMasterBot
from bot.services import parse_code_list, parse_rewards_csv, parse_users_csv


class AdminCog(commands.Cog, name="Admin"):
    """Admin-only commands for managing the user list and code rewards."""

    def __init__(self, bot: LegoMasterBot) -> None:
        self.bot = bot

    def _is_admin_ctx(self, ctx: commands.Context) -> bool:
        return self.bot.is_admin_user(ctx.author, ctx.guild)

    def _is_admin_inter(self, interaction: discord.Interaction) -> bool:
        return self.bot.is_admin_user(interaction.user, interaction.guild)

    async def _send_admin_denied(self, target: commands.Context | discord.Interaction) -> None:
        msg = "You do not have permission to use admin commands."
        if isinstance(target, discord.Interaction):
            await target.response.send_message(msg, ephemeral=True)
        else:
            await target.send(msg)

    # ------------------------------------------------------------------
    # Stats
    # ------------------------------------------------------------------

    @commands.command(name="stats")
    async def stats_prefix(self, ctx: commands.Context) -> None:
        """Show bot user and reward statistics."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        await ctx.send(embed=await self._stats_embed())

    @app_commands.command(name="admin_stats", description="[Admin] View lego-master user and reward stats")
    async def stats_slash(self, interaction: discord.Interaction) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        await interaction.response.send_message(embed=await self._stats_embed(), ephemeral=True)

    async def _stats_embed(self) -> discord.Embed:
        stats = await self.bot.db.get_stats()
        embed = discord.Embed(title="📊 lego-master Stats", color=discord.Color.blue())
        embed.add_field(name="Total CIDs", value=str(stats["total_users"]), inline=True)
        embed.add_field(name="Verified", value=str(stats["linked_users"]), inline=True)
        embed.add_field(name="Unverified", value=str(stats["unlinked_users"]), inline=True)
        embed.add_field(name="Pending Codes", value=str(stats["pending_rewards"]), inline=True)
        embed.add_field(name="Claimed Codes", value=str(stats["claimed_rewards"]), inline=True)
        embed.add_field(name="Database", value=stats["database"], inline=True)
        return embed

    # ------------------------------------------------------------------
    # Add / Upload CID + IGN
    # ------------------------------------------------------------------

    @commands.command(name="adduser")
    async def adduser_prefix(self, ctx: commands.Context, cid: str, *, ign: str) -> None:
        """Add or update a single CID and IGN."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        try:
            created, user = await self.bot.service.upsert_user(
                cid, ign, actor=f"{ctx.author} ({ctx.author.id})"
            )
            verb = "Added" if created else "Updated"
            await ctx.send(f"✅ {verb} CID `{user['cid']}` → IGN **{user['ign']}**.")
        except ValueError as exc:
            await ctx.send(f"❌ {exc}")

    @app_commands.command(name="admin_add_user", description="[Admin] Add or update a CID and matching IGN")
    @app_commands.describe(cid="User CID", ign="Matching in-game name")
    async def adduser_slash(self, interaction: discord.Interaction, cid: str, ign: str) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        try:
            created, user = await self.bot.service.upsert_user(
                cid, ign, actor=f"{interaction.user} ({interaction.user.id})"
            )
            verb = "Added" if created else "Updated"
            await interaction.response.send_message(
                f"✅ {verb} CID `{user['cid']}` → IGN **{user['ign']}**.", ephemeral=True
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)

    @commands.command(name="uploadusers")
    async def uploadusers_prefix(self, ctx: commands.Context) -> None:
        """Bulk upload CID,IGN entries by attaching a .csv/.txt file."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        if not ctx.message.attachments:
            await ctx.send("Please attach a CSV/TXT file with lines formatted as `CID,IGN`.")
            return
        raw = (await ctx.message.attachments[0].read()).decode("utf-8-sig", errors="replace")
        msg = await self._handle_upload_users(raw, actor=f"{ctx.author} ({ctx.author.id})")
        await ctx.send(msg)

    @app_commands.command(name="admin_upload_users", description="[Admin] Bulk upload CID,IGN list from CSV/TXT file")
    @app_commands.describe(file="CSV or TXT file with CID,IGN columns")
    async def uploadusers_slash(self, interaction: discord.Interaction, file: discord.Attachment) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        await interaction.response.defer(ephemeral=True)
        raw = (await file.read()).decode("utf-8-sig", errors="replace")
        msg = await self._handle_upload_users(raw, actor=f"{interaction.user} ({interaction.user.id})")
        await interaction.followup.send(msg, ephemeral=True)

    async def _handle_upload_users(self, raw_text: str, actor: str) -> str:
        entries, errors = parse_users_csv(raw_text)
        if not entries:
            return "❌ No valid user rows found.\n" + "\n".join(errors[:5])
        summary = await self.bot.service.bulk_upsert_users(entries, actor=actor)
        text = (
            f"✅ Processed **{summary['total']}** user row(s): "
            f"**{summary['created']}** added, **{summary['updated']}** updated."
        )
        if errors:
            text += f"\n⚠️ {len(errors)} row(s) skipped:\n" + "\n".join(errors[:5])
        return text

    # ------------------------------------------------------------------
    # Revert / Unlink CID
    # ------------------------------------------------------------------

    @commands.command(name="revert", aliases=["unlink"])
    async def revert_prefix(self, ctx: commands.Context, cid: str) -> None:
        """Manually revert a CID's Discord verification link."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        result = await self.bot.service.revert_cid_link(cid, actor=f"{ctx.author} ({ctx.author.id})")
        await ctx.send(f"{'✅' if result.ok else '❌'} {result.message}")

    @app_commands.command(name="admin_revert", description="[Admin] Manually revert/unlink a CID from its Discord user")
    @app_commands.describe(cid="CID to unlink")
    async def revert_slash(self, interaction: discord.Interaction, cid: str) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        result = await self.bot.service.revert_cid_link(
            cid, actor=f"{interaction.user} ({interaction.user.id})"
        )
        await interaction.response.send_message(
            f"{'✅' if result.ok else '❌'} {result.message}", ephemeral=True
        )

    # ------------------------------------------------------------------
    # Add / Upload / Send Reward Codes
    # ------------------------------------------------------------------

    @commands.command(name="addreward")
    async def addreward_prefix(self, ctx: commands.Context, cid: str, event: str, *, codes_raw: str) -> None:
        """Add one or more codes (comma/semicolon/newline separated) for a CID and event."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        codes = parse_code_list(codes_raw)
        try:
            created = await self.bot.service.add_rewards(
                cid, event, codes, created_by=f"{ctx.author} ({ctx.author.id})"
            )
            await ctx.send(
                f"✅ Added **{len(created)}** pending code(s) for CID `{created[0]['cid']}` "
                f"(Event: **{created[0]['event']}**)."
            )
        except ValueError as exc:
            await ctx.send(f"❌ {exc}")

    @app_commands.command(
        name="admin_add_reward",
        description="[Admin] Add one or more reward codes for a CID and event",
    )
    @app_commands.describe(
        cid="Target CID",
        event="Reason or event name for the reward",
        codes="One or more codes (separated by commas or semicolons)",
        send_now="If true and user is verified, DM the codes immediately",
    )
    async def addreward_slash(
        self,
        interaction: discord.Interaction,
        cid: str,
        event: str,
        codes: str,
        send_now: bool = False,
    ) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        await interaction.response.defer(ephemeral=True)
        code_list = parse_code_list(codes)
        try:
            created = await self.bot.service.add_rewards(
                cid, event, code_list, created_by=f"{interaction.user} ({interaction.user.id})"
            )
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return

        msg = (
            f"✅ Added **{len(created)}** code(s) for CID `{created[0]['cid']}` "
            f"(Event: **{created[0]['event']}**)."
        )
        if send_now:
            user = await self.bot.db.get_user_by_cid(created[0]["cid"])
            if user and user["discord_id"] is not None:
                ok, dm_info = await self.bot.send_rewards_dm(
                    discord_id=int(user["discord_id"]),
                    cid=user["cid"],
                    ign=user["ign"],
                    rewards=created,
                    title="🎁 New Reward Codes!",
                    actor=f"{interaction.user} ({interaction.user.id})",
                    mark_action="rewards_sent",
                )
                msg += f"\n{'📬' if ok else '⚠️'} {dm_info}"
            else:
                msg += "\n⏳ User is not verified yet — codes saved as pending for `!claim`."
        await interaction.followup.send(msg, ephemeral=True)

    @commands.command(name="uploadrewards")
    async def uploadrewards_prefix(self, ctx: commands.Context) -> None:
        """Bulk upload rewards from an attached CSV/TXT file (CID,Event,Code)."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        if not ctx.message.attachments:
            await ctx.send(
                "Please attach a CSV/TXT file formatted as `CID,Event,Code` "
                "(multiple rows per event or `;`-separated codes allowed)."
            )
            return
        raw = (await ctx.message.attachments[0].read()).decode("utf-8-sig", errors="replace")
        msg = await self._handle_upload_rewards(raw, actor=f"{ctx.author} ({ctx.author.id})")
        await ctx.send(msg)

    @app_commands.command(
        name="admin_upload_rewards",
        description="[Admin] Bulk upload reward codes from CSV/TXT (CID,Event,Code)",
    )
    @app_commands.describe(
        file="CSV or TXT file with CID,Event,Code columns",
        send_now="Attempt to DM newly uploaded codes immediately to verified users",
    )
    async def uploadrewards_slash(
        self,
        interaction: discord.Interaction,
        file: discord.Attachment,
        send_now: bool = False,
    ) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        await interaction.response.defer(ephemeral=True)
        raw = (await file.read()).decode("utf-8-sig", errors="replace")
        msg = await self._handle_upload_rewards(
            raw, actor=f"{interaction.user} ({interaction.user.id})", send_now=send_now
        )
        await interaction.followup.send(msg, ephemeral=True)

    async def _handle_upload_rewards(
        self, raw_text: str, actor: str, send_now: bool = False
    ) -> str:
        entries, parse_errors = parse_rewards_csv(raw_text)
        if not entries:
            return "❌ No valid reward rows found.\n" + "\n".join(parse_errors[:5])
        summary = await self.bot.service.bulk_add_rewards(entries, created_by=actor)
        text = f"✅ Uploaded **{summary['created_count']}** reward code(s)."

        if send_now and summary["created_rewards"]:
            by_cid: dict[str, list[dict]] = {}
            for r in summary["created_rewards"]:
                by_cid.setdefault(str(r["cid"]), []).append(r)
            sent_users = 0
            queued_users = 0
            for target_cid, rows in by_cid.items():
                user = await self.bot.db.get_user_by_cid(target_cid)
                if user and user["discord_id"] is not None:
                    ok, _ = await self.bot.send_rewards_dm(
                        discord_id=int(user["discord_id"]),
                        cid=user["cid"],
                        ign=user["ign"],
                        rewards=rows,
                        title="🎁 New Reward Codes!",
                        actor=actor,
                        mark_action="rewards_sent",
                    )
                    if ok:
                        sent_users += 1
                    else:
                        queued_users += 1
                else:
                    queued_users += 1
            text += f"\n📬 Delivered immediately to **{sent_users}** user(s); **{queued_users}** left pending for `!claim`."

        all_errors = parse_errors + summary["errors"]
        if all_errors:
            text += f"\n⚠️ {len(all_errors)} issue(s):\n" + "\n".join(all_errors[:5])
        return text

    @commands.command(name="sendrewards")
    async def sendrewards_prefix(self, ctx: commands.Context, cid: str | None = None) -> None:
        """Push pending reward codes via DM to one CID or all verified users with pending rewards."""
        if not self._is_admin_ctx(ctx):
            await self._send_admin_denied(ctx)
            return
        msg = await self._dispatch_pending_rewards(
            cid=cid, actor=f"{ctx.author} ({ctx.author.id})"
        )
        await ctx.send(msg)

    @app_commands.command(
        name="admin_send_rewards",
        description="[Admin] Send pending rewards via DM to a CID (or all verified users)",
    )
    @app_commands.describe(cid="Optional: specific CID to send to (leave empty for all)")
    async def sendrewards_slash(
        self, interaction: discord.Interaction, cid: str | None = None
    ) -> None:
        if not self._is_admin_inter(interaction):
            await self._send_admin_denied(interaction)
            return
        await interaction.response.defer(ephemeral=True)
        msg = await self._dispatch_pending_rewards(
            cid=cid, actor=f"{interaction.user} ({interaction.user.id})"
        )
        await interaction.followup.send(msg, ephemeral=True)

    async def _dispatch_pending_rewards(self, cid: str | None, actor: str) -> str:
        from bot.services import normalize_cid

        if cid:
            norm = normalize_cid(cid)
            user = await self.bot.db.get_user_by_cid(norm)
            if user is None:
                return f"❌ CID `{norm}` not found."
            if user["discord_id"] is None:
                return f"⏳ CID `{norm}` is not linked to a Discord user yet."
            pending = await self.bot.db.get_pending_rewards_for_cid(norm)
            if not pending:
                return f"ℹ️ No pending rewards for CID `{norm}`."
            ok, info = await self.bot.send_rewards_dm(
                discord_id=int(user["discord_id"]),
                cid=user["cid"],
                ign=user["ign"],
                rewards=pending,
                title="🎁 New Reward Codes!",
                actor=actor,
                mark_action="rewards_sent",
            )
            return f"{'✅' if ok else '❌'} CID `{norm}`: {info}"

        pending_all = await self.bot.db.list_rewards(status="pending", limit=2000)
        if not pending_all:
            return "ℹ️ There are no pending rewards to send."

        by_cid: dict[str, list[dict]] = {}
        for row in pending_all:
            by_cid.setdefault(str(row["cid"]), []).append(row)

        sent = 0
        skipped_unlinked = 0
        failed_dm = 0
        for target_cid, rows in by_cid.items():
            discord_id = rows[0].get("discord_id")
            if discord_id is None:
                skipped_unlinked += 1
                continue
            ok, _ = await self.bot.send_rewards_dm(
                discord_id=int(discord_id),
                cid=target_cid,
                ign=str(rows[0].get("ign") or ""),
                rewards=rows,
                title="🎁 New Reward Codes!",
                actor=actor,
                mark_action="rewards_sent",
            )
            if ok:
                sent += 1
            else:
                failed_dm += 1
        return (
            f"📬 Dispatched rewards to **{sent}** user(s). "
            f"(Unverified/skipped: {skipped_unlinked}, DM failed: {failed_dm})"
        )


async def setup(bot: LegoMasterBot) -> None:
    await bot.add_cog(AdminCog(bot))
