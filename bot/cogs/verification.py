"""User CID verification and IGN update cog."""

from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from bot.client import LegoMasterBot
from bot.services import MAX_IGN_LENGTH

logger = logging.getLogger(__name__)

# Looks like a single CID token (no spaces, not starting with common bot prefix)
_CID_CANDIDATE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{1,63}$")


class UpdateIGNModal(discord.ui.Modal, title="Update Your IGN"):
    """Modal allowing a verified user to update their in-game name."""

    ign_input = discord.ui.TextInput(
        label="New IGN",
        placeholder="Enter your updated in-game name",
        min_length=1,
        max_length=MAX_IGN_LENGTH,
        required=True,
    )

    def __init__(self, bot: LegoMasterBot, current_ign: str = "") -> None:
        super().__init__()
        if current_ign:
            self.ign_input.default = current_ign
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        result = await self.bot.service.update_ign_for_discord(
            discord_id=interaction.user.id,
            new_ign_raw=str(self.ign_input.value),
            actor=f"{interaction.user} ({interaction.user.id})",
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="IGN Updated" if result.ok else "Could Not Update IGN",
            description=result.message,
            color=color,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class UpdateIGNView(discord.ui.View):
    """Persistent-style button attached to verification confirmation messages."""

    def __init__(self, bot: LegoMasterBot, current_ign: str = "", timeout: float | None = 3600) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.current_ign = current_ign

    @discord.ui.button(label="Update IGN", style=discord.ButtonStyle.primary, emoji="✏️")
    async def update_ign_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        user = await self.bot.db.get_user_by_discord_id(interaction.user.id)
        if user is None:
            await interaction.response.send_message(
                "You need to verify a CID first before updating your IGN.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(UpdateIGNModal(self.bot, current_ign=user["ign"]))


class ConfirmWithNewIGNModal(discord.ui.Modal, title="Enter Your Exact IGN"):
    """Modal shown during linking when the user chooses to rename an incorrect IGN."""

    ign_input = discord.ui.TextInput(
        label="Exact IGN (for recording)",
        placeholder="Enter your exact in-game name as it appears in game",
        min_length=1,
        max_length=MAX_IGN_LENGTH,
        required=True,
    )

    def __init__(self, bot: LegoMasterBot, cog: VerificationCog, cid: str, current_ign: str = "") -> None:
        super().__init__()
        if current_ign:
            self.ign_input.default = current_ign
        self.bot = bot
        self.cog = cog
        self.cid = cid

    async def on_submit(self, interaction: discord.Interaction) -> None:
        result = await self.bot.service.claim_cid(
            cid_raw=self.cid,
            discord_id=interaction.user.id,
            discord_tag=str(interaction.user),
            new_ign_raw=str(self.ign_input.value),
        )
        if result.ok and result.user is not None:
            await self.bot.assign_verified_role(interaction.user.id)
            embed = await self.cog._build_verified_embed(
                cid=result.user["cid"],
                ign=result.user["ign"],
                message=(
                    f"{result.message}\n"
                    f"Recorded your exact IGN as **{result.user['ign']}**.\n\n"
                    "This match is **one-time** (contact an admin if it ever needs to be reverted).\n"
                    f"You can also type `{self.bot.settings.command_prefix}claim` anytime to check for reward codes!"
                ),
            )
            view = UpdateIGNView(self.bot, current_ign=result.user["ign"])
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            embed = discord.Embed(
                title="Verification Failed",
                description=result.message,
                color=discord.Color.red(),
            )
            await interaction.response.edit_message(embed=embed, view=None)


class ConfirmLinkView(discord.ui.View):
    """Confirmation step during CID linking: keep current IGN, rename with exact IGN, or cancel."""

    def __init__(
        self,
        bot: LegoMasterBot,
        cog: VerificationCog,
        owner_id: int,
        cid: str,
        current_ign: str,
        timeout: float | None = 600,
    ) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.cog = cog
        self.owner_id = owner_id
        self.cid = cid
        self.current_ign = current_ign

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the user claiming this CID can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="IGN is Correct — Confirm Link", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        result = await self.bot.service.claim_cid(
            cid_raw=self.cid,
            discord_id=interaction.user.id,
            discord_tag=str(interaction.user),
        )
        if result.ok and result.user is not None:
            await self.bot.assign_verified_role(interaction.user.id)
            embed = await self.cog._build_verified_embed(
                cid=result.user["cid"],
                ign=result.user["ign"],
                message=(
                    f"{result.message}\n\n"
                    "This match is **one-time** (contact an admin if it ever needs to be reverted).\n"
                    f"You can also type `{self.bot.settings.command_prefix}claim` anytime to check for reward codes!"
                ),
            )
            view = UpdateIGNView(self.bot, current_ign=result.user["ign"])
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            embed = discord.Embed(
                title="Verification Failed",
                description=result.message,
                color=discord.Color.red(),
            )
            await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Rename IGN & Link", style=discord.ButtonStyle.primary, emoji="✏️")
    async def rename_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(
            ConfirmWithNewIGNModal(self.bot, self.cog, cid=self.cid, current_ign=self.current_ign)
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = discord.Embed(
            title="Linking Cancelled",
            description=f"No changes were made. Send your CID again whenever you're ready to verify.",
            color=discord.Color.light_grey(),
        )
        await interaction.response.edit_message(embed=embed, view=None)


class VerificationCog(commands.Cog, name="Verification"):
    """Handles one-time CID claiming and optional IGN updates."""

    def __init__(self, bot: LegoMasterBot) -> None:
        self.bot = bot

    async def _build_verified_embed(self, cid: str, ign: str, message: str) -> discord.Embed:
        embed = discord.Embed(
            title="✅ CID Verified",
            description=message,
            color=discord.Color.green(),
        )
        embed.add_field(name="CID", value=f"`{cid}`", inline=True)
        embed.add_field(name="IGN", value=f"**{ign}**", inline=True)
        embed.set_footer(
            text=f"Want to change your IGN later? Click 'Update IGN' or use {self.bot.settings.command_prefix}ign <new_ign>"
        )
        return embed

    async def _process_claim(
        self, user: discord.abc.User, cid_raw: str
    ) -> tuple[discord.Embed, discord.ui.View | None]:
        preview = await self.bot.service.preview_cid_claim(
            cid_raw=cid_raw,
            discord_id=user.id,
        )
        if preview.ok and preview.user is not None:
            cid = preview.user["cid"]
            ign = preview.user["ign"]
            embed = discord.Embed(
                title="Confirm Your CID & IGN",
                description=(
                    f"We found CID `{cid}` in our records!\n\n"
                    "Please check if the recorded **IGN** below is correct:\n"
                    "• If it matches your exact in-game name, click **IGN is Correct — Confirm Link**.\n"
                    "• If it is incorrect, click **Rename IGN & Link** and enter your **exact IGN** for recording."
                ),
                color=discord.Color.blurple(),
            )
            embed.add_field(name="CID", value=f"`{cid}`", inline=True)
            embed.add_field(name="Recorded IGN", value=f"**{ign}**", inline=True)
            embed.set_footer(text="This match is one-time once confirmed.")
            view = ConfirmLinkView(
                bot=self.bot,
                cog=self,
                owner_id=user.id,
                cid=cid,
                current_ign=ign,
            )
            return embed, view

        embed = discord.Embed(
            title="Verification Failed",
            description=preview.message,
            color=discord.Color.red(),
        )
        return embed, None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Allow users to simply DM their CID directly to the bot without needing a command prefix."""
        if message.author.bot:
            return
        if message.guild is not None:
            return
        content = message.content.strip()
        if not content or content.startswith(self.bot.settings.command_prefix):
            return
        if not _CID_CANDIDATE_RE.match(content):
            return

        # Only treat bare DM text as a CID claim if the user isn't already verified
        existing = await self.bot.db.get_user_by_discord_id(message.author.id)
        if existing is not None:
            return

        embed, view = await self._process_claim(message.author, content)
        if view is not None:
            await message.channel.send(embed=embed, view=view)
        else:
            await message.channel.send(embed=embed)

    @commands.command(name="link", aliases=["verify", "claimcid"])
    async def link_prefix(self, ctx: commands.Context, cid: str) -> None:
        """Link and verify your Discord account to your CID (one-time)."""
        # If invoked in a public guild channel, try to delete the message to keep CIDs private
        if ctx.guild is not None:
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass

        embed, view = await self._process_claim(ctx.author, cid)
        if ctx.guild is None:
            if view is not None:
                await ctx.send(embed=embed, view=view)
            else:
                await ctx.send(embed=embed)
            return

        try:
            if view is not None:
                await ctx.author.send(embed=embed, view=view)
            else:
                await ctx.author.send(embed=embed)
            await ctx.send(f"{ctx.author.mention} I've sent your verification result via DM!", delete_after=15)
        except discord.Forbidden:
            await ctx.send(
                f"{ctx.author.mention} Please enable DMs or message me directly with your CID to verify privately.",
                delete_after=15,
            )

    @app_commands.command(name="link", description="Link and verify your Discord account to your CID (one-time)")
    @app_commands.describe(cid="Your assigned CID")
    async def link_slash(self, interaction: discord.Interaction, cid: str) -> None:
        embed, view = await self._process_claim(interaction.user, cid)
        if view is not None:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.command(name="ign", aliases=["setign", "updateign"])
    async def ign_prefix(self, ctx: commands.Context, *, new_ign: str) -> None:
        """Update your in-game name (IGN) for your verified CID."""
        result = await self.bot.service.update_ign_for_discord(
            discord_id=ctx.author.id,
            new_ign_raw=new_ign,
            actor=f"{ctx.author} ({ctx.author.id})",
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="IGN Updated" if result.ok else "Could Not Update IGN",
            description=result.message,
            color=color,
        )
        await ctx.send(embed=embed)

    @app_commands.command(name="ign", description="Update your IGN for your verified CID")
    @app_commands.describe(new_ign="Your new in-game name")
    async def ign_slash(self, interaction: discord.Interaction, new_ign: str) -> None:
        result = await self.bot.service.update_ign_for_discord(
            discord_id=interaction.user.id,
            new_ign_raw=new_ign,
            actor=f"{interaction.user} ({interaction.user.id})",
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="IGN Updated" if result.ok else "Could Not Update IGN",
            description=result.message,
            color=color,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.command(name="profile", aliases=["me", "whoami"])
    async def profile_prefix(self, ctx: commands.Context) -> None:
        """View your linked CID, IGN, and unclaimed reward count."""
        embed, view = await self._build_profile(ctx.author.id)
        if ctx.guild is not None:
            try:
                await ctx.author.send(embed=embed, view=view) if view else await ctx.author.send(embed=embed)
                await ctx.send(f"{ctx.author.mention} Sent your profile via DM!", delete_after=15)
            except discord.Forbidden:
                await ctx.send(f"{ctx.author.mention} Please enable DMs to view your profile privately.", delete_after=15)
        else:
            await ctx.send(embed=embed, view=view) if view else await ctx.send(embed=embed)

    @app_commands.command(name="profile", description="View your linked CID, IGN, and unclaimed reward count")
    async def profile_slash(self, interaction: discord.Interaction) -> None:
        embed, view = await self._build_profile(interaction.user.id)
        if view is not None:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    async def _build_profile(self, discord_id: int) -> tuple[discord.Embed, UpdateIGNView | None]:
        user, pending = await self.bot.service.get_pending_rewards_for_discord(discord_id)
        if user is None:
            embed = discord.Embed(
                title="Not Verified Yet",
                description=(
                    "Your Discord account is not linked to a CID yet.\n"
                    f"DM me your CID directly or use `{self.bot.settings.command_prefix}link <CID>`."
                ),
                color=discord.Color.orange(),
            )
            return embed, None

        from bot.redeemer import DEFAULT_SERVER_ID, get_server_name

        server_name = get_server_name(user.get("server_id") or DEFAULT_SERVER_ID)
        embed = discord.Embed(title="Your Profile", color=discord.Color.blurple())
        embed.add_field(name="CID", value=f"`{user['cid']}`", inline=True)
        embed.add_field(name="IGN", value=f"**{user['ign']}**", inline=True)
        embed.add_field(name="Server", value=server_name, inline=True)
        embed.add_field(name="Pending Rewards", value=f"{len(pending)} code(s)", inline=True)
        if user.get("verified_at"):
            embed.set_footer(text=f"Verified at {user['verified_at']}")
        return embed, UpdateIGNView(self.bot, current_ign=user["ign"])

    @commands.command(name="unlink")
    async def unlink_prefix(self, ctx: commands.Context, cid: str | None = None) -> None:
        """Unlink your own CID (only the Discord account that previously linked it can unlink)."""
        result = await self.bot.service.unlink_own_cid(
            discord_id=ctx.author.id,
            actor=f"{ctx.author} ({ctx.author.id})",
            cid_raw=cid,
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="Account Unlinked" if result.ok else "Could Not Unlink Account",
            description=result.message,
            color=color,
        )
        if ctx.guild is not None:
            try:
                await ctx.author.send(embed=embed)
                await ctx.send(
                    f"{ctx.author.mention} Sent your unlink result via DM.",
                    delete_after=15,
                )
            except discord.Forbidden:
                await ctx.send(embed=embed, delete_after=20)
        else:
            await ctx.send(embed=embed)

    @app_commands.command(
        name="unlink",
        description="Unlink your own CID (only the previous linker can unlink)",
    )
    @app_commands.describe(cid="Optional: your linked CID (leave blank to unlink your current CID)")
    async def unlink_slash(self, interaction: discord.Interaction, cid: str | None = None) -> None:
        result = await self.bot.service.unlink_own_cid(
            discord_id=interaction.user.id,
            actor=f"{interaction.user} ({interaction.user.id})",
            cid_raw=cid,
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="Account Unlinked" if result.ok else "Could Not Unlink Account",
            description=result.message,
            color=color,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: LegoMasterBot) -> None:
    await bot.add_cog(VerificationCog(bot))
