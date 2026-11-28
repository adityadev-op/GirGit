import os
import struct
from getpass import getpass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from dotenv import load_dotenv

load_dotenv()

MAGIC_HEADER = b"VL02"
SALT_LEN = 16
NONCE_LEN = 12
GCM_TAG_LEN = 16
LEN_PREFIX_FMT = ">I"
LEN_PREFIX_SIZE = struct.calcsize(LEN_PREFIX_FMT)
MAX_MESSAGE_BYTES = 65_536
ENV_PASSWORD_NAME = "GIRGIT_ENCRYPTION_PASSWORD"


def get_encryption_password() -> str:
    """Return the configured GirGit gate password."""
    password = os.getenv(ENV_PASSWORD_NAME)
    if not password or not password.strip():
        raise RuntimeError(
            f"{ENV_PASSWORD_NAME} is not configured. Copy .env.example to .env "
            "and set GIRGIT_ENCRYPTION_PASSWORD."
        )
    if any(ord(ch) < 32 for ch in password):
        raise ValueError(f"{ENV_PASSWORD_NAME} must not contain control characters.")
    return password

# Scrypt parameters: N=2**14 (16384), r=8, p=1 balances strong memory cost with fast demo speed.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


def _derive_aes_key(pin: str, salt: bytes) -> bytes:
    if not isinstance(pin, str) or not pin.strip():
        raise ValueError("PIN or passphrase must be a non-empty, non-whitespace string.")
    if any(ord(ch) < 32 for ch in pin):
        raise ValueError("PIN or passphrase must not contain control characters.")

    kdf = Scrypt(
        salt=salt,
        length=32,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
    )
    return kdf.derive(pin.encode("utf-8"))


def encrypt_message(message: str, pin: str | None = None) -> bytes:
    """Encrypt a text message with AES-256-GCM and return the framed binary payload."""
    if not isinstance(message, str) or len(message) == 0:
        raise ValueError("Message must be a non-empty string.")
    if pin is None:
        pin = get_encryption_password()

    plaintext = message.encode("utf-8")
    if len(plaintext) > MAX_MESSAGE_BYTES:
        raise ValueError(
            f"Message size ({len(plaintext)} bytes) exceeds limit of {MAX_MESSAGE_BYTES} bytes."
        )

    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_aes_key(pin, salt)

    # Bind MAGIC_HEADER as AAD so header modification invalidates the GCM tag.
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, MAGIC_HEADER)
    body = salt + nonce + ciphertext
    header = MAGIC_HEADER + struct.pack(LEN_PREFIX_FMT, len(body))
    return header + body


def main() -> None:
    message = input("Enter the message to encrypt: ")
    password = getpass("Enter password: ")

    try:
        if password != get_encryption_password():
            print("Not allowed to encrypt.")
            return
        cipher_blob = encrypt_message(message, password)
    except (RuntimeError, ValueError) as error:
        print(f"Unable to encrypt message: {error}")
        return

    print("Encrypted text (hex):", cipher_blob.hex())


if __name__ == "__main__":
    main()