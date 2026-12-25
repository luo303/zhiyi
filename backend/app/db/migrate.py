"""Raw-SQL migration runner modelled after GoForge: 0001_name.up/down.sql + schema_migrations."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import psycopg

from app.db.connection import connect

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
_FILE_RE = re.compile(r"^(?P<version>\d+)_(?P<name>.+)\.(?P<direction>up|down)\.sql$")


class MigrationError(RuntimeError):
    """Configuration or execution error for the migration runner."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up_sql: str
    down_sql: str


@dataclass(frozen=True)
class MigrationStatus:
    version: int
    dirty: bool


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    if not directory.is_dir():
        raise MigrationError(f"迁移目录不存在：{directory}")
    ups: dict[int, tuple[str, str]] = {}
    downs: dict[int, tuple[str, str]] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix != ".sql":
            continue
        match = _FILE_RE.match(path.name)
        if match is None:
            raise MigrationError(f"迁移文件命名不合法：{path.name}")
        version = int(match.group("version"))
        if version <= 0:
            raise MigrationError(f"迁移版本号必须为正整数：{path.name}")
        direction = match.group("direction")
        name = match.group("name")
        sql = path.read_text(encoding="utf-8")
        target = ups if direction == "up" else downs
        if version in target:
            raise MigrationError(f"迁移版本 {version} 的 {direction} 文件重复")
        target[version] = (name, sql)
    versions = sorted(set(ups) | set(downs))
    migrations: list[Migration] = []
    for version in versions:
        if version not in ups:
            raise MigrationError(f"迁移 {version} 缺少 up 文件")
        if version not in downs:
            raise MigrationError(f"迁移 {version} 缺少 down 文件")
        up_name, up_sql = ups[version]
        down_name, down_sql = downs[version]
        if up_name != down_name:
            raise MigrationError(f"迁移 {version} 的 up/down 文件名不一致")
        migrations.append(Migration(version, up_name, up_sql, down_sql))
    return migrations


class MigrationRunner:
    """Sequential migrations with a dirty marker for crash recovery."""

    def __init__(self, conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR):
        if not conn.autocommit:
            raise MigrationError("迁移连接必须开启 autocommit")
        self.conn = conn
        self.directory = directory

    def ensure_table(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    bigint      PRIMARY KEY,
                dirty      boolean     NOT NULL DEFAULT false,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )

    def status(self) -> MigrationStatus:
        row = self.conn.execute(
            "SELECT to_regclass('public.schema_migrations') AS existing"
        ).fetchone()
        if row is None or row["existing"] is None:
            return MigrationStatus(version=0, dirty=False)
        row = self.conn.execute(
            "SELECT version, dirty FROM schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return MigrationStatus(version=0, dirty=False)
        return MigrationStatus(version=int(row["version"]), dirty=bool(row["dirty"]))

    def latest(self) -> int:
        migrations = load_migrations(self.directory)
        return migrations[-1].version if migrations else 0

    def _apply(self, version: int, sql_text: str) -> None:
        self.conn.execute(
            "INSERT INTO schema_migrations (version, dirty) VALUES (%s, true) "
            "ON CONFLICT (version) DO UPDATE SET dirty = true",
            (version,),
        )
        try:
            with self.conn.transaction():
                self.conn.execute(sql_text)
        except Exception as exc:
            raise MigrationError(f"执行迁移 {version} 失败：{exc}") from exc
        self.conn.execute(
            "UPDATE schema_migrations SET dirty = false, applied_at = now() WHERE version = %s",
            (version,),
        )

    def up(self) -> MigrationStatus:
        migrations = load_migrations(self.directory)
        self.ensure_table()
        status = self.status()
        if status.dirty:
            raise MigrationError(self._dirty_message(status.version))
        for migration in migrations:
            if migration.version <= status.version:
                continue
            self._apply(migration.version, migration.up_sql)
        return self.status()

    def down(self) -> MigrationStatus:
        migrations = load_migrations(self.directory)
        self.ensure_table()
        status = self.status()
        if status.dirty:
            raise MigrationError(self._dirty_message(status.version))
        if status.version == 0:
            raise MigrationError("没有可回滚的迁移")
        target = next((m for m in migrations if m.version == status.version), None)
        if target is None:
            raise MigrationError(f"找不到版本 {status.version} 的迁移文件")
        self._apply(target.version, target.down_sql)
        self.conn.execute("DELETE FROM schema_migrations WHERE version = %s", (target.version,))
        return self.status()

    def force(self, version: int) -> MigrationStatus:
        if version < 0:
            raise MigrationError("force 的版本号不能为负数")
        self.ensure_table()
        with self.conn.transaction():
            self.conn.execute("DELETE FROM schema_migrations")
            if version > 0:
                self.conn.execute(
                    "INSERT INTO schema_migrations (version, dirty) VALUES (%s, false)",
                    (version,),
                )
        return self.status()

    @staticmethod
    def _dirty_message(version: int) -> str:
        return (
            f"迁移 {version} 处于 dirty 状态（上次执行中断）。"
            "检查数据库后使用 down 回滚，或 force N 修正版本标记。"
        )


def _print_status(runner: MigrationRunner) -> None:
    status = runner.status()
    latest = runner.latest()
    state = "DIRTY" if status.dirty else "clean"
    print(f"version: {status.version} ({state}), latest: {latest}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.db.migrate",
        description="执行 backend/migrations 下的原生 SQL 迁移。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("up", help="执行所有未应用的迁移")
    subparsers.add_parser("down", help="回滚最近一个迁移")
    subparsers.add_parser("version", help="查看当前版本与 dirty 状态")
    force = subparsers.add_parser("force", help="仅修正版本标记，不执行 SQL")
    force.add_argument("version", type=int)
    args = parser.parse_args(argv)

    try:
        with connect(autocommit=True) as conn:
            runner = MigrationRunner(conn)
            if args.command == "up":
                runner.up()
            elif args.command == "down":
                runner.down()
            elif args.command == "force":
                runner.force(args.version)
            _print_status(runner)
    except (MigrationError, psycopg.Error) as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"migrate: configuration error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
