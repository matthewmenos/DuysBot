"""
backup.py - Automated PostgreSQL database backup
Runs pg_dump daily, saving a compressed, Fernet-encrypted dump to backups/.
Keeps last 7 backups.
"""

import logging
import os
import subprocess
from datetime import datetime
from pathlib import Path

from config import (
    DATABASE_URL,
    ENCRYPTION_KEY,
    BACKUP_ENCRYPTION_KEY,
    BACKUP_BUCKET,
    BACKUP_REGION,
    BACKUP_ENDPOINT,
    BACKUP_ACCESS_KEY_ID,
    BACKUP_SECRET_ACCESS_KEY,
    BACKUP_RESTORE_DATABASE_URL,
)

logger = logging.getLogger(__name__)
BACKUP_DIR  = Path("backups")
MAX_BACKUPS = 7  # keep last 7 daily backups


def run_backup() -> str:
    """
    Run ``pg_dump`` on the PostgreSQL database, encrypt the dump with Fernet,
    and save to ``backups/db_backup_YYYY-MM-DD_HHMMSS.dump.enc``.
    Returns the backup file path on success, raises on failure.
    """
    backup_key = BACKUP_ENCRYPTION_KEY or ENCRYPTION_KEY
    if not backup_key:
        raise RuntimeError("Backup aborted: BACKUP_ENCRYPTION_KEY or ENCRYPTION_KEY is not configured.")

    BACKUP_DIR.mkdir(exist_ok=True)
    ts   = datetime.utcnow().strftime("%Y-%m-%d_%H%M%S")
    dest = BACKUP_DIR / f"db_backup_{ts}.dump.enc"

    # pg_dump with --format=custom produces a compact, compressed binary dump
    cmd = [
        "pg_dump",
        "--dbname", DATABASE_URL,
        "--format=custom",
        "--no-owner",
        "--no-privileges",
    ]
    logger.info("Running pg_dump for backup ...")
    result = subprocess.run(cmd, capture_output=True)

    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"pg_dump failed (exit {result.returncode}): {stderr}")

    raw_data = result.stdout
    if not raw_data:
        raise RuntimeError("pg_dump produced no output — check DATABASE_URL and server availability.")

    try:
        from cryptography.fernet import Fernet
        f = Fernet(backup_key.encode() if isinstance(backup_key, str) else backup_key)
        data = f.encrypt(raw_data)
        logger.info("Backup encrypted with Fernet.")
    except Exception as enc_err:
        raise RuntimeError(f"Backup aborted: encryption failed ({enc_err})") from enc_err

    dest.write_bytes(data)
    logger.info(f"Database backed up → {dest} ({dest.stat().st_size // 1024} KB)")

    verify_backup(dest, backup_key)
    upload_backup(dest)

    # Prune old backups
    _prune_old_backups()
    return str(dest)


def verify_backup(path: Path, key: str) -> None:
    """Decrypt and validate that pg_dump produced a readable custom archive."""
    try:
        from cryptography.fernet import Fernet
        decrypted = Fernet(key.encode() if isinstance(key, str) else key).decrypt(path.read_bytes())
    except Exception as exc:
        raise RuntimeError(f"Backup verification failed: cannot decrypt ({exc})") from exc

    import tempfile
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as tmp:
            tmp.write(decrypted)
            temp_path = tmp.name
        result = subprocess.run(
            ["pg_restore", "--list", temp_path],
            capture_output=True,
        )
        if result.returncode != 0:
            detail = result.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"Backup verification failed: pg_restore --list ({detail})")
        if not result.stdout:
            raise RuntimeError("Backup verification failed: archive has no catalog entries")

        if not BACKUP_RESTORE_DATABASE_URL:
            raise RuntimeError(
                "Backup verification failed: BACKUP_RESTORE_DATABASE_URL is not configured"
            )
        restore = subprocess.run(
            [
                "pg_restore",
                "--dbname", BACKUP_RESTORE_DATABASE_URL,
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-privileges",
                temp_path,
            ],
            capture_output=True,
        )
        if restore.returncode != 0:
            detail = restore.stderr.decode(errors="replace").strip()
            raise RuntimeError(
                f"Backup restore verification failed ({restore.returncode}): {detail}"
            )
    except FileNotFoundError as exc:
        raise RuntimeError("Backup verification failed: pg_restore is not installed") from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def upload_backup(path: Path) -> str | None:
    """Upload to configured S3-compatible object storage when available."""
    if not BACKUP_BUCKET:
        return None
    try:
        import boto3
        kwargs = {}
        if BACKUP_REGION:
            kwargs["region_name"] = BACKUP_REGION
        if BACKUP_ENDPOINT:
            kwargs["endpoint_url"] = BACKUP_ENDPOINT
        if BACKUP_ACCESS_KEY_ID and BACKUP_SECRET_ACCESS_KEY:
            kwargs["aws_access_key_id"] = BACKUP_ACCESS_KEY_ID
            kwargs["aws_secret_access_key"] = BACKUP_SECRET_ACCESS_KEY
        client = boto3.client("s3", **kwargs)
        client.upload_file(str(path), BACKUP_BUCKET, f"duysbot/{path.name}")
        logger.info("Encrypted backup uploaded to object storage.")
        return f"s3://{BACKUP_BUCKET}/duysbot/{path.name}"
    except Exception as exc:
        raise RuntimeError(f"Encrypted backup object upload failed: {exc}") from exc


def _prune_old_backups():
    """Delete oldest backups beyond MAX_BACKUPS."""
    backups = sorted(
        list(BACKUP_DIR.glob("db_backup_*.dump.enc"))
        + list(BACKUP_DIR.glob("db_backup_*.dump"))
        + list(BACKUP_DIR.glob("db_backup_*.sql.enc"))
        + list(BACKUP_DIR.glob("db_backup_*.sql")),
        key=os.path.getmtime,
    )
    while len(backups) > MAX_BACKUPS:
        old = backups.pop(0)
        old.unlink()
        logger.info(f"Removed old backup: {old.name}")


def get_backup_list() -> list:
    """Return a list of backed-up database dumps, newest first."""
    if not BACKUP_DIR.exists():
        return []
    backups = sorted(
        list(BACKUP_DIR.glob("db_backup_*.dump.enc"))
        + list(BACKUP_DIR.glob("db_backup_*.dump"))
        + list(BACKUP_DIR.glob("db_backup_*.sql.enc"))
        + list(BACKUP_DIR.glob("db_backup_*.sql")),
        key=os.path.getmtime,
        reverse=True,
    )
    return [
        {
            "name":    b.name,
            "size_kb": b.stat().st_size // 1024,
            "created": datetime.utcfromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M UTC"),
        }
        for b in backups
    ]
