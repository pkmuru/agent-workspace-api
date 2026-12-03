"""The agents' prompt: a template, rendered on the tools and skills an agent gets.

The content follows the catalog by itself: publish a tool and the next prompt has it. The
wording is the template's, which an admin edits per agent (PromptSpec); app/prompt_default.j2
is used while nobody has.

What a template may use is FIELDS below, and nothing else. Jinja runs it in its sandbox, with
StrictUndefined: a name the template misspells is an error (found on publish) and not an empty
place in an agent's prompt.

Plain functions without a database, as app/register.py.
"""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jinja2 import StrictUndefined, TemplateError, TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment

from app import register
from app.schemas import ACTION_TYPES, PROMPT_TEXT_MAX, SkillSpec, ToolSpec

BUILTIN_TEMPLATE = (Path(__file__).parent / "prompt_default.j2").read_text()

# What a template may use, for the web app to show next to the editor.
FIELDS = {
    "agent.id": "The agent's id.",
    "tools": "Every tool the agents get, by name. Each has: name, group, description, use_when, "
    "not_for, prerequisites (lists of lines), output, action_type (READ, PREPARE, ACT or none), "
    "sensitivity (a label or none), arguments (each: name, type, required, description).",
    "groups": "The tools by group, by name. Each has: name, tools.",
    "by_action_type": "The tools by what they do: by_action_type.READ, .PREPARE and .ACT, each a "
    "list of tools (empty when there is none).",
    "by_sensitivity": "The tools that name a sensitivity, highest level first. Each has: name, tools.",
    "skills": "The conversation's skills, in order. Each has: name, description, tools (names), "
    "action_type and sensitivity (the highest of its tools, or none).",
}

# trim_blocks and lstrip_blocks: a line that holds only a {% tag %} leaves no empty line behind.
ENVIRONMENT = SandboxedEnvironment(
    undefined=StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
)


class PromptError(ValueError):
    """The template cannot be rendered. The message says why, with the line where known."""


def context(
    agent_id: str, tools: list[ToolSpec], skills: list[SkillSpec], levels: list[str]
) -> dict[str, Any]:
    """Everything a template may use (FIELDS), as plain values.

    `tools` are the tools the agents get, `skills` the conversation's skills in their order,
    `levels` catalog.sensitivity_levels, lowest first."""
    by_name = {tool.tool_name: tool for tool in tools}
    entries: list[dict[str, Any]] = [
        {
            "name": name,
            "group": tool.group,
            "description": tool.description,
            "use_when": register.lines(tool.use_when),
            "not_for": register.lines(tool.not_for),
            "prerequisites": register.lines(tool.prerequisites),
            "output": tool.output,
            "action_type": tool.action_type,
            "sensitivity": tool.sensitivity or None,
            "arguments": register.arguments(tool.input_schema),
        }
        for name, tool in sorted(by_name.items())
    ]
    groups = sorted({tool.group for tool in tools})
    return {
        "agent": {"id": agent_id},
        "tools": entries,
        "groups": [
            {"name": group, "tools": [entry for entry in entries if entry["group"] == group]}
            for group in groups
        ],
        "by_action_type": {
            action_type: [entry for entry in entries if entry["action_type"] == action_type]
            for action_type in ACTION_TYPES
        },
        "by_sensitivity": [
            {"name": level, "tools": labelled}
            for level in reversed(levels)
            if (labelled := [entry for entry in entries if entry["sensitivity"] == level])
        ],
        "skills": [skill_entry(skill, by_name, levels) for skill in skills],
    }


def skill_entry(skill: SkillSpec, tools: Mapping[str, ToolSpec], levels: list[str]) -> dict[str, Any]:
    classification = register.classify(skill.tools, tools, levels)
    return {
        "name": skill.name,
        "description": skill.description,
        "tools": skill.tools,
        "action_type": classification.action_type,
        "sensitivity": classification.sensitivity,
    }


def template_line(exc: BaseException) -> int | None:
    """The line of the template an error came from. Jinja puts the template's own lines into
    the traceback, under the file name "<template>"; the last of them is where it happened."""
    line = None
    traceback = exc.__traceback__
    while traceback is not None:
        if traceback.tb_frame.f_code.co_filename == "<template>":
            line = traceback.tb_lineno
        traceback = traceback.tb_next
    return line


def render(template: str, values: Mapping[str, Any]) -> str:
    """The template's text on those values, without empty lines at its ends and with at most
    one empty line in a row. Raises PromptError when the template is wrong or the text too long."""
    try:
        text = ENVIRONMENT.from_string(template).render(values)
    except TemplateSyntaxError as exc:
        raise PromptError(f"Line {exc.lineno}: {exc.message}") from exc
    except Exception as exc:
        # A name that is not in FIELDS or a filter used wrongly (TemplateError), or what the
        # template's own expressions raise: 1 / 0, "a" + 1.
        what = str(exc) if isinstance(exc, TemplateError) else f"{type(exc).__name__}: {exc}"
        line = template_line(exc)
        raise PromptError(f"Line {line}: {what}" if line else what) from exc
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > PROMPT_TEXT_MAX:
        raise PromptError(f"The text is {len(text):,} characters; at most {PROMPT_TEXT_MAX:,}.")
    return text
