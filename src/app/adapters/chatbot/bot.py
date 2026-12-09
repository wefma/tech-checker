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
        commands = await self._tree.sync()
        logger.info(
            "Synced global Discord commands for application %s: %s",
            self.application_id,
            ", ".join(command.name for command in commands),
        )


def run_discord_bot(commands: app_commands.Group) -> None:
    """Load the Bot token and start the client."""
    token = os.environ.get("DISCORD_API_KEY", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_API_KEY in .env.")

    TechCheckClient(commands).run(token, root_logger=True)
