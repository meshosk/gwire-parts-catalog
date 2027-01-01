#!/usr/bin/env python3
"""Rebuild catalog indexes using local files and index.json configuration."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import unquote, urlsplit


def local_path(root, config, key):
    """Map a catalog URL (or relative path) to this checkout."""
    value = config[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"index.json: {key} must be a non-empty string")
    url = urlsplit(value)
    path = Path(unquote(url.path.rstrip("/")))
    if url.scheme or url.netloc:
        path = Path(path.name)
    result = (root / path).resolve()
    if not result.is_relative_to(root) or result == root:
        raise ValueError(f"index.json: {key} must point inside the catalog")
    return result


def read_json(path):
    with path.open(encoding="utf-8-sig") as source:
        return json.load(source)


def catalog_files(directory):
    if not directory.is_dir():
        raise ValueError(f"Missing catalog directory: {directory}")
    return sorted(
        (path for path in directory.rglob("*") if path.is_file() and path.suffix.lower() == ".json"),
        key=lambda path: path.relative_to(directory).as_posix(),
    )


def normalized_path(path):
    return path.with_name(path.name.lower().replace(" ", "-").replace(",", "-"))


def validate_renames(paths):
    destinations = {}
    for source in paths:
        destination = normalized_path(source)
        if destination in destinations and destinations[destination] != source:
            raise ValueError(f"Filename collision: {destinations[destination]} and {source} -> {destination}")
        destinations[destination] = source
        if source != destination and destination.exists() and not source.samefile(destination):
            raise ValueError(f"Cannot rename {source}: {destination} already exists")


def rename_catalog_file(source, destination):
    """Use an intermediate name for case-only renames on shared volumes."""
    if source == destination:
        return
    if source.name.casefold() != destination.name.casefold():
        source.rename(destination)
        return
    # Some case-insensitive mounts treat a direct case-only rename as a no-op.
    fd, name = tempfile.mkstemp(prefix=".reindex-", suffix=".tmp", dir=source.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        source.replace(temporary)
    except OSError:
        temporary.unlink()
        raise
    try:
        temporary.replace(destination)
    except OSError:
        # Restore the source if the second step fails. If restoration also fails,
        # leave the temporary file intact so the catalog data can be recovered.
        temporary.replace(source)
        raise


def scheme_entry(path, directory):
    """Map scheme attributes to the index without normalizing metadata values."""
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: scheme must be a JSON object")
    metadata = data
    prefix = ""
    if "circuit" in data:
        metadata = data["circuit"]
        prefix = "circuit."
        if not isinstance(metadata, dict):
            raise ValueError(f"{path}: circuit must be a JSON object")
    for key in ("name", "description"):
        if not isinstance(metadata.get(key), str):
            raise ValueError(f"{path}: {prefix}{key} must be a string")
    tags = metadata.get("tags")
    if isinstance(tags, dict):
        tags = tags.get("$values")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError(f"{path}: {prefix}tags must be an array of strings or a $values wrapper")
    return {
        "file": normalized_path(path).relative_to(directory).as_posix(),
        "name": metadata["name"],
        "description": metadata["description"],
        "tags": tags,
    }


def build_indexes(root):
    root = root.resolve()
    config = read_json(root / "index.json")
    if not isinstance(config, dict):
        raise ValueError("index.json must contain a JSON object")
    parts_dir = local_path(root, config, "partsDir")
    schemes_dir = local_path(root, config, "schemesDir")
    parts_index = local_path(root, config, "partsIndex")
    schemes_index = local_path(root, config, "schemesIndex")
    if parts_index == schemes_index:
        raise ValueError("Parts and schemes indexes must have different paths")
    part_files = catalog_files(parts_dir)
    scheme_files = catalog_files(schemes_dir)
    files = part_files + scheme_files
    validate_renames(files)
    parts = sorted(
        normalized_path(path).relative_to(parts_dir).as_posix()
        for path in part_files
    )
    schemes = sorted([
        scheme_entry(path, schemes_dir)
        for path in scheme_files
    ], key=lambda entry: entry["file"])
    # Validate all input and collisions before renaming files or writing indexes.
    for source in files:
        destination = normalized_path(source)
        rename_catalog_file(source, destination)
    for destination, entries in ((parts_index, parts), (schemes_index, schemes)):
        destination.write_text(
            json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    # GWire compares this time to find out that the catalog has newer data.
    config["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (root / "index.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )
    return {"parts": len(parts), "schemes": len(schemes)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parent.parent,
        help="Catalog directory (defaults to the checkout containing this script)",
    )
    args = parser.parse_args()
    try:
        counts = build_indexes(args.root)
    except (OSError, ValueError, KeyError) as error:
        print(f"Cannot build indexes: {error}", file=sys.stderr)
        return 1
    print(f"Indexes rebuilt: {counts['parts']} parts, {counts['schemes']} schemes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
