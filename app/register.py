"""The register: every tool and skill the agents get, in the shape of the governance template.

    name, description, use_when, do_not_use_when, inputs, output, prerequisites, sensitivity,
    action_type

Nobody writes the register: it is made from the published tools and skills, so it cannot differ
from what the agents are served. A tool's entry comes from its ToolSpec. A skill has no
classification of its own: it is as sensitive, and acts as much, as the highest of its tools.

Plain functions without a database, used by GET /api/catalog/register, by
POST /api/catalog/classification and by the agents' prompt.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from app.schemas import ACTION_TYPES, Classification, SkillSpec, ToolSpec


def lines(text: str) -> list[str]:
    """A section's text as its cases: one per line, without the empty ones."""
    return [line.strip() for line in text.splitlines() if line.strip()]


def arguments(input_schema: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The tool's arguments, from its JSON Schema: name, type, whether required, description."""
    properties = input_schema.get("properties")
    if not isinstance(properties, dict):
        return []
    required = input_schema.get("required")
    required = required if isinstance(required, list) else []
    found = []
    for name, schema in properties.items():
        schema = schema if isinstance(schema, dict) else {}
        kind, description = schema.get("type"), schema.get("description")
        found.append(
            {
                "name": name,
                "type": kind if isinstance(kind, str) else "any",
                "required": name in required,
                "description": description if isinstance(description, str) else "",
            }
        )
    return found


def input_line(argument: Mapping[str, Any]) -> str:
    """One argument as a line of the register: "client_id (string, required): The client's id"."""
    what = f"{argument['type']}, required" if argument["required"] else argument["type"]
    text = f"{argument['name']} ({what})"
    return f"{text}: {argument['description']}" if argument["description"] else text


def classify(names: Iterable[str], tools: Mapping[str, ToolSpec], levels: list[str]) -> Classification:
    """The highest action type and the highest sensitivity among the named tools.

    `levels` is catalog.sensitivity_levels, lowest first. A tool that is not in `tools`, has no
    action type, or names a sensitivity that is not a level (any more) is listed as unknown:
    the classification may then be higher than this says."""
    action_types, sensitivities, unknown = [], [], []
    for name in names:
        tool = tools.get(name)
        if tool is None or tool.action_type is None or (tool.sensitivity and tool.sensitivity not in levels):
            unknown.append(name)
        if tool is None:
            continue
        if tool.action_type is not None:
            action_types.append(tool.action_type)
        if tool.sensitivity in levels:
            sensitivities.append(tool.sensitivity)
    return Classification(
        action_type=max(action_types, key=ACTION_TYPES.index, default=None),
        sensitivity=max(sensitivities, key=levels.index, default=None),
        unknown=unknown,
    )


def tool_entry(tool: ToolSpec) -> dict[str, Any]:
    return {
        "name": tool.tool_name,
        "description": tool.description,
        "use_when": lines(tool.use_when),
        "do_not_use_when": lines(tool.not_for),
        "inputs": [input_line(argument) for argument in arguments(tool.input_schema)],
        "output": tool.output,
        "prerequisites": lines(tool.prerequisites),
        "sensitivity": tool.sensitivity or None,
        "action_type": tool.action_type,
    }


def skill_entry(skill: SkillSpec, tools: Mapping[str, ToolSpec], levels: list[str]) -> dict[str, Any]:
    """A skill's entry. When to use it and when not is in its description (the only text an agent
    matches a request against), what it needs and gives is in its instructions, so the entry has
    the description, the tools, and the classification those tools give it."""
    classification = classify(skill.tools, tools, levels)
    entry: dict[str, Any] = {
        "name": skill.name,
        "description": skill.description,
        "tools": skill.tools,
        "sensitivity": classification.sensitivity,
        "action_type": classification.action_type,
    }
    if classification.unknown:
        entry["unclassified_tools"] = classification.unknown
    return entry


def build(tools: list[ToolSpec], skills: list[SkillSpec], levels: list[str]) -> dict[str, Any]:
    """The whole register: the tools by name, then the skills by name."""
    by_name = {tool.tool_name: tool for tool in tools}
    return {
        "tools": [tool_entry(by_name[name]) for name in sorted(by_name)],
        "skills": [skill_entry(skill, by_name, levels) for skill in sorted(skills, key=lambda s: s.name)],
    }
