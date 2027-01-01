import os

os.environ.setdefault("ENCRYPTION_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

import backup


def test_backup_aborts_before_pg_dump_when_key_missing(monkeypatch):
    monkeypatch.setattr(backup, "ENCRYPTION_KEY", "")
    monkeypatch.setattr(backup, "BACKUP_ENCRYPTION_KEY", "")

    def unexpected(*args, **kwargs):
        raise AssertionError("pg_dump should not run")

    monkeypatch.setattr(backup.subprocess, "run", unexpected)

    try:
        backup.run_backup()
    except RuntimeError as exc:
        assert "ENCRYPTION_KEY" in str(exc)
    else:
        raise AssertionError("backup should have aborted")
