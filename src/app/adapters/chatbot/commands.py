"""Declare the Tech Checker slash commands and handle their interactions."""

import asyncio
import logging
from collections.abc import Callable

import discord
from discord import app_commands

from app.use_cases.techcheck_workflow import MeasurementUnavailableError, Session, TechCheckWorkflow
from app.use_cases.techcheck import CheckResult

from .message import CommandDescriptions, Response
from .message.response import Language

logger = logging.getLogger(__name__)

# Discord: "Interaction tokens are valid for 15 minutes"
# https://docs.discord.com/developers/interactions/receiving-and-responding#followup-messages
# Stop waiting after 14 minutes to leave one minute for the follow-up.
_MONITOR_RESPONSE_TIMEOUT_SECONDS = 14 * 60

type CheckStream = Callable[[str], CheckResult]


class TechCheckCommands(app_commands.Group, name="techcheck", guild_only=True):
    """Expose stream validation and the Tech Check workflow on Discord."""

    def __init__(
        self,
        *,
        check: CheckStream,
        descriptions: CommandDescriptions,
        responses: Response,
        workflow: TechCheckWorkflow,
    ) -> None:
        """Bind use cases and apply the configured bilingual descriptions."""
        super().__init__(description=descriptions.text())
        self._check = check
        self._responses = responses
        self._session_responses: dict[Session, Response] = {}
        self._workflow = workflow
        for command in self.commands:
            if isinstance(command, app_commands.Group):
                continue
            command.description = descriptions.text(command.name)
            app_commands.describe(
                **{
                    parameter.name: app_commands.locale_str(
                        descriptions.text(command.name, option=parameter.name)
                    )
                    for parameter in command.parameters
                }
            )(command)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Use Discord's async group check to reply before blocking a command."""
        session = self._session(interaction)
        command = interaction.command
        if not self._workflow.is_monitoring(session):
            return True
        if command is not None and command.name == self._cancel.name:
            return True

        await interaction.response.send_message(
            **self._response_for(session).render("workflow_monitor_busy"),
            ephemeral=True,
        )
        return False

    @app_commands.command(name="help")
    async def _help(self, interaction: discord.Interaction) -> None:
        # discord.py requires a coroutine to send the slash command response.
        await interaction.response.send_message(
            **self._response_for(self._session(interaction)).render("help"),
            ephemeral=True
        )

    @app_commands.command(name="check")
    async def _techcheck(
        self,
        interaction: discord.Interaction,
        url: str
    ) -> None:
        # discord.py requires a coroutine for slash command callbacks.
        result = self._check(url)
        await interaction.response.send_message(**self._response_for(self._session(interaction)).render(result))

    # TODO: Replace the temporary slash-command flow with guided prompts and
    # record the URL, selected language, and every outcome in the check thread.
    @app_commands.command(name="start")
    async def _start(self, interaction: discord.Interaction, language: Language) -> None:
        # discord.py requires coroutine callbacks for slash commands.
        session = self._session(interaction)
        key = self._workflow.start(session)
        if key == "workflow_url_prompt":
            self._session_responses[session] = self._responses.for_language(language)
        await interaction.response.send_message(
            **self._response_for(session).render(key)
        )

    @app_commands.command(name="url")
    async def _url(self, interaction: discord.Interaction, url: str) -> None:
        # discord.py requires coroutine callbacks for slash commands.
        session = self._session(interaction)
        key = self._workflow.submit_url(session, url)
        await interaction.response.send_message(
            **self._response_for(session).render(key)
        )

    @app_commands.command(name="monitor")
    async def _monitor(
        self,
        interaction: discord.Interaction,
        url: str | None = None,
    ) -> None:
        # Acknowledge the command before waiting for the measurement windows.
        session = self._session(interaction)
        response = self._response_for(session)
        key, run = self._workflow.begin_monitor(session, url)
        if run is None:
            await interaction.response.send_message(**response.render(key), ephemeral=True)
            return
        try:
            await interaction.response.send_message(**response.render(key))
        except (Exception, asyncio.CancelledError):
            self._workflow.finish_monitor(session, run, None)
            raise

        result = None
        failure_message = "workflow_monitor_error"
        # The thread finishes cooperatively after the response deadline.
        timeout = asyncio.timeout(_MONITOR_RESPONSE_TIMEOUT_SECONDS)
        try:
            async with timeout:
                result = await asyncio.to_thread(self._workflow.measure, run)
        except asyncio.CancelledError:
            run.stop.set()
            self._workflow.finish_monitor(session, run, None)
            raise
        except MeasurementUnavailableError as exc:
            failure_message = exc.message_id
        except TimeoutError:
            if timeout.expired():
                run.stop.set()
                failure_message = "workflow_monitor_timeout"
                logger.warning("Monitor response deadline exceeded: check_id=%s", run.check_id)
        except Exception:
            # The workflow has logged the measurement exception with its check ID.
            pass

        key = self._workflow.finish_monitor(session, run, result, failure_message=failure_message)
        if key is None:
            return
        if result is not None and result.passed is None:
            try:
                await interaction.followup.send(
                    **response.render(result.report, prefix=interaction.user.mention),
                    allowed_mentions=discord.AllowedMentions(
                        users=[interaction.user],
                        roles=False,
                        everyone=False,
                    ),
                )
            except discord.HTTPException as exc:
                self._log_response_error(run.check_id, "send_monitor_completion", exc)
            return

        try:
            if result is None or key == "workflow_monitor_error":
                await interaction.edit_original_response(**response.render(key))
                return

            report = response.render(result.report)
            await interaction.edit_original_response(
                content=report.get("content"),
                embed=report.get("embed")
            )
        except discord.HTTPException as exc:
            self._log_response_error(run.check_id, "edit_monitor_response", exc)
            return

        try:
            if result.evaluation is None:
                await interaction.followup.send(**response.render(key))
            else:
                await interaction.followup.send(
                    **response.render(result.evaluation, continuation=key)
                )
        except discord.HTTPException as exc:
            self._log_response_error(run.check_id, "send_evaluation", exc)

    @staticmethod
    def _log_response_error(
        check_id: str | None,
        operation: str,
        error: discord.HTTPException,
    ) -> None:
        logger.error(
            "Discord monitor response failed: check_id=%s operation=%s status=%s code=%s",
            check_id,
            operation,
            error.status,
            error.code,
        )

    # TODO: Post screenshot and waveform evidence, the prohibited patch list,
    # and the event's final reminders in the thread.
    @app_commands.command(name="confirm")
    async def _confirm(self, interaction: discord.Interaction, passed: bool) -> None:
        # discord.py requires coroutine callbacks for slash commands.
        session = self._session(interaction)
        response = self._response_for(session)
        key = self._workflow.confirm(session, passed)
        if key == "workflow_complete":
            self._session_responses.pop(session, None)
        await interaction.response.send_message(
            **response.render(key)
        )

    @app_commands.command(name="skip")
    async def _skip(self, interaction: discord.Interaction) -> None:
        # discord.py requires coroutine callbacks for slash commands.
        session = self._session(interaction)
        response = self._response_for(session)
        key = self._workflow.skip(session)
        await interaction.response.send_message(
            **response.render(key)
        )

    @app_commands.command(name="cancel")
    async def _cancel(self, interaction: discord.Interaction) -> None:
        # discord.py requires a coroutine to publish the cancellation notice.
        session = self._session(interaction)
        response = self._response_for(session)
        key = self._workflow.cancel(session)
        self._session_responses.pop(session, None)
        await interaction.response.send_message(
            **response.render(key),
            ephemeral=key == "workflow_wrong_step",
        )

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError
    ) -> None:
        """Record Discord command failures through the framework's async hook."""
        if isinstance(error, app_commands.CheckFailure) and interaction.response.is_done():
            return
        cause = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        command = interaction.command
        logger.error(
            "Discord command failed: interaction_id=%s check_id=%s command=%s error_type=%s status=%s code=%s",
            interaction.id,
            self._workflow.check_id(self._session(interaction)) if interaction.channel_id is not None else None,
            command.qualified_name if command is not None else None,
            type(cause).__name__,
            cause.status if isinstance(cause, discord.HTTPException) else None,
            cause.code if isinstance(cause, discord.HTTPException) else None,
        )

    def _response_for(self, session: Session) -> Response:
        return self._session_responses.get(session, self._responses)

    @staticmethod
    def _session(interaction: discord.Interaction) -> Session:
        channel_id = interaction.channel_id
        if channel_id is None:
            raise ValueError("A Tech Check command requires a channel.")
        return channel_id, interaction.user.id

