"""Export canonical Pydantic models to JSON Schema for cross-language modes."""

from __future__ import annotations

import json
from pathlib import Path

from servio.platform.models import BusinessIntent, PlatformGraph, ServiceIntelligence


def export_schemas(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    exports = {
        "business_intent.schema.json": BusinessIntent,
        "service_intelligence.schema.json": ServiceIntelligence,
        "platform_graph.schema.json": PlatformGraph,
    }
    for filename, model in exports.items():
        schema = model.model_json_schema()
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **schema,
        }
        (output_dir / filename).write_text(
            json.dumps(schema, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    export_schemas(Path(__file__).resolve().parents[2] / "specs" / "schemas")
