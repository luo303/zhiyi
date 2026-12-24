"""Generate or compare the reviewed OpenAPI contract without external services."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def serialized_contract() -> str:
    # Synthetic local value used only to construct a static contract, never a credential.
    settings = Settings(
        _env_file=None,
        app_env="test",
        cursor_hmac_secret="contract-generation-only-not-a-deployment-secret",
        postgres_password="contract-generation-only-not-a-password",
        elasticsearch_password="contract-generation-only-not-a-password",
        minio_access_key="contract-generation-only-access-key",
        minio_secret_key="contract-generation-only-not-a-password",
    )
    return json.dumps(create_app(settings).openapi(), ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace the frozen contract")
    args = parser.parse_args()
    path = ROOT / "contracts" / "openapi.json"
    generated = serialized_contract()
    if args.write:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(generated, encoding="utf-8")
        print(f"Wrote {path.relative_to(ROOT)}")
        return 0
    if not path.is_file() or path.read_text(encoding="utf-8") != generated:
        print("OpenAPI drift: run .venv/bin/python scripts/check_contracts.py --write", file=sys.stderr)
        return 1
    print("OpenAPI contract is unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
