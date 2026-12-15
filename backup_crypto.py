"""Versioned authenticated backup encryption with bounded-memory records."""

import os
import base64
import struct
import tempfile

from cryptography.fernet import Fernet, InvalidToken
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

MAGIC = b"CVATSENC2"
CHUNK = 1024 * 1024
LEGACY_LIMIT = 128 * 1024 * 1024


def cipher():
    key = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    return Fernet(key.encode()) if key else None


def _aead(salt):
    if cipher() is None:
        raise ValueError("BACKUP_ENCRYPTION_KEY required")

    raw = base64.urlsafe_b64decode(
        os.environ["BACKUP_ENCRYPTION_KEY"].strip()
    )

    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=b"cvats-backup-v2",
    ).derive(raw)

    return AESGCM(key)


def _nonce(index):
    return index.to_bytes(12, "big")


def _aad(header, index, length):
    return header + struct.pack(">QI", index, length)


def _read_exact(source, length):
    data = source.read(length)
    if len(data) != length:
        raise InvalidToken
    return data


def _atomic_output(target, writer):
    target = os.path.abspath(target)

    fd, temporary = tempfile.mkstemp(
        prefix=".crypto-",
        suffix=".part",
        dir=os.path.dirname(target),
    )

    try:
        with os.fdopen(fd, "wb") as dst:
            writer(dst)
            dst.flush()
            os.fsync(dst.fileno())

        # Publish only after successful completion.
        # Never overwrite an existing destination.
        os.link(temporary, target)

    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def encrypt(source, target):
    salt = os.urandom(32)
    aead = _aead(salt)
    header = MAGIC + salt

    def write(dst):
        dst.write(header)

        with open(source, "rb") as src:
            index = 0

            while True:
                block = src.read(CHUNK)
                length = len(block)

                dst.write(struct.pack(">I", length))
                dst.write(
                    aead.encrypt(
                        _nonce(index),
                        block,
                        _aad(header, index, length),
                    )
                )

                index += 1

                # Authenticated end-of-stream marker.
                if length == 0:
                    break

    _atomic_output(target, write)


def _decode(source, target=None):
    f = cipher()

    if f is None:
        raise ValueError("BACKUP_ENCRYPTION_KEY required")

    with open(source, "rb") as src:
        magic = src.read(len(MAGIC))

        if magic != MAGIC:
            # Compatibility with existing Fernet archives.
            src.seek(0)
            token = src.read(LEGACY_LIMIT + 1)

            if len(token) > LEGACY_LIMIT:
                raise ValueError(
                    "Legacy backup exceeds safe memory limit"
                )

            plain = f.decrypt(token)

            if target is not None:
                target.write(plain)

            return

        salt = _read_exact(src, 32)
        header = MAGIC + salt
        aead = _aead(salt)
        index = 0

        while True:
            length = struct.unpack(
                ">I", _read_exact(src, 4)
            )[0]

            if length > CHUNK:
                raise InvalidToken

            encrypted = _read_exact(src, length + 16)

            try:
                plain = aead.decrypt(
                    _nonce(index),
                    encrypted,
                    _aad(header, index, length),
                )
            except InvalidTag as exc:
                raise InvalidToken from exc

            index += 1

            if length == 0:
                if src.read(1):
                    raise InvalidToken
                return

            if target is not None:
                target.write(plain)


def decrypt(source, target):
    _atomic_output(
        target,
        lambda dst: _decode(source, dst),
    )


def verify(source):
    """Authenticate the entire archive without writing plaintext."""
    _decode(source)
    return True
