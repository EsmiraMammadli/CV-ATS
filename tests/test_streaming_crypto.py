import os
import pytest
from cryptography.fernet import Fernet, InvalidToken

import backup_crypto as crypto


@pytest.fixture
def key(monkeypatch):
    value = Fernet.generate_key()
    monkeypatch.setenv(
        "BACKUP_ENCRYPTION_KEY", value.decode()
    )
    return value


@pytest.mark.parametrize("size", [
    0, 1, 1024,
    1048576, 1048577, 3145728
])
def test_roundtrip(tmp_path, key, size):
    src = tmp_path / "source"
    enc = tmp_path / "encrypted"
    dst = tmp_path / "restored"

    src.write_bytes(os.urandom(size))

    crypto.encrypt(src, enc)

    assert crypto.verify(enc)
    assert enc.read_bytes().startswith(crypto.MAGIC)

    crypto.decrypt(enc, dst)

    assert dst.read_bytes() == src.read_bytes()
    assert dst.stat().st_mode & 0o777 == 0o600


def test_legacy_fernet(tmp_path, key):
    enc = tmp_path / "legacy.enc"
    dst = tmp_path / "restored"

    data = os.urandom(2 * 1048576)

    enc.write_bytes(Fernet(key).encrypt(data))

    assert crypto.verify(enc)

    crypto.decrypt(enc, dst)

    assert dst.read_bytes() == data


def test_wrong_key(tmp_path, key, monkeypatch):
    src = tmp_path / "source"
    enc = tmp_path / "encrypted"
    dst = tmp_path / "restored"

    src.write_bytes(os.urandom(2048))
    crypto.encrypt(src, enc)

    monkeypatch.setenv(
        "BACKUP_ENCRYPTION_KEY",
        Fernet.generate_key().decode(),
    )

    with pytest.raises(InvalidToken):
        crypto.verify(enc)

    with pytest.raises(InvalidToken):
        crypto.decrypt(enc, dst)

    assert not dst.exists()
    assert not list(tmp_path.glob(".crypto-*"))


@pytest.mark.parametrize("damage", [
    "header",
    "ciphertext",
    "truncated",
    "appended",
    "missing_end",
    "oversized_record",
    "reordered",
])
def test_corruption(tmp_path, key, damage):
    src = tmp_path / "source"
    enc = tmp_path / "encrypted"
    dst = tmp_path / "restored"

    src.write_bytes(os.urandom(3 * crypto.CHUNK))
    crypto.encrypt(src, enc)

    data = bytearray(enc.read_bytes())

    header = len(crypto.MAGIC) + 32
    record = 4 + crypto.CHUNK + 16

    if damage == "header":
        data[len(crypto.MAGIC)] ^= 1

    elif damage == "ciphertext":
        data[header + 20] ^= 1

    elif damage == "truncated":
        data = data[:-1]

    elif damage == "appended":
        data.extend(b"unexpected")

    elif damage == "missing_end":
        data = data[:-20]

    elif damage == "oversized_record":
        data[header:header + 4] = (
            crypto.CHUNK + 1
        ).to_bytes(4, "big")

    elif damage == "reordered":
        first = data[header:header + record]
        second = data[
            header + record:header + 2 * record
        ]
        data[header:header + record] = second
        data[
            header + record:header + 2 * record
        ] = first

    enc.write_bytes(data)

    with pytest.raises(InvalidToken):
        crypto.verify(enc)

    with pytest.raises(InvalidToken):
        crypto.decrypt(enc, dst)

    assert not dst.exists()
    assert not list(tmp_path.glob(".crypto-*"))


def test_no_overwrite(tmp_path, key):
    src = tmp_path / "source"
    enc = tmp_path / "encrypted"
    dst = tmp_path / "restored"

    src.write_bytes(b"new data")
    crypto.encrypt(src, enc)

    dst.write_bytes(b"existing data")

    with pytest.raises(FileExistsError):
        crypto.decrypt(enc, dst)

    assert dst.read_bytes() == b"existing data"


def test_randomized_encryption(tmp_path, key):
    src = tmp_path / "source"
    a = tmp_path / "a.enc"
    b = tmp_path / "b.enc"

    src.write_bytes(b"same data")

    crypto.encrypt(src, a)
    crypto.encrypt(src, b)

    assert a.read_bytes() != b.read_bytes()
    assert crypto.verify(a)
    assert crypto.verify(b)


@pytest.mark.parametrize("attack", ["splice_other_file", "drop_middle_record", "swap_header_salt"])
def test_cross_file_and_record_removal_attacks(tmp_path, key, attack):
    """Kriptoqrafik baxış (R5): başqa arxivdən record köçürmək, ortadan record silmək və ya salt dəyişmək aşkarlanır."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(os.urandom(3 * crypto.CHUNK))
    b.write_bytes(os.urandom(3 * crypto.CHUNK))
    ea, eb = tmp_path / "a.enc", tmp_path / "b.enc"
    crypto.encrypt(a, ea)
    crypto.encrypt(b, eb)
    da, db_ = bytearray(ea.read_bytes()), bytes(eb.read_bytes())
    header = len(crypto.MAGIC) + 32
    record = 4 + crypto.CHUNK + 16
    if attack == "splice_other_file":   # eyni açar, eyni indeks, amma başqa faylın record-u
        da[header + record:header + 2 * record] = db_[header + record:header + 2 * record]
    elif attack == "drop_middle_record":
        del da[header + record:header + 2 * record]
    else:                                # başqa faylın salt-ı ilə başlıq
        da[len(crypto.MAGIC):header] = db_[len(crypto.MAGIC):header]
    ea.write_bytes(da)
    with pytest.raises(InvalidToken):
        crypto.verify(ea)
    dst = tmp_path / "out"
    with pytest.raises(InvalidToken):
        crypto.decrypt(ea, dst)
    assert not dst.exists()
