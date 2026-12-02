"""Signing and verification for outgoing webhooks.

The layout follows the Standard Webhooks convention:

    webhook-id:         unique message ID, also the receiver's deduplication key
    webhook-timestamp:  Unix seconds when the delivery attempt was signed
    webhook-signature:  "v1,<base64 HMAC-SHA256>" over "{id}.{timestamp}.{raw body}"

Signing the ID and timestamp along with the body means a captured request cannot
be replayed under a new ID or outside the tolerance window. This module has no
dependencies on the rest of the API so a receiver can copy it as a reference.
"""

import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import datetime

SIGNATURE_VERSION = "v1"
DEFAULT_TOLERANCE_SECONDS = 300


class WebhookVerificationError(Exception):
    pass


def sign(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    signed_content = f"{message_id}.{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), signed_content, hashlib.sha256).digest()
    return f"{SIGNATURE_VERSION},{base64.b64encode(digest).decode()}"


def verify(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    now: datetime,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> None:
    """Raise WebhookVerificationError unless the request is authentic and recent.

    `body` must be the raw bytes received, not a re-serialised copy.
    """
    message_id = headers.get("webhook-id")
    timestamp_header = headers.get("webhook-timestamp")
    signature_header = headers.get("webhook-signature")
    if not message_id or not timestamp_header or not signature_header:
        raise WebhookVerificationError("missing webhook-id, webhook-timestamp or webhook-signature")

    try:
        timestamp = int(timestamp_header)
    except ValueError as error:
        raise WebhookVerificationError("webhook-timestamp is not an integer") from error

    if abs(now.timestamp() - timestamp) > tolerance_seconds:
        raise WebhookVerificationError("webhook-timestamp is outside the tolerance window")

    expected = sign(secret, message_id, timestamp, body)
    # The header may carry several space-separated signatures during secret rotation.
    candidates = signature_header.split()
    if not any(hmac.compare_digest(expected, candidate) for candidate in candidates):
        raise WebhookVerificationError("signature does not match")
