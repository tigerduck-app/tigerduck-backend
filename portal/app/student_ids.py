"""The student IDs an operator types."""

import hashlib
import hmac


def student_id_key(typed: str) -> str:
    """`typed` as the backend keys an account by it: trimmed and upper-cased,
    as `POST /v3/auth/login` stores it."""
    return typed.strip().upper()


def deregister_reference(key: str, typed: str) -> str:
    """What a deregister's audit row keeps in place of the student id: an
    HMAC-SHA256 of it under the portal's key, so the id a student gives finds
    their receipt, while the short space of student ids cannot be searched
    without the key."""
    return hmac.new(key.encode(), student_id_key(typed).encode(), hashlib.sha256).hexdigest()
