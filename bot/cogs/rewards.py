"""User reward claiming cog (!claim / /claim)."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.client import LegoMasterBot, build_rewards_embed


class RewardsCog(commands.Cog, name="Rewards"):
    """Allows verified users to check and claim pending code rewards."""

    def __init__(self, bot: LegoMasterBot) -> None:
        self.bot = bot

    @commands.command(name="claim", aliases=["rewards", "codes"])
    async def claim_prefix(self, ctx: commands.Context) -> None:
        """Check if you have any available reward codes and receive them via DM."""
        user, pending = await self.bot.service.get_pending_rewards_for_discord(ctx.author.id)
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

        if not pending:
            embed = discord.Embed(
                title="No Rewards Available",
                description=f"There are currently no unclaimed reward codes for CID `{user['cid']}`.",
                color=discord.Color.light_grey(),
            )
            await ctx.send(embed=embed)
            return

        ok, detail = await self.bot.send_rewards_dm(
            discord_id=ctx.author.id,
            cid=user["cid"],
            ign=user["ign"],
            rewards=pending,
            title="🎁 Your Claimed Reward Codes",
            actor=f"{ctx.author} ({ctx.author.id})",
            mark_action="rewards_claimed",
        )
        if ctx.guild is not None:
            if ok:
                await ctx.send(
                    f"{ctx.author.mention} 🎁 Found **{len(pending)}** reward code(s)! I've sent them to your DMs."
                )
            else:
                await ctx.send(
                    f"{ctx.author.mention} You have **{len(pending)}** reward code(s) waiting, "
                    f"but I couldn't DM you ({detail}). Please enable DMs and run `{self.bot.settings.command_prefix}claim` again."
                )
        elif not ok:
            await ctx.send(f"Could not deliver rewards: {detail}")

    @app_commands.command(name="claim", description="Check for and claim any available reward codes for your CID")
    async def claim_slash(self, interaction: discord.Interaction) -> None:
        user, pending = await self.bot.service.get_pending_rewards_for_discord(interaction.user.id)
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

        if not pending:
            embed = discord.Embed(
                title="No Rewards Available",
                description=f"There are currently no unclaimed reward codes for CID `{user['cid']}`.",
                color=discord.Color.light_grey(),
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        from bot.cogs.redeemer import ClaimRedeemButtonView

        redeem_view = ClaimRedeemButtonView(
            bot=self.bot,
            owner_id=interaction.user.id,
            codes=[str(r["code"]) for r in pending],
        )
        # Deliver ephemerally right inside the slash interaction so DMs don't even have to be open
        embed = build_rewards_embed(
            cid=user["cid"],
            ign=user["ign"],
            rewards=pending,
            title="🎁 Your Claimed Reward Codes",
        )
        await interaction.response.send_message(embed=embed, view=redeem_view, ephemeral=True)
        await self.bot.service.mark_rewards_delivered(
            pending,
            actor=f"{interaction.user} ({interaction.user.id})",
            target_cid=user["cid"],
            action="rewards_claimed",
        )


async def setup(bot: LegoMasterBot) -> None:
    await bot.add_cog(RewardsCog(bot))
