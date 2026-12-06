"""Secrets at rest: algorithm-tagged values, legacy Fernet read, re-sealing."""
import json

import pytest
from cryptography.fernet import Fernet

from app import crypto, db


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr("app.crypto.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.crypto.SECRET_KEY_PATH", tmp_path / "secret.key")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("CRYPTO_ALG", raising=False)
    crypto.reset()
    yield tmp_path
    crypto.reset()


def test_roundtrip_default_is_aes256gcm(env):
    sealed = crypto.encrypt("hunter2")
    assert sealed.startswith("enc:aes256gcm:") and "hunter2" not in sealed
    assert crypto.decrypt(sealed) == "hunter2"
    assert crypto.encrypt("hunter2") != sealed          # fresh nonce every time
    assert crypto.encrypt(sealed) == sealed             # never double-encrypts


@pytest.mark.parametrize("alg", list(crypto.ALGORITHMS))
def test_every_algorithm(env, monkeypatch, alg):
    monkeypatch.setenv("CRYPTO_ALG", alg)
    sealed = crypto.encrypt("парола")
    assert crypto.algorithm_of(sealed) == alg and crypto.decrypt(sealed) == "парола"


def test_tampering_and_wrong_key_give_empty(env, monkeypatch):
    sealed = crypto.encrypt("secret")
    head, blob = sealed.rsplit(":", 1)
    flipped = blob[:-2] + ("A" if blob[-2] != "A" else "B") + blob[-1]
    assert crypto.decrypt(f"{head}:{flipped}") == ""
    crypto.reset()
    (env / "secret.key").write_bytes(Fernet.generate_key())
    assert crypto.decrypt(sealed) == ""


def test_unknown_algorithm_rejected(env, monkeypatch):
    monkeypatch.setenv("CRYPTO_ALG", "rot13")
    with pytest.raises(RuntimeError):
        crypto.encrypt("x")


def test_legacy_fernet_values_are_resealed(env):
    db.init()
    legacy = "enc:" + Fernet(crypto._master_key()).encrypt(b"old-pass").decode()
    with db.connect() as c:
        c.execute("INSERT INTO sources (provider, name, enabled, settings, created_at) VALUES (?,?,?,?,?)",
                  ("electrohold", "Ток", 1, json.dumps({"username": "u", "password": legacy}), db.now()))
        c.execute("INSERT INTO settings (key, value) VALUES ('api', ?)", (json.dumps({"token": legacy}),))
    assert crypto.algorithm_of(legacy) == "fernet" and crypto.decrypt(legacy) == "old-pass"

    assert db.reencrypt_secrets() == 2
    with db.connect() as c:
        stored = json.loads(c.execute("SELECT settings FROM sources").fetchone()[0])
    assert stored["password"].startswith("enc:aes256gcm:") and stored["username"] == "u"
    assert db.list_sources()[0]["settings"]["password"] == "old-pass"
    assert db.get_setting("api")["token"] == "old-pass"
    assert db.reencrypt_secrets() == 0                   # idempotent


def test_switching_algorithm_reseals(env, monkeypatch):
    db.init()
    db.set_setting("api", {"token": "tok"})
    monkeypatch.setenv("CRYPTO_ALG", "chacha20poly1305")
    assert db.reencrypt_secrets() == 1
    with db.connect() as c:
        assert json.loads(c.execute("SELECT value FROM settings").fetchone()[0])["token"].startswith(
            "enc:chacha20poly1305:")
    assert db.get_setting("api")["token"] == "tok"
