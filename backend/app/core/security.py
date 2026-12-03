"""
SynthEthic Security and Privacy-by-Design Module
Handles PII tokenization, salt-hashing, password hashing, and HS256 JWT authentication.
"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

# Common PII Regex Patterns
PII_PATTERNS = {
    "email": re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"),
    "ssn": re.compile(r"^\d{3}-?\d{2}-?\d{4}$"),
    "phone": re.compile(r"^(\+\d{1,3}[- ]?)?\(?\d{3}\)?[- ]?\d{3}[- ]?\d{4}$"),
    "credit_card": re.compile(r"^\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}$"),
    "uuid": re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
}

PBKDF2_ITERATIONS = 100_000
bearer_scheme = HTTPBearer(auto_error=False)


class NoiseEncoder:
    """
    Sanitizes raw ingest data by detecting and masking direct identifiers (PII)
    using cryptographic keyed salted hashes and pseudonym tokens.
    Guarantees no raw identity leaks into the generative neural network.
    """

    def __init__(self, salt: Optional[str] = None):
        self.salt = salt if salt is not None else settings.ENTROPY_SALT

    def identify_pii_columns(self, df_columns: List[str], sample_values: Dict[str, List[Any]]) -> List[str]:
        pii_columns = []
        name_indicators = [
            "name",
            "email",
            "phone",
            "ssn",
            "mrn",
            "patient_id",
            "user_id",
            "customer_id",
            "account_number",
            "address",
            "zipcode",
            "ip_address",
        ]

        for col in df_columns:
            col_lower = col.lower()
            if any(ind in col_lower for ind in name_indicators):
                pii_columns.append(col)
                continue

            # Check sample value pattern matching
            samples = sample_values.get(col, [])
            matched = False
            for val in samples:
                val_str = str(val).strip()
                for _, pattern in PII_PATTERNS.items():
                    if pattern.match(val_str):
                        pii_columns.append(col)
                        matched = True
                        break
                if matched:
                    break
        return pii_columns

    def salt_hash_token(self, value: Any, prefix: str = "SYNTH_ANON_") -> str:
        """Irreversible SHA-256 salted pseudonym for direct identifiers."""
        raw_str = f"{value}_{self.salt}".encode("utf-8")
        h = hashlib.sha256(raw_str).hexdigest()[:10].upper()
        return f"{prefix}{h}"

    def encode_pii_series(self, values: List[Any], col_name: str) -> List[str]:
        prefix = f"{col_name[:4].upper()}_"
        return [self.salt_hash_token(v, prefix) for v in values]


def hash_password(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iter_str, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected_dk = base64.b64decode(dk_b64.encode("ascii"))
        actual_dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual_dk, expected_dk)
    except Exception:
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def create_access_token(
    subject: str,
    email: str,
    extra_claims: Optional[Dict[str, Any]] = None,
    expires_minutes: Optional[int] = None,
) -> str:
    """Issue a signed HS256 JWT token using Python stdlib HMAC-SHA256."""
    now = int(time.time())
    exp_mins = expires_minutes if expires_minutes is not None else settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
    header = {"alg": "HS256", "typ": "JWT"}
    payload: Dict[str, Any] = {
        "sub": subject,
        "email": email,
        "iat": now,
        "exp": now + exp_mins * 60,
    }
    if extra_claims:
        payload.update(extra_claims)

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(settings.JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> Dict[str, Any]:
    """Verify HS256 signature and expiration of a JWT token."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Invalid token structure")
        header_b64, payload_b64, sig_b64 = parts
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        if header.get("alg") != "HS256" or header.get("typ") != "JWT":
            raise ValueError("Unsupported JWT header")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(settings.JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(actual_sig, expected_sig):
            raise ValueError("Signature verification failed")
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        exp = payload.get("exp")
        if exp is None or int(time.time()) >= int(exp):
            raise ValueError("Token expired")
        return payload
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Dict[str, Any]:
    """Resolve and validate the authenticated user from a Bearer JWT."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
            headers={"WWW-Authenticate": "Bearer"},
        )
    from app.storage.store import store

    user = store.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Optional[Dict[str, Any]]:
    """Return current user if a valid Bearer token is provided, or None if anonymous."""
    if credentials is None or not credentials.credentials:
        return None
    return get_current_user(credentials)
