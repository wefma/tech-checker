"""Render the descriptions registered with Discord slash commands."""

from .settings import MessageSettings


class CommandDescriptions:
    """Render bilingual command and option descriptions."""

    def __init__(self, settings: MessageSettings) -> None:
        """Bind the validated command descriptions."""
        self._settings = settings

    def text(self, name: str | None = None, *, option: str | None = None) -> str:
        """Return a group, command or option description."""
        if name is None:
            template = self._settings.group_description
        else:
            command = self._settings.commands[name]
            template = command.text if option is None else command.options[option]
        return f"{template.japanese}\n{template.english}"
