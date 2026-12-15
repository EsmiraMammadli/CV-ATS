"""Encrypted Oracle Object Storage backups."""

import hashlib
import os
import re
import tempfile
from pathlib import Path


def enabled():
    return os.getenv("BACKUP_OCI_ENABLED", "0") == "1"


def settings():
    config = {
        "region": os.getenv("BACKUP_OCI_REGION", "").strip(),
        "namespace": os.getenv("BACKUP_OCI_NAMESPACE", "").strip(),
        "bucket": os.getenv("BACKUP_OCI_BUCKET", "").strip(),
    }
    if not all(config.values()):
        raise ValueError("Oracle backup configuration incomplete")
    return config


def client():
    import oci

    cfg = settings()
    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()

    return oci.object_storage.ObjectStorageClient(
        {"region": cfg["region"]},
        signer=signer,
        timeout=(10, 120),
        retry_strategy=oci.retry.NoneRetryStrategy(),
    )


def sha256_file(path):
    digest = hashlib.sha256()

    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1048576), b""):
            digest.update(chunk)

    return digest.hexdigest()


def _md5_file(path):
    import base64

    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1048576), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def validate_name(name):
    if not re.fullmatch(
        r"ats-backup-\d{8}-\d{6}-\d{6}\.tar\.gz\.enc",
        name,
    ):
        raise ValueError("Invalid encrypted backup name")

    return name


def object_name(name):
    return "backups/" + validate_name(name)


def verify_remote(api, cfg, key, digest, size):
    result = api.head_object(
        cfg["namespace"],
        cfg["bucket"],
        key,
    )

    headers = {
        k.lower(): v for k, v in result.headers.items()
    }

    if headers.get("opc-meta-sha256") != digest:
        raise ValueError("Oracle SHA256 metadata mismatch")

    if int(headers.get("content-length", "-1")) != size:
        raise ValueError("Oracle object size mismatch")


def retry_delays():
    raw = os.getenv("BACKUP_OCI_RETRY_SECONDS", "60,300,900")
    delays = tuple(int(x.strip()) for x in raw.split(","))
    if not delays or any(x <= 0 or x > 86400 for x in delays):
        raise ValueError("Invalid Oracle retry delays")
    return delays


def upload(path):
    import fcntl

    path = Path(path)
    validate_name(path.name)

    lock_path = path.parent / ".oracle-upload.lock"

    with lock_path.open("a+b") as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return _upload_locked(path)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _upload_locked(path):
    import oci
    import backup_crypto

    path = Path(path)

    if not enabled():
        raise RuntimeError("Oracle backup disabled")

    if not backup_crypto.cipher():
        raise ValueError("Backup encryption key required")

    if not path.is_file() or path.is_symlink():
        raise ValueError("Invalid backup file")

    # Authenticate the archive without loading it into RAM.
    backup_crypto.verify(path)

    key = object_name(path.name)
    digest = sha256_file(path)
    size = path.stat().st_size

    cfg = settings()
    api = client()

    try:
        with path.open("rb") as source:
            api.put_object(
                cfg["namespace"],
                cfg["bucket"],
                key,
                source,
                content_length=size,
                content_type="application/octet-stream",
                if_none_match="*",
                opc_meta={"sha256": digest},
                content_md5=_md5_file(path),
            )

    except oci.exceptions.ServiceError as exc:
        if exc.status != 412:
            raise

        # Existing object must match this exact archive.
        verify_remote(api, cfg, key, digest, size)

        return {
            "object": key,
            "sha256": digest,
            "size": size,
            "duplicate": True,
        }

    verify_remote(api, cfg, key, digest, size)

    return {
        "object": key,
        "sha256": digest,
        "size": size,
        "duplicate": False,
    }


def download(name, destination):
    name = validate_name(name)
    key = object_name(name)

    cfg = settings()
    api = client()

    destination = Path(destination)

    if destination.name != name:
        raise ValueError("Destination filename mismatch")

    if destination.exists():
        raise FileExistsError("Destination already exists")

    destination.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    result = api.get_object(
        cfg["namespace"],
        cfg["bucket"],
        key,
    )

    headers = {
        k.lower(): v for k, v in result.headers.items()
    }

    expected = headers.get("opc-meta-sha256", "")
    size = int(headers.get("content-length", "-1"))

    temporary = None

    try:
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("Missing or invalid SHA256")

        digest = hashlib.sha256()
        written = 0

        with tempfile.NamedTemporaryFile(
            dir=destination.parent,
            prefix=".oracle-",
            suffix=".part",
            delete=False,
        ) as target:

            temporary = Path(target.name)
            os.chmod(temporary, 0o600)

            for chunk in result.data.raw.stream(
                1048576,
                decode_content=False,
            ):
                target.write(chunk)
                digest.update(chunk)
                written += len(chunk)

            target.flush()
            os.fsync(target.fileno())

        if digest.hexdigest() != expected:
            raise ValueError("Downloaded backup SHA256 mismatch")

        if written != size:
            raise ValueError("Downloaded backup size mismatch")

        # Atomic publication without overwriting another file.
        os.link(temporary, destination)

        return str(destination)

    finally:
        result.data.close()

        if temporary is not None:
            temporary.unlink(missing_ok=True)


def bucket_usage_bytes():
    """Aggregate current object sizes without collecting names or widening IAM."""
    api = client()
    cfg = settings()
    total = 0
    start = None
    while True:
        page = api.list_objects(cfg["namespace"], cfg["bucket"], fields="size", start=start).data
        total += sum(obj.size for obj in page.objects)
        if not page.next_start_with:
            return total
        if page.next_start_with == start:
            raise ValueError("Oracle listing cursor did not advance")
        start = page.next_start_with
