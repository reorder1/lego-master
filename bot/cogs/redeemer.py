"""Discord cog for human-solved Ragnarok M: Eternal Love gift code redemption."""

from __future__ import annotations

import io
import logging
import re
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.client import LegoMasterBot
from bot.redeemer import (
    DEFAULT_SERVER_ID,
    OFFICIAL_PORTAL_URL,
    SERVERS,
    RedeemerNetworkError,
    get_server_name,
)

logger = logging.getLogger(__name__)

_SERVER_CHOICES = [
    app_commands.Choice(name=name, value=server_id)
    for server_id, name in SERVERS.items()
]


def parse_redeem_codes(raw: str) -> list[str]:
    """Split gift codes separated by whitespace, commas, semicolons, or newlines."""
    tokens = re.split(r"[\s,;]+", raw.strip())
    seen: set[str] = set()
    codes: list[str] = []
    for token in tokens:
        cleaned = token.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        codes.append(cleaned)
    return codes


def _captcha_file(image_bytes: bytes, content_type: str) -> discord.File:
    ext = "png"
    lowered = content_type.lower()
    if "jpeg" in lowered or "jpg" in lowered:
        ext = "jpg"
    elif "gif" in lowered:
        ext = "gif"
    elif "webp" in lowered:
        ext = "webp"
    # Always use filename="captcha.png" so attachment://captcha.png matches cleanly in Discord embeds
    _ = ext
    return discord.File(io.BytesIO(image_bytes), filename="captcha.png")


class CaptchaSubmitModal(discord.ui.Modal, title="Enter Verification Code"):
    """Modal prompting the human user to type the characters shown in the CAPTCHA image."""

    captcha_input = discord.ui.TextInput(
        label="Verification Code (from CAPTCHA image)",
        placeholder="Type the characters shown in the image",
        min_length=1,
        max_length=16,
        required=True,
    )

    def __init__(self, session_view: RedeemSessionView) -> None:
        super().__init__()
        self.session_view = session_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # Defer immediately before hitting party.xd.com so the 3s interaction window never times out
        await interaction.response.defer()
        await self.session_view.handle_captcha_submission(
            interaction, str(self.captcha_input.value)
        )


class RedeemSessionView(discord.ui.View):
    """Interactive Discord view walking a single user through one or more gift codes."""

    def __init__(
        self,
        bot: LegoMasterBot,
        owner_id: int,
        cid: str,
        ign: str,
        server_id: str,
        codes: list[str],
        challenge_id: str,
        timeout: float | None = 600,
    ) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.owner_id = owner_id
        self.cid = cid
        self.ign = ign
        self.server_id = server_id
        self.codes = codes
        self.current_idx = 0
        self.challenge_id = challenge_id
        self.results: list[dict[str, Any]] = []
        self.notice: str = ""

        # Only offer Skip Code when more than one code is queued
        if len(codes) <= 1:
            self.remove_item(self.skip_button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the user who started this redemption session can interact with it.",
                ephemeral=True,
            )
            return False
        return True

    def _status_mark(self, status: str) -> str:
        return {
            "ok": "✓",
            "skip": "≡",
            "skipped": "⏭",
            "captcha": "⚠️",
            "fail": "✗",
            "error": "✗",
        }.get(status, "•")

    def build_embed(self) -> discord.Embed:
        code = self.codes[self.current_idx]
        server_name = get_server_name(self.server_id)
        desc_lines = [
            f"Read the verification image below and click **Enter Verification Code** to redeem on the [official portal]({OFFICIAL_PORTAL_URL}).",
        ]
        if self.notice:
            desc_lines.append("")
            desc_lines.append(self.notice)

        embed = discord.Embed(
            title=f"⚔️ Redeem Gift Code ({self.current_idx + 1}/{len(self.codes)})",
            description="\n".join(desc_lines),
            color=discord.Color.orange() if self.notice else discord.Color.blurple(),
        )
        embed.add_field(name="CID", value=f"`{self.cid}`", inline=True)
        embed.add_field(name="IGN", value=f"**{self.ign}**", inline=True)
        embed.add_field(name="Server", value=f"{server_name} (`{self.server_id}`)", inline=True)
        embed.add_field(name="Current Gift Code", value=f"`{code}`", inline=False)

        if self.results:
            summary_lines = [
                f"{self._status_mark(r['status'])} `{r['code']}` — {r['message'][:80]}"
                for r in self.results[-6:]
            ]
            embed.add_field(
                name=f"Completed ({len(self.results)}/{len(self.codes)})",
                value="\n".join(summary_lines)[:1024],
                inline=False,
            )

        embed.set_image(url="attachment://captcha.png")
        embed.set_footer(text="Human-solved verification • lego-master")
        return embed

    def build_summary_embed(self, cancelled: bool = False) -> discord.Embed:
        ok_count = sum(1 for r in self.results if r["status"] == "ok")
        skip_count = sum(1 for r in self.results if r["status"] in {"skip", "skipped"})
        fail_items = [r for r in self.results if r["status"] in {"fail", "error", "captcha"}]

        if cancelled:
            title = "Redemption Cancelled"
            color = discord.Color.light_grey()
        elif fail_items and ok_count == 0:
            title = "Redemption Finished (Issues Found)"
            color = discord.Color.red()
        elif fail_items:
            title = "Redemption Finished (Partial Success)"
            color = discord.Color.orange()
        else:
            title = "✅ Redemption Complete"
            color = discord.Color.green()

        server_name = get_server_name(self.server_id)
        embed = discord.Embed(
            title=title,
            description=(
                f"CID: `{self.cid}` • IGN: **{self.ign}** • Server: **{server_name}**\n"
                f"✓ Redeemed: **{ok_count}** • ≡ Skipped/Already Claimed: **{skip_count}** • ✗ Failed: **{len(fail_items)}**"
            ),
            color=color,
        )
        if self.results:
            lines = [
                f"{self._status_mark(r['status'])} `{r['code']}` — {r['message'] or r['status']}"
                for r in self.results
            ]
            joined = "\n".join(lines)
            if len(joined) > 1024:
                joined = joined[:1000] + "\n... (truncated)"
            embed.add_field(name="Results", value=joined, inline=False)

        if fail_items:
            manual = "\n".join(f"{self.cid}  {r['code']}" for r in fail_items)
            embed.add_field(
                name="Manual Fallback (CID + Code)",
                value=f"```\n{manual[:980]}\n```\nRedeem manually at {OFFICIAL_PORTAL_URL}",
                inline=False,
            )

        embed.set_footer(text="Rewards arrive via in-game mail • lego-master")
        return embed

    async def _advance_or_finish(self, interaction: discord.Interaction) -> None:
        if self.current_idx >= len(self.codes):
            await interaction.edit_original_response(
                embed=self.build_summary_embed(),
                attachments=[],
                view=None,
            )
            self.stop()
            return

        try:
            challenge = await self.bot.redeemer.create_challenge(
                owner_key=f"discord:{self.owner_id}"
            )
        except RedeemerNetworkError as exc:
            self.results.append(
                {
                    "code": self.codes[self.current_idx],
                    "status": "error",
                    "message": str(exc),
                }
            )
            await interaction.edit_original_response(
                embed=self.build_summary_embed(),
                attachments=[],
                view=None,
            )
            self.stop()
            return

        self.challenge_id = challenge.challenge_id
        file = _captcha_file(challenge.image_bytes, challenge.content_type)
        await interaction.edit_original_response(
            embed=self.build_embed(),
            attachments=[file],
            view=self,
        )

    async def handle_captcha_submission(
        self, interaction: discord.Interaction, captcha_text: str
    ) -> None:
        code = self.codes[self.current_idx]
        try:
            result = await self.bot.redeemer.submit_challenge(
                challenge_id=self.challenge_id,
                owner_key=f"discord:{self.owner_id}",
                cid_raw=self.cid,
                server_id_raw=self.server_id,
                code_raw=code,
                captcha_raw=captcha_text,
                actor=f"{interaction.user} ({interaction.user.id})",
            )
        except ValueError as exc:
            self.notice = f"⚠️ {exc}"
            await self._advance_or_finish(interaction)
            return

        if result.status == "captcha":
            # Keep the same code index and show a fresh CAPTCHA image
            self.notice = (
                f"⚠️ Verification code incorrect or expired ({result.message or 'try again'}). "
                "Please enter the characters from the new image below."
            )
            await self._advance_or_finish(interaction)
            return

        self.notice = ""
        self.results.append(
            {
                "code": code,
                "status": result.status,
                "message": result.message or result.status,
            }
        )
        self.current_idx += 1
        await self._advance_or_finish(interaction)

    @discord.ui.button(
        label="Enter Verification Code",
        style=discord.ButtonStyle.primary,
        emoji="🔑",
    )
    async def enter_captcha_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        # Must NOT defer before send_modal
        await interaction.response.send_modal(CaptchaSubmitModal(self))

    @discord.ui.button(
        label="Refresh CAPTCHA",
        style=discord.ButtonStyle.secondary,
        emoji="🔄",
    )
    async def refresh_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.defer()
        self.notice = "🔄 Loaded a fresh verification image."
        await self._advance_or_finish(interaction)

    @discord.ui.button(label="Skip Code", style=discord.ButtonStyle.secondary)
    async def skip_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.defer()
        code = self.codes[self.current_idx]
        self.results.append(
            {
                "code": code,
                "status": "skipped",
                "message": "Skipped by user.",
            }
        )
        self.notice = ""
        self.current_idx += 1
        await self._advance_or_finish(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.build_summary_embed(cancelled=True),
            attachments=[],
            view=None,
        )
        self.stop()


class ClaimRedeemButtonView(discord.ui.View):
    """Button attached to !claim / /claim reward embeds to launch human-solved redemption."""

    def __init__(
        self,
        bot: LegoMasterBot,
        owner_id: int,
        codes: list[str],
        timeout: float | None = 3600,
    ) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.owner_id = owner_id
        self.codes = [c.strip() for c in codes if c.strip()]

    @discord.ui.button(
        label="Redeem Code(s)",
        style=discord.ButtonStyle.success,
        emoji="⚔️",
    )
    async def redeem_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the owner of these reward codes can redeem them.",
                ephemeral=True,
            )
            return
        if not self.codes:
            await interaction.response.send_message(
                "No reward codes are attached to this message.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        user = await self.bot.db.get_user_by_discord_id(interaction.user.id)
        if user is None:
            await interaction.followup.send(
                "You need to verify your CID first before redeeming codes.",
                ephemeral=True,
            )
            return

        server_id = user.get("server_id") or DEFAULT_SERVER_ID
        try:
            challenge = await self.bot.redeemer.create_challenge(
                owner_key=f"discord:{interaction.user.id}"
            )
        except RedeemerNetworkError as exc:
            await interaction.followup.send(
                f"❌ Could not load CAPTCHA from the official portal: {exc}\n"
                f"You can redeem manually at {OFFICIAL_PORTAL_URL}",
                ephemeral=True,
            )
            return

        view = RedeemSessionView(
            bot=self.bot,
            owner_id=interaction.user.id,
            cid=user["cid"],
            ign=user["ign"],
            server_id=server_id,
            codes=self.codes,
            challenge_id=challenge.challenge_id,
        )
        file = _captcha_file(challenge.image_bytes, challenge.content_type)
        await interaction.followup.send(
            embed=view.build_embed(),
            file=file,
            view=view,
            ephemeral=True,
        )


class RedeemerCog(commands.Cog, name="Redeemer"):
    """Commands for setting game server and redeeming gift codes with manual CAPTCHA."""

    def __init__(self, bot: LegoMasterBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="redeem",
        description="Redeem one or more gift codes on the official RO portal (manual CAPTCHA)",
    )
    @app_commands.describe(
        codes="Gift code(s) separated by spaces or commas",
        server="Game server (defaults to your saved server / Eternal Love)",
    )
    @app_commands.choices(server=_SERVER_CHOICES)
    async def redeem_slash(
        self,
        interaction: discord.Interaction,
        codes: str,
        server: app_commands.Choice[str] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        user = await self.bot.db.get_user_by_discord_id(interaction.user.id)
        if user is None:
            embed = discord.Embed(
                title="Verification Required",
                description=(
                    "You haven't verified your CID yet.\n"
                    "Please DM me your 10-digit CID directly or use `/link` first."
                ),
                color=discord.Color.orange(),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        code_list = parse_redeem_codes(codes)
        if not code_list:
            await interaction.followup.send(
                "❌ Please provide at least one gift code.", ephemeral=True
            )
            return

        server_id = server.value if server is not None else (user.get("server_id") or DEFAULT_SERVER_ID)
        try:
            challenge = await self.bot.redeemer.create_challenge(
                owner_key=f"discord:{interaction.user.id}"
            )
        except RedeemerNetworkError as exc:
            await interaction.followup.send(
                f"❌ Could not load CAPTCHA from the official portal: {exc}\n"
                f"You can redeem manually at {OFFICIAL_PORTAL_URL}",
                ephemeral=True,
            )
            return

        view = RedeemSessionView(
            bot=self.bot,
            owner_id=interaction.user.id,
            cid=user["cid"],
            ign=user["ign"],
            server_id=server_id,
            codes=code_list,
            challenge_id=challenge.challenge_id,
        )
        file = _captcha_file(challenge.image_bytes, challenge.content_type)
        await interaction.followup.send(
            embed=view.build_embed(),
            file=file,
            view=view,
            ephemeral=True,
        )

    @commands.command(name="redeem")
    async def redeem_prefix(self, ctx: commands.Context, *, codes_raw: str) -> None:
        """Redeem one or more gift codes with manual CAPTCHA verification."""
        if ctx.guild is not None:
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass

        user = await self.bot.db.get_user_by_discord_id(ctx.author.id)
        if user is None:
            msg = (
                "You haven't verified your CID yet. "
                f"DM me your 10-digit CID directly or use `{self.bot.settings.command_prefix}link <CID>` first."
            )
            if ctx.guild is not None:
                await ctx.send(f"{ctx.author.mention} {msg}", delete_after=15)
            else:
                await ctx.send(msg)
            return

        code_list = parse_redeem_codes(codes_raw)
        if not code_list:
            await ctx.send(f"Usage: `{self.bot.settings.command_prefix}redeem <code1> [code2 ...]`")
            return

        server_id = user.get("server_id") or DEFAULT_SERVER_ID
        try:
            challenge = await self.bot.redeemer.create_challenge(
                owner_key=f"discord:{ctx.author.id}"
            )
        except RedeemerNetworkError as exc:
            err = (
                f"❌ Could not load CAPTCHA from the official portal: {exc}\n"
                f"You can redeem manually at {OFFICIAL_PORTAL_URL}"
            )
            if ctx.guild is not None:
                await ctx.send(f"{ctx.author.mention} {err}", delete_after=20)
            else:
                await ctx.send(err)
            return

        view = RedeemSessionView(
            bot=self.bot,
            owner_id=ctx.author.id,
            cid=user["cid"],
            ign=user["ign"],
            server_id=server_id,
            codes=code_list,
            challenge_id=challenge.challenge_id,
        )
        file = _captcha_file(challenge.image_bytes, challenge.content_type)

        if ctx.guild is None:
            await ctx.send(embed=view.build_embed(), file=file, view=view)
            return

        try:
            await ctx.author.send(embed=view.build_embed(), file=file, view=view)
            await ctx.send(
                f"{ctx.author.mention} Sent your redemption prompt via DM!", delete_after=15
            )
        except discord.Forbidden:
            await ctx.send(
                f"{ctx.author.mention} I couldn't DM you. Please enable DMs or use `/redeem` right here!",
                delete_after=20,
            )

    @app_commands.command(
        name="server",
        description="Set your default Ragnarok M: Eternal Love server for code redemption",
    )
    @app_commands.describe(server="Select your server (default: Eternal Love)")
    @app_commands.choices(server=_SERVER_CHOICES)
    async def server_slash(
        self,
        interaction: discord.Interaction,
        server: app_commands.Choice[str],
    ) -> None:
        result = await self.bot.service.update_server_for_discord(
            discord_id=interaction.user.id,
            server_raw=server.value,
            actor=f"{interaction.user} ({interaction.user.id})",
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="Server Updated" if result.ok else "Could Not Update Server",
            description=result.message,
            color=color,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.command(name="server", aliases=["setserver"])
    async def server_prefix(self, ctx: commands.Context, *, server_name: str | None = None) -> None:
        """View or update your default server for gift code redemption."""
        if server_name is None or not server_name.strip():
            user = await self.bot.db.get_user_by_discord_id(ctx.author.id)
            current_id = (user.get("server_id") if user else None) or DEFAULT_SERVER_ID
            options = "\n".join(f"• **{name}** (`{sid}`)" for sid, name in SERVERS.items())
            embed = discord.Embed(
                title="Game Server Settings",
                description=(
                    f"Current server: **{get_server_name(current_id)}** (`{current_id}`)\n\n"
                    f"Available servers:\n{options}\n\n"
                    f"Update with `{self.bot.settings.command_prefix}server <name or id>` or `/server`."
                ),
                color=discord.Color.blurple(),
            )
            await ctx.send(embed=embed)
            return

        result = await self.bot.service.update_server_for_discord(
            discord_id=ctx.author.id,
            server_raw=server_name,
            actor=f"{ctx.author} ({ctx.author.id})",
        )
        color = discord.Color.green() if result.ok else discord.Color.red()
        embed = discord.Embed(
            title="Server Updated" if result.ok else "Could Not Update Server",
            description=result.message,
            color=color,
        )
        await ctx.send(embed=embed)


async def setup(bot: LegoMasterBot) -> None:
    await bot.add_cog(RedeemerCog(bot))
