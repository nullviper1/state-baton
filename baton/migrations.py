"""Append-only SQLite revisions with a checked snapshot before mutation."""

import sqlite3
from contextlib import closing
from pathlib import Path

V1 = """
CREATE TABLE transfers (
 tenant TEXT NOT NULL, audience TEXT NOT NULL, reference TEXT NOT NULL,
 batch TEXT NOT NULL, packet BLOB NOT NULL, planner TEXT NOT NULL, reviewer TEXT,
 phase TEXT NOT NULL, last_seq INTEGER NOT NULL, last_at INTEGER NOT NULL,
 started INTEGER, revision INTEGER NOT NULL,
 PRIMARY KEY(tenant,audience,reference), UNIQUE(tenant,audience,batch)
);
CREATE TABLE reservations (
 tenant TEXT, workspace TEXT, audience TEXT, reference TEXT,
 PRIMARY KEY(tenant,workspace)
);
CREATE TABLE history (
 tenant TEXT, audience TEXT, reference TEXT, revision INTEGER,
 event BLOB, PRIMARY KEY(tenant,audience,reference,revision)
);
PRAGMA user_version=1;
"""
UPGRADES = {
    2: ("CREATE INDEX transfers_phase ON transfers(tenant,audience,phase)",),
    3: (
        "CREATE TABLE spent(tenant TEXT, file TEXT, PRIMARY KEY(tenant,file))",
        "CREATE TABLE watermarks(tenant TEXT, workspace TEXT, serial INTEGER, PRIMARY KEY(tenant,workspace))",
        "UPDATE transfers SET phase='held',revision=revision+1 WHERE phase IN ('removing','detached','importing')",
    ),
}
CURRENT = max(UPGRADES)
SCHEMA = (
    V1
    + "".join(sql + ";" for target in range(2, CURRENT + 1) for sql in UPGRADES[target])
    + f"PRAGMA user_version={CURRENT};"
)


def version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def validate(db: sqlite3.Connection) -> None:
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone() is not None
        or db.execute("SELECT service FROM config").fetchone()[0] != "state-baton/v1"
    ):
        raise ValueError("incompatible database")


def upgrade(path: Path, backup: Path) -> int:
    """Use with service stopped. Lock out writers and back up via a separate reader."""
    from .service import open_db

    with closing(open_db(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        validate(db)
        original = version(db)
        if original == CURRENT:
            return original
        if not 1 <= original < CURRENT:
            raise ValueError("unsupported database version")
        backup.touch(mode=0o600, exist_ok=False)
        with closing(open_db(path)) as reader, closing(open_db(backup)) as dst:
            reader.backup(dst)
            validate(dst)
            if version(dst) != original:
                raise ValueError("invalid pre-upgrade backup")
            dst.execute("PRAGMA journal_mode=DELETE")
        for target in range(original + 1, CURRENT + 1):
            for statement in UPGRADES[target]:
                db.execute(statement)
            db.execute(f"PRAGMA user_version={target}")
        db.execute("DELETE FROM pending")
        validate(db)
        db.commit()
        return version(db)
