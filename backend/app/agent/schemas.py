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
    required = list(properties)
    return {"type": "object", "properties": properties, "required": required}


OPTIONAL = {"day", "part_of_day", "doctor", "code", "topic"}
# Filled from caller ID when left out.
OPTIONAL_FOR = {
    # Empty when moving a visit: the visit's own doctor is used.
    "find_slots": {"reason"},
    "prepare_booking": {"first_name", "last_name", "phone"},
    "find_my_appointment": {"first_name", "last_name"},
    "request_callback": {"first_name", "phone"},
}


def tool_declarations() -> list:
    declarations = []
    for name, (function, description) in TOOLS.items():
        parameters = _parameters(args_model(function))
        skip = OPTIONAL | OPTIONAL_FOR.get(name, set())
        parameters["required"] = [p for p in parameters["required"] if p not in skip]
        if name == "prepare_change":
            parameters["required"] = ["action"]
        declarations.append({"name": name, "description": description, "parameters": parameters})
    return declarations
