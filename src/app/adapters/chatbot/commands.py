"""Declare the Tech Checker slash commands and handle their interactions."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import TypedDict

import discord
from discord import app_commands

from app.config import Message
from app.use_cases.preflight import Preflight, Session
from app.use_cases.techcheck import CheckResult

logger = logging.getLogger(__name__)

type CheckStream = Callable[[str], CheckResult]


class _Response(TypedDict, total=False):
    content: str
    embed: discord.Embed


class TechCheckCommands(app_commands.Group, name="techcheck", guild_only=True):
    """Expose stream validation and the preflight workflow on Discord."""

    def __init__(
        self,
        *,
        check: CheckStream,
        messages: Mapping[str, Message],
        preflight: Preflight,
    ) -> None:
        """Bind use cases and apply the configured bilingual descriptions."""
        super().__init__(description=messages["command_description"].text)
        self._check = check
        self._messages = messages
        self._preflight = preflight
        for command in self.commands:
            if isinstance(command, app_commands.Group):
                continue
            description_key = command.name.replace("-", "_") + "_description"
            command.description = messages[description_key].text
            app_commands.describe(
                **{
                    parameter.name: app_commands.locale_str(
                        messages[f"{parameter.name}_description"].text
                    )
                    for parameter in command.parameters
                }
            )(command)

    @app_commands.command(name="help")
    async def _help(self, interaction: discord.Interaction) -> None:
        # discord.py requires a coroutine to send the slash command response.
        await interaction.response.send_message(
            **self._response("help"), ephemeral=True
        )

    @app_commands.command(name="check")
    async def _techcheck(
        self, interaction: discord.Interaction, url: str
    ) -> None:
        # discord.py requires a coroutine for slash command callbacks.
        result = self._check(url)
        await interaction.response.send_message(**self._response(result))

    @app_commands.command(name="start")
    async def _start(self, interaction: discord.Interaction, url: str) -> None:
        # discord.py requires a coroutine to send the slash command response.
        key = self._preflight.start(self._session(interaction), url)
        await interaction.response.send_message(**self._response(key))

    @app_commands.command(name="monitor")
    async def _monitor(self, interaction: discord.Interaction) -> None:
        # Acknowledge the command before waiting for the measurement windows.
        session = self._session(interaction)
        key, run = self._preflight.begin_monitor(session)
        if run is None:
            await interaction.response.send_message(**self._response(key), ephemeral=True)
            return
        result = None
        try:
            await interaction.response.send_message(**self._response(key))
            result = await asyncio.to_thread(self._preflight.measure, run)
        except asyncio.CancelledError:
            self._preflight.finish_monitor(session, run, None)
            raise
        except (discord.HTTPException, OSError, RuntimeError, ValueError):
            logger.exception("Preflight monitor measurement failed.")
            if not interaction.response.is_done():
                self._preflight.finish_monitor(session, run, None)
                raise

        key = self._preflight.finish_monitor(session, run, result)
        if key is not None:
            details = result.details if result is not None else ""
            await interaction.edit_original_response(**self._response(key, details))

    @app_commands.command(name="cpu")
    async def _cpu(
        self, interaction: discord.Interaction, percent: app_commands.Range[float, 0, 100]
    ) -> None:
        # discord.py requires a coroutine to send the slash command response.
        key = self._preflight.submit_cpu(self._session(interaction), percent)
        await interaction.response.send_message(**self._response(key))

    @app_commands.command(name="cancel")
    async def _cancel(self, interaction: discord.Interaction) -> None:
        # discord.py requires a coroutine to publish the cancellation notice.
        key = self._preflight.cancel(self._session(interaction))
        await interaction.response.send_message(
            **self._response(key), ephemeral=key == "preflight_wrong_step"
        )

    def _response(self, key: str, details: str = "") -> _Response:
        message = self._messages[key]
        text = f"{message.text}\n\n{details}" if details else message.text
        if message.embed_color is not None:
            return {
                "embed": discord.Embed(
                    description=text, color=message.embed_color
                )
            }
        return {"content": text}

    @staticmethod
    def _session(interaction: discord.Interaction) -> Session:
        channel_id = interaction.channel_id
        if channel_id is None:
            raise ValueError("A preflight command requires a channel.")
        return channel_id, interaction.user.id

