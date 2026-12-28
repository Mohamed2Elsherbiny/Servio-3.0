#!/usr/bin/env python3
"""Qdrant backup and restore utility for Servio production deployments.

Creates point-in-time snapshots of all Qdrant collections and can restore them.
Usage:

    # Backup all collections to a timestamped directory
    python benchmarks/qdrant_backup.py --mode backup --url http://qdrant:6333 --out /backups/qdrant

    # Restore from a backup directory
    python benchmarks/qdrant_backup.py --mode restore --url http://qdrant:6333 --in /backups/qdrant/2026-12-27T13:56:30

Environment variables:
    SERVIO_QDRANT_URL   Qdrant server URL (default: http://localhost:6333)
    QDRANT_API_KEY      Optional Qdrant API key
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

QDRANT_URL = os.environ.get("SERVIO_QDRANT_URL", "http://localhost:6333")
QDRANT_API_KEY = os.environ.get("QDRANT_API_KEY", "")
BACKUP_ROOT = Path(os.environ.get("QDRANT_BACKUP_DIR", "./backups/qdrant"))


def _headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if QDRANT_API_KEY:
        h["api-key"] = QDRANT_API_KEY
    return h


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), headers=_headers())


def list_collections(client: httpx.Client) -> list[str]:
    resp = client.get(f"{QDRANT_URL}/collections")
    resp.raise_for_status()
    data = resp.json()
    return [c["name"] for c in data.get("result", {}).get("collections", [])]


def get_collection_info(client: httpx.Client, name: str) -> dict[str, Any]:
    resp = client.get(f"{QDRANT_URL}/collections/{name}")
    resp.raise_for_status()
    return resp.json().get("result", {})


def list_points(client: httpx.Client, name: str, limit: int = 10000) -> list[dict[str, Any]]:
    points: list[dict[str, Any]] = []
    offset: Any = None
    while True:
        payload = {"limit": limit}
        if offset is not None:
            payload["offset"] = offset
        resp = client.post(f"{QDRANT_URL}/collections/{name}/points/scroll", json=payload)
        resp.raise_for_status()
        data = resp.json().get("result", {})
        batch = data.get("points", [])
        points.extend(batch)
        offset = data.get("next_page_offset")
        if not offset:
            break
    return points


def backup(client: httpx.Client, out_dir: Path) -> dict[str, Any]:
    """Back up all collections to *out_dir*."""

    out_dir.mkdir(parents=True, exist_ok=True)
    collections = list_collections(client)
    manifest: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "qdrant_url": QDRANT_URL,
        "collections": {},
    }

    for name in collections:
        info = get_collection_info(client, name)
        points = list_points(client, name)

        coll_dir = out_dir / name
        coll_dir.mkdir(exist_ok=True)

        # Save collection schema/config
        (coll_dir / "collection.json").write_text(
            json.dumps(info, indent=2) + "\n", encoding="utf-8"
        )

        # Save points as JSONL (deterministic ordering)
        points_path = coll_dir / "points.jsonl"
        with points_path.open("w", encoding="utf-8") as f:
            for pt in points:
                f.write(json.dumps(pt, sort_keys=True) + "\n")

        # Compute content hash for integrity
        points_bytes = points_path.read_bytes()
        manifest["collections"][name] = {
            "point_count": len(points),
            "config": info.get("config", {}),
            "points_hash": hashlib.sha256(points_bytes).hexdigest(),
        }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return {
        "mode": "backup",
        "out_dir": str(out_dir),
        "collections": collections,
        "total_points": sum(c["point_count"] for c in manifest["collections"].values()),
        "manifest": str(manifest_path),
    }


def restore(client: httpx.Client, in_dir: Path) -> dict[str, Any]:
    """Restore collections from a backup directory."""

    manifest_path = in_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"manifest.json not found in {in_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    existing = set(list_collections(client))
    restored: list[str] = []
    total_points = 0

    for coll_name, coll_info in manifest.get("collections", {}).items():
        coll_dir = in_dir / coll_name
        if not coll_dir.is_dir():
            continue

        # Create collection if it doesn't exist
        if coll_name not in existing:
            config = coll_info.get("config", {})
            create_payload = {
                "vectors": {
                    "size": config.get("params", {}).get("vectors", {}).get("size", 128),
                    "distance": config.get("params", {})
                    .get("vectors", {})
                    .get("distance", "Cosine"),
                }
            }
            if "hnsw_config" in config.get("params", {}):
                create_payload["hnsw_config"] = config["params"]["hnsw_config"]
            if "wal_config" in config.get("params", {}):
                create_payload["wal_config"] = config["params"]["wal_config"]
            if "optimizers_config" in config.get("params", {}):
                create_payload["optimizers_config"] = config["params"]["optimizers_config"]

            resp = client.put(f"{QDRANT_URL}/collections/{coll_name}", json=create_payload)
            resp.raise_for_status()
            existing.add(coll_name)

        # Upload points from JSONL
        points_path = coll_dir / "points.jsonl"
        if not points_path.is_file():
            continue

        points: list[dict[str, Any]] = []
        with points_path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    points.append(json.loads(line))

        # Upload in batches of 100
        for i in range(0, len(points), 100):
            batch = points[i : i + 100]
            resp = client.post(
                f"{QDRANT_URL}/collections/{coll_name}/points", json={"points": batch}
            )
            resp.raise_for_status()
        total_points += len(points)
        restored.append(coll_name)

    return {
        "mode": "restore",
        "in_dir": str(in_dir),
        "collections": restored,
        "total_points": total_points,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Qdrant backup/restore for Servio")
    parser.add_argument(
        "--mode",
        choices=["backup", "restore"],
        required=True,
        help="backup or restore",
    )
    parser.add_argument(
        "--url",
        default=QDRANT_URL,
        help="Qdrant server URL (default: SERVIO_QDRANT_URL or http://localhost:6333)",
    )
    parser.add_argument(
        "--out",
        default=str(BACKUP_ROOT),
        help="backup output directory (default: ./backups/qdrant)",
    )
    parser.add_argument(
        "--in",
        dest="in_dir",
        default=None,
        help="backup input directory for restore (defaults to --out)",
    )
    args = parser.parse_args()

    global QDRANT_URL
    QDRANT_URL = args.url

    client = _client()

    # Verify Qdrant is reachable
    try:
        client.get(f"{QDRANT_URL}/collections")
    except httpx.HTTPError as exc:
        print(f"ERROR: cannot reach Qdrant at {QDRANT_URL}: {exc}", file=sys.stderr)
        sys.exit(1)

    target = Path(args.out if args.mode == "backup" else (args.in_dir or args.out))

    if args.mode == "backup":
        result = backup(client, target)
    else:
        result = restore(client, target)

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
