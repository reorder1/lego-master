"""User reward claiming cog (!claim / /claim)."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.client import (
    LegoMasterBot,
    batch_embeds_for_messages,
    build_claim_message_payloads,
    build_past_rewards_embeds,
    build_rewards_embeds,
)


class RewardsCog(commands.Cog, name="Rewards"):
    """Allows verified users to check and claim pending code rewards."""

    def __init__(self, bot: LegoMasterBot) -> None:
        self.bot = bot

    @commands.command(name="claim", aliases=["rewards", "codes"])
    async def claim_prefix(self, ctx: commands.Context) -> None:
        """Check if you have any available reward codes and receive them via DM."""
        if ctx.guild is not None:
            await ctx.send(
                f"{ctx.author.mention} Please use `/claim` instead in server channels (or DM me `{self.bot.settings.command_prefix}claim`).",
                delete_after=15,
            )
            return

        user, pending, claimed = await self.bot.service.get_rewards_for_discord(
            ctx.author.id
        )
        if user is None:
            embed = discord.Embed(
                title="Verification Required",
                description=(
                    "You haven't verified your CID yet.\n"
                    f"Please DM me your CID directly or use `{self.bot.settings.command_prefix}link <CID>` first."
                ),
                color=discord.Color.orange(),
            )
            await ctx.send(embed=embed)
            return

        if not pending and not claimed:
            embed = discord.Embed(
                title="No Rewards Available",
                description=f"There are currently no unclaimed reward codes for CID `{user['cid']}`.",
                color=discord.Color.light_grey(),
            )
            await ctx.send(embed=embed)
            return

        if not pending:
            past_embeds = build_past_rewards_embeds(
                cid=user["cid"],
                ign=user["ign"],
                claimed=claimed,
                has_new_rewards=False,
            )
            for batch in batch_embeds_for_messages(past_embeds):
                await ctx.send(embeds=batch)
            return

        ok, detail = await self.bot.send_rewards_dm(
            discord_id=ctx.author.id,
            cid=user["cid"],
            ign=user["ign"],
            rewards=pending,
            title="🎁 Your Claimed Reward Codes",
            actor=f"{ctx.author} ({ctx.author.id})",
            mark_action="rewards_claimed",
            past_rewards=claimed,
        )
        if not ok:
            await ctx.send(f"Could not deliver rewards: {detail}")

    @app_commands.command(
        name="claim",
        description="Claim available reward codes and view previously claimed codes for your CID",
    )
    async def claim_slash(self, interaction: discord.Interaction) -> None:
        user, pending, claimed = await self.bot.service.get_rewards_for_discord(
            interaction.user.id
        )
        if user is None:
            embed = discord.Embed(
                title="Verification Required",
                description=(
                    "You haven't verified your CID yet.\n"
                    "Please DM me your CID directly or use `/link` first."
                ),
                color=discord.Color.orange(),
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if not pending and not claimed:
            embed = discord.Embed(
                title="No Rewards Available",
                description=f"There are currently no unclaimed reward codes for CID `{user['cid']}`.",
                color=discord.Color.light_grey(),
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if not pending:
            past_embeds = build_past_rewards_embeds(
                cid=user["cid"],
                ign=user["ign"],
                claimed=claimed,
                has_new_rewards=False,
            )
            batches = batch_embeds_for_messages(past_embeds)
            await interaction.response.send_message(embeds=batches[0], ephemeral=True)
            for batch in batches[1:]:
                await interaction.followup.send(embeds=batch, ephemeral=True)
            return

        from bot.cogs.redeemer import ClaimRedeemButtonView

        redeem_view = ClaimRedeemButtonView(
            bot=self.bot,
            owner_id=interaction.user.id,
            codes=[str(r["code"]) for r in pending],
        )
        new_embeds = build_rewards_embeds(
            cid=user["cid"],
            ign=user["ign"],
            rewards=pending,
            title="🎁 Your Claimed Reward Codes",
        )
        past_embeds = (
            build_past_rewards_embeds(
                cid=user["cid"],
                ign=user["ign"],
                claimed=claimed,
                has_new_rewards=True,
            )
            if claimed
            else []
        )
        payloads = build_claim_message_payloads(new_embeds, past_embeds)

        # Deliver ephemerally right inside the slash interaction so DMs don't even have to be open
        first_batch, first_attach_view = payloads[0]
        if first_attach_view:
            await interaction.response.send_message(
                embeds=first_batch, view=redeem_view, ephemeral=True
            )
        else:
            await interaction.response.send_message(embeds=first_batch, ephemeral=True)

        for batch, attach_view in payloads[1:]:
            if attach_view:
                await interaction.followup.send(
                    embeds=batch, view=redeem_view, ephemeral=True
                )
            else:
                await interaction.followup.send(embeds=batch, ephemeral=True)

        await self.bot.service.mark_rewards_delivered(
            pending,
            actor=f"{interaction.user} ({interaction.user.id})",
            target_cid=user["cid"],
            action="rewards_claimed",
        )


async def setup(bot: LegoMasterBot) -> None:
    await bot.add_cog(RewardsCog(bot))
