"""Release definitions: draft variants never ship (owner decision 2026-12-01).

A release does not distinguish lab and live servers, so a draft variant
(testing only) is removed from the packaged definitions, and a definition
left without variants is removed. Every remaining definition must pass the
Python validator; the packaging script also runs the Bash one.

    python -m bridge.components.release_definitions DEFINITIONS_DIRECTORY
"""

import json
import sys
from pathlib import Path

from bridge.components.contracts import DefinitionError, parse_component_definition


def strip_drafts(directory):
    """Rewrite the definitions in ``directory`` without draft variants.
    Returns {"removed_variants": [[id, variant]], "removed_components": [id]}."""

    directory = Path(directory)
    removed_variants, removed_components, kept = [], [], {}
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text())
        drafts = [v["variant_id"] for v in data["variants"] if v["support"] == "draft"]
        if not drafts:
            kept[data["id"]] = data
            continue
        removed_variants += [[data["id"], variant] for variant in drafts]
        data["variants"] = [v for v in data["variants"] if v["support"] != "draft"]
        if not data["variants"]:
            path.unlink()
            removed_components.append(data["id"])
            continue
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        kept[data["id"]] = data

    for component, data in kept.items():
        parse_component_definition(data, expected_id=component)
        for dependency in data["depends_on"]:
            if dependency["id"] not in kept and dependency.get("required", True):
                raise DefinitionError(
                    f"{component}: requires {dependency['id']}, which has no released variant")
        if any(v["support"] != "supported" for v in data["variants"]):
            raise DefinitionError(f"{component}: a released variant is not supported")
    return {"removed_variants": removed_variants, "removed_components": removed_components}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python -m bridge.components.release_definitions DEFINITIONS_DIRECTORY", file=sys.stderr)
        return 2
    try:
        report = strip_drafts(args[0])
    except (DefinitionError, OSError, ValueError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    for component, variant in report["removed_variants"]:
        print(f"Removed draft variant: {component} {variant}")
    for component in report["removed_components"]:
        print(f"Removed component without released variants: {component}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
