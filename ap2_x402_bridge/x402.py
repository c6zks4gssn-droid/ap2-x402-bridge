"""
x402 (HTTP 402 Payment Required) data structures.

x402 is the Linux Foundation / Coinbase open payment standard.
A server returns HTTP 402 with a payment challenge; the client
pays on-chain and retries with the receipt in the X-Payment header.

Spec: https://x402.org/spec
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional, List


class X402Error(Exception):
    """Raised when an x402 operation fails."""
    def __init__(self, code: str, message: str, detail: str = ""):
        self.code = code
        self.message = message
        self.detail = detail
        super().__init__(f"X402Error({code}): {message}")


# ---------------------------------------------------------------------------
# Core x402 structures
# ---------------------------------------------------------------------------

@dataclass
class X402PaymentDetails:
    """
    Details of a single payment option in a 402 challenge.
    Multiple options can be offered (e.g. different chains or tokens).
    """
    scheme: str              # "exact" | "upto"
    network: str             # "base" | "ethereum" | "solana" | etc.
    max_amount_required: str # Amount in smallest unit (wei, lamports, etc.)
    resource: str            # URL being paid for
    description: str = ""
    mime_type: str = "application/json"
    output_schema: Optional[dict] = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        if d.get("output_schema") is None:
            d.pop("output_schema", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "X402PaymentDetails":
        return cls(
            scheme=d.get("scheme", "exact"),
            network=d.get("network", "base"),
            max_amount_required=str(d.get("maxAmountRequired", d.get("max_amount_required", "0"))),
            resource=d.get("resource", ""),
            description=d.get("description", ""),
            mime_type=d.get("mimeType", d.get("mime_type", "application/json")),
            output_schema=d.get("outputSchema", d.get("output_schema")),
            extra={k: v for k, v in d.items() if k not in {
                "scheme", "network", "maxAmountRequired", "max_amount_required",
                "resource", "description", "mimeType", "mime_type",
                "outputSchema", "output_schema",
            }},
        )


@dataclass
class X402Challenge:
    """
    The payment challenge returned in HTTP 402 responses.

    Wire format (HTTP 402 body):
    {
      "x402Version": 1,
      "error": "Payment required",
      "accepts": [
        {
          "scheme": "exact",
          "network": "base",
          "maxAmountRequired": "1000000",  // in USDC smallest unit (6 decimals)
          "resource": "https://api.example.com/data",
          "description": "One API call"
        }
      ],
      "payer": ""
    }
    """
    accepts: List[X402PaymentDetails]
    error: str = "Payment required"
    x402_version: int = 1
    payer: str = ""

    @property
    def preferred(self) -> Optional[X402PaymentDetails]:
        """Returns the first (preferred) payment option."""
        return self.accepts[0] if self.accepts else None

    def preferred_for_network(self, network: str) -> Optional[X402PaymentDetails]:
        """Returns the first option matching the given network, falling back to preferred."""
        for opt in self.accepts:
            if opt.network == network:
                return opt
        return self.preferred  # fallback: return first option rather than None

    def amount_usd(self, network: str = "base") -> float:
        """
        Converts the on-chain amount to USD.
        Assumes USDC (6 decimals) on EVM chains, SOL on Solana.
        """
        opt = self.preferred_for_network(network) or self.preferred
        if not opt:
            return 0.0
        try:
            raw = int(opt.max_amount_required)
        except (ValueError, TypeError):
            return 0.0
        if opt.network in ("base", "ethereum", "polygon", "arbitrum", "optimism"):
            return raw / 1_000_000  # USDC 6 decimals
        if opt.network == "solana":
            return raw / 1_000_000_000  # SOL lamports → SOL (approximate)
        return raw / 1_000_000  # default: USDC-like

    def to_dict(self) -> dict:
        return {
            "x402Version": self.x402_version,
            "error": self.error,
            "accepts": [a.to_dict() for a in self.accepts],
            "payer": self.payer,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "X402Challenge":
        accepts_raw = d.get("accepts", [])
        return cls(
            accepts=[X402PaymentDetails.from_dict(a) for a in accepts_raw],
            error=d.get("error", "Payment required"),
            x402_version=int(d.get("x402Version", d.get("x402_version", 1))),
            payer=d.get("payer", ""),
        )

    @classmethod
    def from_json(cls, raw: str) -> "X402Challenge":
        return cls.from_dict(json.loads(raw))

    @classmethod
    def simple(
        cls,
        resource: str,
        amount_usd: float,
        network: str = "base",
        description: str = "",
    ) -> "X402Challenge":
        """Convenience constructor for the common case."""
        amount_raw = str(int(amount_usd * 1_000_000))  # USDC 6 decimals
        return cls(
            accepts=[
                X402PaymentDetails(
                    scheme="exact",
                    network=network,
                    max_amount_required=amount_raw,
                    resource=resource,
                    description=description or f"Access to {resource}",
                )
            ]
        )


@dataclass
class X402PaymentPayload:
    """
    The signed payment payload sent in the X-Payment header on retry.

    Wire format (base64url-encoded JSON in X-Payment header):
    {
      "x402Version": 1,
      "scheme": "exact",
      "network": "base",
      "payload": {
        "signature": "0x...",
        "authorization": { ... }
      }
    }
    """
    scheme: str
    network: str
    payload: dict
    x402_version: int = 1

    def to_dict(self) -> dict:
        return {
            "x402Version": self.x402_version,
            "scheme": self.scheme,
            "network": self.network,
            "payload": self.payload,
        }

    def to_header(self) -> str:
        """Encode as base64url for the X-Payment header."""
        raw = json.dumps(self.to_dict(), separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def from_header(cls, header: str) -> "X402PaymentPayload":
        """Decode from the X-Payment header value."""
        padded = header + "=" * (4 - len(header) % 4)
        raw = base64.urlsafe_b64decode(padded)
        d = json.loads(raw)
        return cls(
            scheme=d["scheme"],
            network=d["network"],
            payload=d["payload"],
            x402_version=int(d.get("x402Version", 1)),
        )


@dataclass
class X402PaymentResult:
    """Result after submitting an x402 payment."""
    success: bool
    transaction_id: str = ""
    network: str = ""
    amount_usd: float = 0.0
    resource: str = ""
    timestamp: float = field(default_factory=time.time)
    message: str = ""
    error: str = ""
    raw_response: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "X402PaymentResult":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
