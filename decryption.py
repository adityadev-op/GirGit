import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from Encryption import (
    GCM_TAG_LEN,
    LEN_PREFIX_SIZE,
    LEN_PREFIX_FMT,
    MAGIC_HEADER,
    MAX_MESSAGE_BYTES,
    NONCE_LEN,
    SALT_LEN,
    _derive_aes_key,
)


def decrypt_message(cipher_blob: bytes, pin: str) -> str:
    """Decrypt a framed AES-256-GCM payload and return its UTF-8 message."""
    if not isinstance(cipher_blob, bytes):
        raise ValueError("Encrypted payload must be provided as bytes.")

    header_size = len(MAGIC_HEADER) + LEN_PREFIX_SIZE
    min_body_size = SALT_LEN + NONCE_LEN + GCM_TAG_LEN
    if len(cipher_blob) < header_size + min_body_size:
        raise ValueError("Encrypted payload is incomplete.")
    if cipher_blob[:len(MAGIC_HEADER)] != MAGIC_HEADER:
        raise ValueError("Encrypted payload has an invalid header.")

    body_length = struct.unpack(
        LEN_PREFIX_FMT,
        cipher_blob[len(MAGIC_HEADER):header_size],
    )[0]
    body = cipher_blob[header_size:]
    if body_length != len(body):
        raise ValueError("Encrypted payload length does not match its header.")
    if len(body) > SALT_LEN + NONCE_LEN + MAX_MESSAGE_BYTES + GCM_TAG_LEN:
        raise ValueError("Encrypted payload exceeds the supported message size.")

    salt = body[:SALT_LEN]
    nonce_start = SALT_LEN
    nonce_end = nonce_start + NONCE_LEN
    nonce = body[nonce_start:nonce_end]
    ciphertext = body[nonce_end:]
    key = _derive_aes_key(pin, salt)

    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, MAGIC_HEADER)
    except InvalidTag as error:
        raise ValueError("Decryption failed: incorrect password or corrupted data.") from error

    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Decrypted data is not valid UTF-8 text.") from error
