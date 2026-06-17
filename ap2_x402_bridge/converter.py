"""
Protocol converters: AP2 ↔ x402.

Two converters:
  AP2ToX402Converter  — takes an AP2 mandate, produces an x402 payment payload
  X402ToAP2Converter  — takes an x402 challenge, produces an AP2 mandate

These are stateless helpers used by the BridgeServer.
"""
from __future__ import annotations

import time
import uuid
from urllib.parse import urlparse
from typing import Optional

from .ap2 import AP2Mandate, AP2PaymentResult, AP2Error
from .x402 import X402Challenge, X402PaymentPayload, X402PaymentResult, X402Error


# Network name normalisation: AP2 → x402 names
_AP2_TO_X402_NETWORK: dict[str, str] = {
    "base": "base",
    "ethereum": "ethereum",
    "eth": "ethereum",
    "polygon": "polygon",
    "matic": "polygon",
    "arbitrum": "arbitrum",
    "arb": "arbitrum",
    "optimism": "optimism",
    "op": "optimism",
    "solana": "solana",
    "sol": "solana",
}

_X402_TO_AP2_NETWORK: dict[str, str] = {
    "base": "base",
    "ethereum": "ethereum",
    "polygon": "polygon",
    "arbitrum": "arbitrum",
    "optimism": "optimism",
    "solana": "solana",
}


def _normalise_network_ap2_to_x402(network: str) -> str:
    return _AP2_TO_X402_NETWORK.get(network.lower(), network.lower())


def _normalise_network_x402_to_ap2(network: str) -> str:
    return _X402_TO_AP2_NETWORK.get(network.lower(), network.lower())


def _usd_to_usdc_raw(usd: float) -> str:
    """Convert USD float to USDC raw amount (6 decimals)."""
    return str(int(round(usd * 1_000_000)))


def _usdc_raw_to_usd(raw: str) -> float:
    """Convert USDC raw amount to USD float."""
    try:
        return int(raw) / 1_000_000
    except (ValueError, TypeError):
        return 0.0


# ---------------------------------------------------------------------------
# AP2 mandate → x402 payment payload
# ---------------------------------------------------------------------------

class AP2ToX402Converter:
    """
    Converts an AP2 mandate into the artifacts needed to complete an x402 payment.

    In the x402 flow:
      1. Client GETs a resource → server returns 402 + X402Challenge
      2. Client pays on-chain → client retries with X-Payment header
      3. Server verifies payment → returns 200 + resource

    The mandate tells us WHO is paying and HOW MUCH. We use it to:
      a. Validate that the mandate covers the challenge amount
      b. Construct a synthetic x402 payment payload (signed by the bridge)
      c. Return the X-Payment header value for the retry
    """

    def __init__(self, bridge_signing_key: str = "bridge-dev-key"):
        self.bridge_signing_key = bridge_signing_key

    def validate_mandate_covers_challenge(
        self, mandate: AP2Mandate, challenge: X402Challenge
    ) -> None:
        """Raises X402Error if mandate doesn't cover the challenge amount."""
        challenge_usd = challenge.amount_usd(mandate.chain)
        if mandate.max_amount_usd < challenge_usd:
            raise X402Error(
                "MANDATE_INSUFFICIENT",
                f"Mandate covers ${mandate.max_amount_usd:.4f} but challenge requires ${challenge_usd:.4f}",
            )
        if mandate.is_expired():
            raise X402Error("MANDATE_EXPIRED", "AP2 mandate has expired")

    def mandate_to_x402_payload(
        self,
        mandate: AP2Mandate,
        challenge: X402Challenge,
    ) -> X402PaymentPayload:
        """
        Converts an AP2 mandate + x402 challenge into an X402PaymentPayload.

        The bridge acts as the payment executor: it verifies the mandate,
        constructs the on-chain payment intent, and wraps it in the x402
        payload format. In a production system, the actual on-chain transaction
        would happen here; this implementation produces a verifiable bridge receipt.
        """
        self.validate_mandate_covers_challenge(mandate, challenge)

        preferred = challenge.preferred_for_network(
            _normalise_network_ap2_to_x402(mandate.chain)
        ) or challenge.preferred

        if preferred is None:
            raise X402Error("NO_ACCEPTED_NETWORK", "Challenge has no accepted payment options")

        x402_network = preferred.network

        # In production: submit on-chain transaction here.
        # We produce a bridge-signed payment receipt that the payee can verify
        # by calling back to the bridge server.
        bridge_receipt = {
            "bridge": "ap2-x402-bridge",
            "version": "0.1.0",
            "mandate_nonce": mandate.nonce,
            "agent_id": mandate.agent_id,
            "amount_raw": preferred.max_amount_required,
            "network": x402_network,
            "resource": preferred.resource,
            "bridge_nonce": str(uuid.uuid4()),
            "timestamp": time.time(),
        }

        return X402PaymentPayload(
            scheme=preferred.scheme,
            network=x402_network,
            payload={
                "signature": self._sign_bridge_receipt(bridge_receipt),
                "authorization": bridge_receipt,
            },
        )

    def _sign_bridge_receipt(self, receipt: dict) -> str:
        """Sign a bridge receipt with HMAC-SHA256."""
        import hashlib
        import hmac
        import json
        raw = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        key = self.bridge_signing_key.encode()
        return hmac.new(key, raw, hashlib.sha256).hexdigest()

    def convert(
        self,
        mandate: AP2Mandate,
        challenge: X402Challenge,
    ) -> X402PaymentPayload:
        """Main entry point: AP2Mandate + X402Challenge → X402PaymentPayload."""
        return self.mandate_to_x402_payload(mandate, challenge)


# ---------------------------------------------------------------------------
# x402 challenge → AP2 mandate
# ---------------------------------------------------------------------------

class X402ToAP2Converter:
    """
    Converts an x402 challenge into an AP2 mandate request.

    Used when an x402-only endpoint is called by an AP2 agent:
    the bridge reads the 402 challenge and produces a mandate the AP2
    agent can sign and send back.
    """

    def challenge_to_mandate_request(
        self,
        challenge: X402Challenge,
        agent_id: str,
        preferred_network: str = "base",
        purpose: str = "",
        ttl_seconds: int = 300,
    ) -> dict:
        """
        Converts an x402 challenge into the parameters for an AP2 mandate.
        The AP2 agent signs this mandate with its key.

        Returns a dict with all fields needed to construct an AP2Mandate.
        """
        preferred = challenge.preferred_for_network(preferred_network) or challenge.preferred
        if preferred is None:
            raise AP2Error("NO_PAYMENT_OPTIONS", "x402 challenge has no payment options")

        amount_usd = _usdc_raw_to_usd(preferred.max_amount_required)
        ap2_network = _normalise_network_x402_to_ap2(preferred.network)

        return {
            "agent_id": agent_id,
            "payee_url": preferred.resource,
            "max_amount_usd": amount_usd,
            "currency": "USD",
            "chain": ap2_network,
            "purpose": purpose or preferred.description or f"Payment for {preferred.resource}",
            "ttl_seconds": ttl_seconds,
        }

    def create_unsigned_mandate(
        self,
        challenge: X402Challenge,
        agent_id: str,
        preferred_network: str = "base",
        purpose: str = "",
        ttl_seconds: int = 300,
    ) -> AP2Mandate:
        """
        Creates an unsigned AP2 mandate from an x402 challenge.
        The caller must sign it with their key before submitting.
        """
        params = self.challenge_to_mandate_request(
            challenge, agent_id, preferred_network, purpose, ttl_seconds
        )
        return AP2Mandate(
            agent_id=params["agent_id"],
            payee_url=params["payee_url"],
            max_amount_usd=params["max_amount_usd"],
            currency=params["currency"],
            chain=params["chain"],
            expiry=time.time() + params["ttl_seconds"],
            purpose=params["purpose"],
        )

    def convert(
        self,
        challenge: X402Challenge,
        agent_id: str,
        signing_key: str,
        preferred_network: str = "base",
    ) -> AP2Mandate:
        """
        Main entry point: X402Challenge → signed AP2Mandate.
        Produces a signed mandate that can be submitted to the AP2 endpoint.
        """
        mandate = self.create_unsigned_mandate(challenge, agent_id, preferred_network)
        mandate.sign(signing_key)
        return mandate
