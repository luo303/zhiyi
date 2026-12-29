from pathlib import Path

import pytest

from app.db.migrate import MIGRATIONS_DIR, MigrationError, load_migrations


def test_real_migrations_load_in_order() -> None:
    migrations = load_migrations()
    assert [migration.version for migration in migrations] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    assert all(migration.up_sql.strip() for migration in migrations)


def test_load_rejects_missing_down(tmp_path: Path) -> None:
    (tmp_path / "0001_one.up.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError):
        load_migrations(tmp_path)


def test_load_rejects_duplicate_versions(tmp_path: Path) -> None:
    for direction in ("up", "down"):
        (tmp_path / f"0001_first.{direction}.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "0001_second.up.sql").write_text("SELECT 2;", encoding="utf-8")
    (tmp_path / "0001_second.down.sql").write_text("SELECT 2;", encoding="utf-8")
    with pytest.raises(MigrationError):
        load_migrations(tmp_path)


def test_repo_migrations_dir_has_files() -> None:
    assert MIGRATIONS_DIR.is_dir()
