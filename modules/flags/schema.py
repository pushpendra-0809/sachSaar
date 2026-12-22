"""Write schemas/flags.schema.json from the Flag model, so the file and the code cannot drift apart.

    python -m modules.flags.schema

Every field is required: an empty value is written as null, never left out or guessed.
"""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from modules.flags.flags import Flag

PATH = Path(__file__).resolve().parents[2] / "schemas" / "flags.schema.json"


class FlagsDocument(BaseModel):
    case_id: str
    flags: list[Flag]


def _strict(node):
    """Require every property and refuse unknown ones, in every object of the schema."""
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node["required"] = list(node["properties"])
            node["additionalProperties"] = False
        for value in node.values():
            _strict(value)
    elif isinstance(node, list):
        for value in node:
            _strict(value)
    return node


def flags_schema() -> dict:
    schema = _strict(FlagsDocument.model_json_schema(mode="serialization"))
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "flags.json",
            "description": "Written by modules/flags (owner: Himanshu). Generated from modules/flags/flags.py by "
                           "python -m modules.flags.schema. See docs/FLAG_FORMAT.md. Every field is present; "
                           "an empty value is null.", **{k: v for k, v in schema.items() if k != "title"}}


if __name__ == "__main__":
    PATH.write_text(json.dumps(flags_schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {PATH}")
