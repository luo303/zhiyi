"""Opt-in minimal SiliconFlow Embedding probe; never reads course material or secrets.

The script is a no-op unless run with the explicit --execute flag and after the
user has authorized use of the deployment key, request count and budget.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="explicitly allow one minimal real embedding request",
    )
    args = parser.parse_args(argv)
    if not args.execute:
        print(
            "NOT_RUN: real model probe disabled; pass --execute only after "
            "explicit user authorization of key usage, request count and budget."
        )
        return 0

    from app.adapters.models.errors import ModelProviderError
    from app.adapters.models.siliconflow import SiliconFlowEmbeddingProvider
    from app.core.config import load_settings_or_raise

    try:
        settings = load_settings_or_raise()
        provider = SiliconFlowEmbeddingProvider(settings)
        batch = asyncio.run(provider.embed(["ping"], purpose="embedding"))
    except ModelProviderError as error:
        print(json.dumps({"status": "FAILED", "error_code": error.code}))
        return 1
    except Exception:
        print(json.dumps({"status": "FAILED", "error_code": "MODEL_UNAVAILABLE"}))
        return 1

    print(
        json.dumps(
            {
                "status": "OK",
                "actual_model": batch.actual_model,
                "dimensions": batch.dimensions,
                "vector_count": len(batch.vectors),
                "usage": dict(batch.usage),
                "provider_request_id": batch.provider_request_id,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
