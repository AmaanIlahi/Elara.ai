"""Function declarations generated from the tools' argument models."""

import inspect

from app.agent.tools import TOOLS


def args_model(function):
    return inspect.signature(function).parameters["args"].annotation


def _parameters(model) -> dict:
    properties = {}
    for name, field in model.model_fields.items():
        spec = {"type": "string", "description": field.description or name}
        spec.update(field.json_schema_extra or {})
        properties[name] = spec
    required = [name for name in properties if name not in OPTIONAL]
    return {"type": "object", "properties": properties, "required": required}


OPTIONAL = {"day", "part_of_day", "doctor", "code", "topic"}


def tool_declarations() -> list:
    declarations = []
    for name, (function, description) in TOOLS.items():
        parameters = _parameters(args_model(function))
        if name == "prepare_change":
            parameters["required"] = ["action"]
        declarations.append({"name": name, "description": description, "parameters": parameters})
    return declarations
