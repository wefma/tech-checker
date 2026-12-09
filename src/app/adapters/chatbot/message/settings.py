"""Interpret and validate the chat adapter's message configuration."""

import re
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class MessageTemplate:
    """Hold the two configured translations and optional accent color."""

    japanese: str
    english: str
    embed_color: int | None = None

    @property
    def length(self) -> int:
        """Count both translations and the line break between them."""
        return len(self.japanese) + len(self.english) + 1


@dataclass(frozen=True)
class CommandDescription:
    """Hold a command description and its own option descriptions."""

    text: MessageTemplate
    options: frozendict[str, MessageTemplate]


@dataclass(frozen=True)
class MessageSettings:
    """Hold validated templates indexed by message ID."""

    templates: frozendict[str, MessageTemplate]
    group_description: MessageTemplate
    commands: frozendict[str, CommandDescription]

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> MessageSettings:
        """Read and validate response templates and command descriptions."""
        try:
            messages = config["messages"]
            if not isinstance(messages, Mapping):
                raise ValueError("messages must be a mapping")
            entries = messages["responses"]
            if not isinstance(entries, Mapping):
                raise ValueError("messages.responses must be a mapping")
            templates = {
                message_id: _read_template(entry, message_id)
                for message_id, entry in entries.items()
            }
            commands = messages["commands"]
            if not isinstance(commands, Mapping):
                raise ValueError("messages.commands must be a mapping")
            group = _read_template(commands["description"], "messages.commands.description", description=True)
            descriptions = {
                name: CommandDescription(
                    _read_template(entry["description"], f"messages.commands.{name}.description", description=True),
                    frozendict(
                        **{
                        option: _read_template(text, f"messages.commands.{name}.options.{option}", description=True)
                        for option, text in entry.get("options", {}).items()
                    },
                    ),
                )
                for name, entry in commands.items()
                if name != "description"
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid Discord message configuration: {exc}") from exc

        return cls(frozendict(**templates), group, frozendict(**descriptions))


def _read_template(entry: object, message_id: str, *, description: bool = False) -> MessageTemplate:
    if not isinstance(entry, Mapping):
        raise ValueError(f"{message_id} must be a mapping")

    japanese, english = entry["ja-JP"], entry["en_US"]
    if not isinstance(japanese, str) or not japanese.strip():
        raise ValueError(f"invalid message {message_id}.ja-JP")
    if not isinstance(english, str) or not english.strip():
        raise ValueError(f"invalid message {message_id}.en_US")

    color_value = None
    if "embed_color" in entry:
        color = entry["embed_color"]
        if (
            description
            or not isinstance(color, str)
            or re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None
        ):
            raise ValueError(f"invalid embed color for {message_id}")
        color_value = int(color[1:], 16)

    template = MessageTemplate(japanese, english, color_value)
    if description and template.length > 100:
        raise ValueError(f"combined description {message_id} exceeds 100 characters")
    return template
