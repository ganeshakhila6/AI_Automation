from cryptography.fernet import Fernet, InvalidToken

from backend.config import settings


def _fernet() -> Fernet:
    if not settings.credentials_encryption_key:
        raise RuntimeError("CREDENTIALS_ENCRYPTION_KEY is required")
    return Fernet(settings.credentials_encryption_key.encode("utf-8"))


def encrypt_password(password: str) -> str:
    return _fernet().encrypt(password.encode("utf-8")).decode("ascii")

def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")

def decrypt_secret(encrypted_secret: str) -> str:
    try:
        return _fernet().decrypt(encrypted_secret.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("Stored secret could not be decrypted") from error

def decrypt_password(encrypted_password: str) -> str:
    try:
        return _fernet().decrypt(encrypted_password.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("Stored portal credential could not be decrypted") from error


def default_password(first_name: str) -> str:
    name = (first_name or "Candidate").strip()
    name = "".join(character for character in name if character.isalnum()) or "Candidate"
    return f"{name}@2026Secure"
