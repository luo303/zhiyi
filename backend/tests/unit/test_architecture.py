import ast
from pathlib import Path


def test_domain_does_not_import_framework_or_external_adapters() -> None:
    forbidden = {"fastapi", "sqlalchemy", "httpx", "requests", "openai", "elasticsearch", "minio"}
    for path in (Path(__file__).parents[2] / "app" / "domain").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = {node.module.split(".")[0]}
            else:
                continue
            assert not names & forbidden, f"{path}: {names & forbidden}"
