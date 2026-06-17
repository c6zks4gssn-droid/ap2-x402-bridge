"""
AP2 (Google Agent Payment Protocol) data structures.

AP2 uses signed "mandate" objects: a payer agent signs a structured intent
to pay, which is then presented to the payee's endpoint for verification and
fulfillment. The payee verifies the signature and processes the payment.

Spec reference: https://developers.google.com/agent-payments (draft, 2026)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional


class AP2Error(Exception):
    """Raised when an AP2 operation fails."""
    def __init__(self, code: str, message: str, detail: str = ""):
        self.code = code
        self.message = message
        self.detail = detail
        super().__init__(f"AP2Error({code}): {message}")


# ---------------------------------------------------------------------------
# Core AP2 structures
# ---------------------------------------------------------------------------

@dataclass
class AP2Mandate:
    """
    A signed payment mandate from an AP2 payer agent.

    The mandate encodes:
    - WHO is paying (agent_id)
    - TO WHOM (payee_url)
    - HOW MUCH (max_amount_usd in currency)
    - WHEN it expires (expiry unix timestamp)
    - PROOF OF AUTHORITY (signature over canonical JSON)

    The signature is HMAC-SHA256 of the canonical payload using the
    agent's signing key. In production, this would be an asymmetric
    signature (Ed25519 or ECDSA) verified against the agent's public key
    registered in the AP2 directory service.
    """
    agent_id: str
    payee_url: str
    max_amount_usd: float
    currency: str = "USD"
    expiry: float = field(default_factory=lambda: time.time() + 300)
    nonce: str = field(default_factory=lambda: str(uuid.uuid4()))
    signature: str = ""
    chain: str = "base"
    purpose: str = ""
    metadata: dict = field(default_factory=dict)

    # ── signing ──────────────────────────────────────────────────────────

    def canonical_payload(self) -> str:
        """Returns the deterministic JSON payload that is signed/verified."""
        payload = {
            "agent_id": self.agent_id,
            "payee_url": self.payee_url,
            "max_amount_usd": self.max_amount_usd,
            "currency": self.currency,
            "expiry": self.expiry,
            "nonce": self.nonce,
            "chain": self.chain,
            "purpose": self.purpose,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))

    def sign(self, signing_key: str) -> "AP2Mandate":
        """Signs the mandate with the given key. Returns self (mutates in place)."""
        raw = self.canonical_payload().encode()
        key = signing_key.encode()
        self.signature = hmac.new(key, raw, hashlib.sha256).hexdigest()
        return self

    def verify(self, signing_key: str) -> bool:
        """Verifies the mandate signature. Returns True if valid."""
        if not self.signature:
            return False
        raw = self.canonical_payload().encode()
        key = signing_key.encode()
        expected = hmac.new(key, raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(self.signature, expected)

    def is_expired(self) -> bool:
        return time.time() > self.expiry

    def validate(self, signing_key: Optional[str] = None) -> None:
        """Raises AP2Error if the mandate is invalid."""
        if self.is_expired():
            raise AP2Error("MANDATE_EXPIRED", "Mandate has expired", f"expiry={self.expiry}")
        if self.max_amount_usd <= 0:
            raise AP2Error("INVALID_AMOUNT", "max_amount_usd must be positive")
        if not self.payee_url.startswith(("http://", "https://")):
            raise AP2Error("INVALID_PAYEE_URL", f"payee_url must be http/https: {self.payee_url}")
        if signing_key and not self.verify(signing_key):
            raise AP2Error("INVALID_SIGNATURE", "Mandate signature verification failed")

    # ── serialization ─────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AP2Mandate":
        return cls(
            agent_id=d["agent_id"],
            payee_url=d["payee_url"],
            max_amount_usd=float(d["max_amount_usd"]),
            currency=d.get("currency", "USD"),
            expiry=float(d.get("expiry", time.time() + 300)),
            nonce=d.get("nonce", str(uuid.uuid4())),
            signature=d.get("signature", ""),
            chain=d.get("chain", "base"),
            purpose=d.get("purpose", ""),
            metadata=d.get("metadata", {}),
        )

    # ── factory ───────────────────────────────────────────────────────────

    @classmethod
    def create(
        cls,
        agent_id: str,
        payee_url: str,
        max_amount_usd: float,
        signing_key: str,
        currency: str = "USD",
        chain: str = "base",
        ttl_seconds: int = 300,
        purpose: str = "",
        metadata: Optional[dict] = None,
    ) -> "AP2Mandate":
        """Create and sign a new mandate in one call."""
        mandate = cls(
            agent_id=agent_id,
            payee_url=payee_url,
            max_amount_usd=max_amount_usd,
            currency=currency,
            expiry=time.time() + ttl_seconds,
            chain=chain,
            purpose=purpose,
            metadata=metadata or {},
        )
        mandate.sign(signing_key)
        return mandate


@dataclass
class AP2PaymentResult:
    """Result returned by an AP2 payee endpoint after processing a mandate."""
    mandate_id: str          # nonce of the original mandate
    status: str              # "success" | "failed" | "pending"
    amount_charged_usd: float
    transaction_id: str = ""
    timestamp: float = field(default_factory=time.time)
    message: str = ""
    receipt_url: str = ""

    @property
    def success(self) -> bool:
        return self.status == "success"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AP2PaymentResult":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
