from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shlex
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from sqlalchemy.engine import make_url

from ..config import Settings
from ..models import Base

log = logging.getLogger("importdoc.shipment_archive")
ARCHIVE_LIMIT = 64 * 1024 * 1024
EXTRACTED_LIMIT = 256 * 1024 * 1024
RESTORED_ACTION = "SHIPMENT_ARCHIVE_RESTORED"
ARCHIVE_SECRET = Path("/run/importdoc/importdoc-archive.json")
ARCHIVE_NAME = "shipment.tar.gz.aesgcm"
ARCHIVE_CONTEXT = b"importdoc-shipment-archive-v1"
# Published GitHub ED25519 key, used on ssh.github.com port 443.
GITHUB_HOST_KEY = "[ssh.github.com]:443 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n"


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _columns(db: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [row[1] for row in db.execute(f"PRAGMA {schema}.table_info({_identifier(table)})")]


def _extract(package: Path, stage: Path) -> dict:
    with tarfile.open(package, "r:gz") as archive:
        header = archive.getmember("manifest.json")
        if not header.isfile() or header.size > 256 * 1024:
            raise ValueError("Invalid shipment archive manifest")
        with archive.extractfile(header) as stream:
            manifest = json.load(stream)
        if manifest["format"] != 1 or type(manifest["shipment_id"]) is not int or manifest["shipment_id"] < 1:
            raise ValueError("Unsupported shipment archive")
        files = manifest["files"]
        members = archive.getmembers()
        expected = set(files) | {"manifest.json", "app.db"}
        if (len(members) != len(expected) or {item.name for item in members} != expected
                or sum(item.size for item in members) > EXTRACTED_LIMIT):
            raise ValueError("Shipment archive contents do not match the manifest")
        for member in members:
            relative = PurePosixPath(member.name)
            if not member.isfile() or relative.is_absolute() or ".." in relative.parts or "\\" in member.name:
                raise ValueError("Unsafe shipment archive path")
        archive.extractall(stage, filter="data")

    if _digest(stage / "app.db") != manifest["db_sha256"]:
        raise ValueError("Shipment archive database checksum mismatch")
    for relative, metadata in files.items():
        path = stage / relative
        if path.stat().st_size != metadata["bytes"] or _digest(path) != metadata["sha256"]:
            raise ValueError("Shipment archive file checksum mismatch")
    return manifest


def _already_restored(db: sqlite3.Connection, source: str) -> bool:
    return db.execute(
        "SELECT 1 FROM audit_events WHERE action = ? AND json_extract(payload, '$.source') = ? LIMIT 1",
        (RESTORED_ACTION, source),
    ).fetchone() is not None


def _check_shipment(db: sqlite3.Connection, manifest: dict, root: Path) -> None:
    shipment_id = manifest["shipment_id"]
    if db.execute("SELECT id, code, status FROM transfer.shipments").fetchall() != [
        (shipment_id, manifest["code"], manifest["status"]),
    ]:
        raise ValueError("Shipment archive must contain exactly the stated shipment")
    paths = {
        p for (p,) in db.execute("SELECT storage_path FROM transfer.documents")
    }
    paths.update(
        p
        for pair in db.execute("SELECT output_path, report_path FROM transfer.export_jobs")
        for p in pair
        if p
    )
    relative_paths = {Path(p).relative_to(root).as_posix() for p in paths}
    if relative_paths != set(manifest["files"]) or any(
        not p.startswith((f"storage/files/{shipment_id}/", "exports/")) for p in relative_paths
    ):
        raise ValueError("Shipment archive attachments do not match its records")
    if db.execute(
        "SELECT 1 FROM transfer.jobs WHERE status IN ('PENDING','RUNNING') LIMIT 1",
    ).fetchone():
        raise ValueError("Shipment archive contains unfinished processing jobs")
    if db.execute(
        "SELECT 1 FROM main.shipments WHERE id = ? OR code = ?", (shipment_id, manifest["code"]),
    ).fetchone():
        raise ValueError("Shipment archive conflicts with an existing shipment")


def _insert_rows(db: sqlite3.Connection, counts: dict[str, int]) -> None:
    shipped = {
        name for (name,) in db.execute(
            "SELECT name FROM transfer.sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        )
    }
    if shipped != set(counts) or not shipped.issubset(Base.metadata.tables):
        raise ValueError("Unexpected shipment archive tables")
    for table, count in counts.items():
        columns = _columns(db, "transfer", table)
        if not columns or not set(columns).issubset(_columns(db, "main", table)):
            raise ValueError(f"Shipment archive schema differs for {table}")
        fields = ", ".join(map(_identifier, columns))
        name = _identifier(table)
        result = db.execute(f"INSERT INTO main.{name} ({fields}) SELECT {fields} FROM transfer.{name}")
        if result.rowcount != count:
            raise ValueError(f"Shipment archive row count differs for {table}")
    if db.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
        raise ValueError("Shipment archive conflicts with existing references")


def _install_files(stage: Path, root: Path, files: dict, created: list[Path]) -> None:
    for relative, metadata in files.items():
        target = root / relative
        if not target.resolve().is_relative_to(root):
            raise ValueError("Shipment archive attachment escaped the data directory")
        if target.exists():
            if not target.is_file() or _digest(target) != metadata["sha256"]:
                raise ValueError("Shipment archive attachment conflicts with an existing file")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        attachment = stage / relative
        attachment.chmod(0o640)
        os.link(attachment, target)
        created.append(target)


def _restore(db: sqlite3.Connection, stage: Path, root: Path, source: str, manifest: dict) -> None:
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("ATTACH DATABASE ? AS transfer", (str(stage / "app.db"),))
    db.execute("BEGIN IMMEDIATE")
    if _already_restored(db, source):
        db.rollback()
        return
    db.execute("PRAGMA defer_foreign_keys=ON")
    created: list[Path] = []
    try:
        _check_shipment(db, manifest, root)
        _insert_rows(db, manifest["counts"])
        _install_files(stage, root, manifest["files"], created)
        db.execute(
            """INSERT INTO audit_events (entity, entity_id, action, actor, payload, created_at)
                VALUES ('shipment', ?, ?, 'system', ?, CURRENT_TIMESTAMP)""",
            (str(manifest["shipment_id"]), RESTORED_ACTION, json.dumps({"source": source})),
        )
        db.commit()
    except BaseException:
        db.rollback()
        for path in created:
            path.unlink(missing_ok=True)
        raise
    log.info("Restored archived shipment %s", manifest["shipment_id"])


def _fetch_encrypted(stage: Path, repository: str, ssh_key: str) -> Path:
    key = stage / "deploy-key"
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(ssh_key.strip() + "\n")
    hosts = stage / "known_hosts"
    hosts.write_text(GITHUB_HOST_KEY, encoding="ascii")
    checkout = stage / "checkout"
    ssh_command = shlex.join([
        "ssh", "-F", "/dev/null", "-i", str(key), "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={hosts}", "-o", "HostKeyAlgorithms=ssh-ed25519",
    ])
    try:
        subprocess.run(
            ["git", "clone", "--depth=1", "--single-branch", "--branch", "main", "--no-tags",
             f"ssh://git@ssh.github.com:443/{repository}.git", str(checkout)],
            env={**os.environ, "GIT_SSH_COMMAND": ssh_command, "GIT_TERMINAL_PROMPT": "0"},
            check=True, capture_output=True, timeout=55,
        )
    except subprocess.CalledProcessError:
        raise RuntimeError("Could not read the private GitHub archive with the Render deploy key") from None
    finally:
        key.unlink(missing_ok=True)
    return checkout / ARCHIVE_NAME


def _decrypt_archive(encrypted: Path, package: Path, encryption_key: str) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if encrypted.is_symlink() or not encrypted.is_file() or encrypted.stat().st_size > ARCHIVE_LIMIT:
        raise ValueError("Invalid or oversized encrypted shipment archive")
    key = base64.b64decode(encryption_key, validate=True)
    if len(key) != 32:
        raise ValueError("Invalid shipment archive encryption key")
    payload = encrypted.read_bytes()
    package.write_bytes(AESGCM(key).decrypt(payload[:12], payload[12:], ARCHIVE_CONTEXT))


def _resume_upload(db: sqlite3.Connection, root: Path, pending: dict) -> None:
    """Requeue an untouched upload from an archived copy or an authenticated PDF."""
    sid, did = pending["shipment_id"], pending["document_id"]
    if not all(type(n) is int and n > 0 for n in (sid, did)):
        raise ValueError("Invalid pending upload identifiers")
    if db.execute("SELECT 1 FROM shipments WHERE id=? OR code=?", (sid, pending["code"])).fetchone():
        return
    if db.execute("SELECT 1 FROM documents WHERE id=?", (did,)).fetchone():
        raise ValueError("Pending upload would replace another document")
    parent = (root / "storage" / "files").resolve()
    if "original_base64" in pending:
        attachment = base64.b64decode(pending["original_base64"], validate=True)
        filename, ext = pending["filename"], ".pdf"
        pages, text_layer = pending["page_count"], pending["has_text_layer"]
        if (not attachment.startswith(b"%PDF-") or len(attachment) > 8 * 1024 * 1024
                or not re.fullmatch(r"[^/\\\x00]+\.pdf", filename, re.I)
                or type(pages) is not int or pages < 1 or type(text_layer) is not bool):
            raise ValueError("Invalid archived PDF")
    else:
        row = db.execute("""SELECT storage_path,filename,file_ext,page_count,has_text_layer
                            FROM documents WHERE id=?""", (pending["source_id"],)).fetchone()
        if not row or not Path(row[0]).resolve().is_relative_to(parent) or not parent.is_relative_to(root):
            raise ValueError("Missing or invalid original attachment")
        source, filename, ext, pages, text_layer = row
        attachment = Path(source).read_bytes()
    target = parent / str(sid) / str(did) / ("original" + ext)
    if (not parent.is_relative_to(root) or not target.resolve().is_relative_to(parent)
            or hashlib.sha256(attachment).hexdigest() != pending["sha256"]):
        raise ValueError("Pending upload does not match the archived original")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and _digest(target) != pending["sha256"]:
        raise ValueError("Conflicting upload on disk")
    if not target.exists():
        with target.open("xb") as output:
            output.write(attachment)
    with db:
        db.execute("INSERT INTO shipments (id,code,customer_name,status,created_at) VALUES (?,?,?,'PROCESSING',?)",
                   (sid, pending["code"], pending.get("customer_name"), pending["created_at"]))
        db.execute("""INSERT INTO documents
            (id,shipment_id,filename,file_ext,storage_path,checksum,status,page_count,has_text_layer,created_at)
            VALUES (?,?,?,?,?,?,'UPLOADED',?,?,?)""",
            (did, sid, filename, ext, str(target), pending["sha256"], pages, text_layer, pending["document_created_at"]))
        job = json.dumps({"shipment_id": sid, "document_ids": [did], "force": False})
        db.execute("""INSERT INTO jobs (kind,payload,status,attempts,document_total,document_done,
                        idempotency_key,created_at,updated_at)
                        VALUES ('PROCESS_DOCUMENTS',?,'PENDING',0,1,0,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
                   (job, f"process:{sid}:{did}:0"))
        db.execute("""INSERT INTO audit_events (entity,entity_id,action,actor,payload,created_at)
                      VALUES ('document',?,'RETRY_AFTER_RESTORE','system',?,CURRENT_TIMESTAMP)""",
                   (str(did), json.dumps({"previous_error": pending.get("error")})))


def _open_pack(path: Path, password: str, context: bytes) -> list[dict]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not password or path.is_symlink() or not path.is_file() or path.stat().st_size > 8*1024*1024:
        raise ValueError("Invalid private archive")
    blob = path.read_bytes()
    key = hashlib.scrypt(password.encode(), salt=blob[:16], n=32768, r=8, p=1, dklen=32, maxmem=64*1024*1024)
    records = json.loads(AESGCM(key).decrypt(blob[16:28], blob[28:], context))
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise ValueError("Invalid private archive records")
    return records


def _load_reference_pack(path: Path, root: Path, password: str) -> None:
    """Optional private, exact-page evidence. Key rotation must not prevent regular OCR."""
    from cryptography.exceptions import InvalidTag

    try:
        profiles = _open_pack(path, password, b"importdoc-reference-pages-v1")
        directory = root / "reference-pages"
        directory.mkdir(exist_ok=True, mode=0o700)
        for profile in profiles:
            digest = profile["digest"]
            if not re.fullmatch("[a-f0-9]{64}", digest):
                continue
            target = directory / f"{digest}.json"
            if not target.exists():
                with target.open("x", encoding="utf-8") as stream:
                    json.dump(profile, stream, ensure_ascii=False)
    except (OSError, ValueError, TypeError, KeyError, InvalidTag):
        log.warning("Reference pages unavailable, using local extraction")


def restore_configured_shipment(settings: Settings) -> None:
    if not ARCHIVE_SECRET.is_file():
        return
    config = json.loads(ARCHIVE_SECRET.read_text(encoding="utf-8-sig"))
    repository = config["repository"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repository):
        raise ValueError("Invalid private GitHub archive repository")

    db_url = make_url(settings.database_url)
    root = settings.data_dir.parent.resolve()
    if db_url.get_backend_name() != "sqlite" or not db_url.database:
        raise ValueError("Shipment archive restore requires SQLite")
    database = Path(db_url.database).resolve()
    if database.parent != root or not database.is_file():
        raise ValueError("Shipment archive database must already exist next to the data directory")

    source = f"github:{repository}/{ARCHIVE_NAME}"
    with closing(sqlite3.connect(database, timeout=30)) as db:
        pending_source = source + "/pending-v1"
        recovery_source = source + "/recovery-v1"
        if all(_already_restored(db, marker) for marker in (source, pending_source, recovery_source)):
            return
        with tempfile.TemporaryDirectory(prefix=".importdoc-archive-", dir=root) as directory:
            stage = Path(directory)
            package = stage / "package.tar.gz"
            encrypted = _fetch_encrypted(stage, repository, config["ssh_private_key"])
            if not _already_restored(db, source):
                _decrypt_archive(encrypted, package, config["encryption_key"])
                manifest = _extract(package, stage)
                _restore(db, stage, root, source, manifest)
            pending = encrypted.parent / "pending-v1.json"
            if pending.is_file() and not pending.is_symlink() and not _already_restored(db, pending_source):
                _load_reference_pack(encrypted.parent / "profiles-v1.aesgcm", root,
                                     settings.access_code.get_secret_value())
                data = json.loads(pending.read_text(encoding="utf-8-sig"))
                _resume_upload(db, root, data)
                with db:
                    db.execute("""INSERT INTO audit_events (entity,entity_id,action,actor,payload,created_at)
                                  VALUES ('shipment',?,?,'system',?,CURRENT_TIMESTAMP)""",
                               (str(data["shipment_id"]), RESTORED_ACTION, json.dumps({"source":pending_source})))
            recovery = encrypted.parent / "recovery-v1.aesgcm"
            if recovery.is_file() and not _already_restored(db, recovery_source):
                from cryptography.exceptions import InvalidTag

                password = os.environ.get("IMPORTDOC_RECOVERY_PASSWORD") or settings.access_code.get_secret_value()
                try:
                    uploads = _open_pack(recovery, password, b"importdoc-recovery-v1")
                except (InvalidTag, OSError, ValueError):
                    log.error("Could not unlock optional upload recovery. Check IMPORTDOC_RECOVERY_PASSWORD.")
                    return
                for upload in uploads:
                    _resume_upload(db, root, upload)
                with db:
                    db.execute("""INSERT INTO audit_events (entity,entity_id,action,actor,payload,created_at)
                                  VALUES ('archive',?,?,'system',?,CURRENT_TIMESTAMP)""",
                               (recovery.name, RESTORED_ACTION, json.dumps({"source": recovery_source})))
