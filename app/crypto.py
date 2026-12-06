"""Encryption of secrets at rest (provider passwords, API tokens).

Every stored value names the algorithm that sealed it:

    enc:<alg>:<base64url(nonce | ciphertext | tag)>

so the algorithm can be swapped without breaking what is already stored:
values are decrypted by whatever algorithm they name and re-sealed with the
current one on startup (`db.reencrypt_secrets`). Pick it with CRYPTO_ALG.

Algorithms (all 256-bit keys; Grover's algorithm halves the effective
strength of a symmetric key, so 256-bit keys keep ~128-bit security against
a quantum attacker; the post-quantum KEMs/signatures (ML-KEM, ML-DSA) are for
key exchange and signing, which encryption at rest with a local key does not
involve):

- aes256gcm         AES-256-GCM, default
- chacha20poly1305  ChaCha20-Poly1305
- fernet            AES-128-CBC + HMAC (pre-0.7 format, `enc:<token>`), read-only

Each algorithm gets its own key, derived with HKDF-SHA256 from the master key
(SECRET_KEY env, otherwise DATA_DIR/secret.key, 32 random bytes in
base64url, generated on first start). Losing the master key means
re-entering secrets, not losing data.
"""
import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import DATA_DIR, SECRET_KEY_PATH

PREFIX = "enc:"
AAD = b"utility-hub"
NONCE = 12

_master = None
_fernet = None
_keys = {}


def reset():
    """Forget the cached master/derived keys (tests, key change)."""
    global _master, _fernet
    _master = _fernet = None
    _keys.clear()


def _master_key():
    global _master
    if _master is None:
        key = os.environ.get("SECRET_KEY", "").encode()
        if not key:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            if not SECRET_KEY_PATH.exists():
                SECRET_KEY_PATH.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
                SECRET_KEY_PATH.chmod(0o600)
            key = SECRET_KEY_PATH.read_bytes().strip()
        _master = key
    return _master


def _derive(alg):
    if alg not in _keys:
        raw = base64.urlsafe_b64decode(_master_key())
        _keys[alg] = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                          info=f"utility-hub/{alg}".encode()).derive(raw)
    return _keys[alg]


class _Aead:
    def __init__(self, alg, cls):
        self.alg, self.cls = alg, cls

    def _aead(self):
        return self.cls(_derive(self.alg))

    def seal(self, plain: bytes) -> bytes:
        nonce = os.urandom(NONCE)
        return nonce + self._aead().encrypt(nonce, plain, AAD)

    def open(self, blob: bytes) -> bytes:
        return self._aead().decrypt(blob[:NONCE], blob[NONCE:], AAD)


ALGORITHMS = {
    "aes256gcm": _Aead("aes256gcm", AESGCM),
    "chacha20poly1305": _Aead("chacha20poly1305", ChaCha20Poly1305),
}
DEFAULT = "aes256gcm"


def current():
    alg = os.environ.get("CRYPTO_ALG", DEFAULT)
    if alg not in ALGORITHMS:
        raise RuntimeError(f"CRYPTO_ALG={alg!r}: choose one of {', '.join(ALGORITHMS)}")
    return alg


def _legacy_fernet():
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_master_key())
    return _fernet


def algorithm_of(value):
    """The algorithm a stored value was sealed with, or None if it is plain."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return None
    alg, sep, _ = value[len(PREFIX):].partition(":")
    return alg if sep and alg in ALGORITHMS else "fernet"


def encrypt(value):
    if not value or algorithm_of(value):
        return value
    alg = current()
    blob = ALGORITHMS[alg].seal(str(value).encode())
    return f"{PREFIX}{alg}:{base64.urlsafe_b64encode(blob).decode()}"


def decrypt(value):
    alg = algorithm_of(value)
    if alg is None:
        return value
    try:
        if alg == "fernet":
            return _legacy_fernet().decrypt(value[len(PREFIX):].encode()).decode()
        blob = base64.urlsafe_b64decode(value.split(":", 2)[2])
        return ALGORITHMS[alg].open(blob).decode()
    except (InvalidToken, InvalidTag, ValueError):
        return ""


def needs_reseal(value):
    alg = algorithm_of(value)
    return alg is not None and alg != current()


def encrypt_fields(d, secret_fields):
    return {k: (encrypt(v) if k in secret_fields else v) for k, v in d.items()}


def decrypt_fields(d):
    return {k: decrypt(v) for k, v in d.items()}
