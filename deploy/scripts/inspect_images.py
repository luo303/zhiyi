"""Read-only inspect the four approved local images; never pull or start them."""

import json
import shutil
import subprocess
from pathlib import Path

IMAGES = (
    "mindos-elasticsearch:8.15.3",
    "pgvector/pgvector:pg16",
    "pgsty/minio:RELEASE.2026-08-04T00-00-00Z",
    "docker.elastic.co/kibana/kibana:8.15.3",
)


def docker_command() -> str:
    path = shutil.which("docker")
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
