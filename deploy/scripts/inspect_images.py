"""Read-only inspect the four approved local images; never pull or start them."""

import json
import os
import shutil
import subprocess
from pathlib import Path

OFFICIAL_ELASTICSEARCH = (
    "docker.elastic.co/elasticsearch/elasticsearch:8.15.3"
    "@sha256:01c1732062b4a846c5ca687b0094b89bad0bfed00c6d71626db32fb8f3131a78"
)


def elasticsearch_image() -> str:
    """Return ELASTICSEARCH_IMAGE from the environment or ignored local .env."""
    value = os.environ.get("ELASTICSEARCH_IMAGE", "").strip()
    if value:
        return value
    env_file = Path(__file__).resolve().parents[2] / ".env"
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return OFFICIAL_ELASTICSEARCH
    for line in lines:
        key, separator, raw = line.strip().partition("=")
        if separator and key == "ELASTICSEARCH_IMAGE" and raw.strip():
            return raw.strip().strip("'\"")
    return OFFICIAL_ELASTICSEARCH


IMAGES = (
    elasticsearch_image(),
    "pgvector/pgvector:pg16",
    "pgsty/minio:RELEASE.2026-08-04T00-00-00Z",
    "docker.elastic.co/kibana/kibana:8.15.3",
)


def docker_command() -> str:
    for candidate in (os.environ.get("DOCKER_BIN"), "docker.exe", "docker"):
        if not candidate:
            continue
        path = shutil.which(candidate)
        if path:
            return path
    raise SystemExit("Docker CLI is unavailable. On this WSL host use Docker Desktop's docker.exe.")


def main() -> None:
    output = subprocess.check_output([docker_command(), "image", "inspect", *IMAGES], text=True)
    records = []
    for image in json.loads(output):
        config = image.get("Config", {})
        records.append({
            "tags": image.get("RepoTags"), "image_id": image.get("Id"),
            "entrypoint": config.get("Entrypoint"), "cmd": config.get("Cmd"),
            "environment_names": [entry.split("=", 1)[0] for entry in config.get("Env", [])],
            "volumes": config.get("Volumes"),
        })
    print(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
