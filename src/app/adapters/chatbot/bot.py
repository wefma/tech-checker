"""Start the Discord client and synchronize application commands."""

import logging
import os

import discord
from discord import app_commands

logger = logging.getLogger(__name__)


class TechCheckClient(discord.Client):
    """Host a Discord application command group."""

    def __init__(self, commands: app_commands.Group) -> None:
        """Register the supplied commands on the client."""
        super().__init__(
            intents=discord.Intents.none(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self._tree = app_commands.CommandTree(self)
        self._tree.add_command(commands)

    async def setup_hook(self) -> None:
        """Publish commands through discord.py's async startup hook."""
        try:
            commands = await self._tree.sync()
        except discord.DiscordException as exc:
            logger.error(
                "Discord command sync failed: application_id=%s error_type=%s status=%s code=%s",
                self.application_id,
                type(exc).__name__,
                exc.status if isinstance(exc, discord.HTTPException) else None,
                exc.code if isinstance(exc, discord.HTTPException) else None,
            )
            raise SystemExit(1) from None
        logger.info(
            "Synced global Discord commands for application %s: %s",
            self.application_id,
            ", ".join(command.name for command in commands),
        )


def run_discord_bot(commands: app_commands.Group) -> None:
    """Load the Bot token and start the client."""
    token = os.environ.get("DISCORD_API_KEY", "").strip()
    if not token:
        logger.error("Set DISCORD_API_KEY in .env.")
        raise SystemExit(1)

    try:
        TechCheckClient(commands).run(token, log_handler=None)
    except (OSError, discord.DiscordException) as exc:
        logger.error("Discord client failed: error_type=%s", type(exc).__name__)
        raise SystemExit(1) from None
