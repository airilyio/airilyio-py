"""Check the installed Python SDK against the pinned public API."""

import re
from pathlib import Path

import yaml

from airilyio import Client

spec = yaml.safe_load(Path(__file__).with_name("openapi.yaml").read_text(encoding="utf-8"))
methods = {
    re.sub(r"([A-Z])", r"_\1", op["operationId"]).lower()
    for path in spec["paths"].values()
    for verb, op in path.items()
    if verb != "parameters"
}
public = {name for name in dir(Client) if not name.startswith("_") and callable(getattr(Client, name))}
if not methods or methods != public:
    raise SystemExit(f"Operation mismatch: {methods ^ public}")
print(f"All {len(methods)} operations present")
