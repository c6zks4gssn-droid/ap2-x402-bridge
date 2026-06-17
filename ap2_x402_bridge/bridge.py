"""
BridgeServer: the main entry point for AP2 ↔ x402 conversion.

The bridge can operate in two modes:

1. AP2 agent → x402 endpoint
   Agent has an AP2 mandate. Target endpoint speaks x402 (HTTP 402).
   Bridge: mandate + 402 challenge → X-Payment header → forward request.

2. x402 agent → AP2 endpoint
   Agent has x402 payment capability. Target endpoint expects AP2 mandates.
   Bridge: 402 challenge → create + sign mandate → send to AP2 endpoint.

In both cases, the bridge is the trust anchor: it verifies mandates,
executes (or simulates) on-chain payments, and forwards authenticated requests.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, Callable, Any
from urllib.parse import urlparse
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError

from .ap2 import AP2Mandate, AP2PaymentResult, AP2Error
from .x402 import X402Challenge, X402PaymentPayload, X402PaymentResult, X402Error
from .converter import AP2ToX402Converter, X402ToAP2Converter


class ConversionError(Exception):
    """Raised when a protocol conversion fails."""
    def __init__(self, message: str, source_protocol: str = "", target_protocol: str = ""):
        self.source_protocol = source_protocol
        self.target_protocol = target_protocol
        super().__init__(message)


@dataclass
class BridgeResult:
    """Result of a bridge operation."""
    success: bool
    source_protocol: str      # "ap2" or "x402"
    target_protocol: str      # "ap2" or "x402"
    amount_usd: float = 0.0
    transaction_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: float = field(default_factory=time.time)
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    response_body: Any = None
    response_status: int = 0
    payment_header: str = ""  # X-Payment header value used (for x402 target)
    mandate: Optional[dict] = None  # serialized mandate (for AP2 target)
    error: str = ""
    metadata: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.success


class BridgeServer:
    """
    Protocol bridge between AP2 and x402.

    Usage — AP2 agent calling an x402 endpoint:

        bridge = BridgeServer(signing_key="agent-signing-key")
        result = await bridge.ap2_to_x402(
            mandate=my_mandate,
            x402_url="https://data.example.com/report",
        )

    Usage — x402 agent calling an AP2 endpoint:

        bridge = BridgeServer(signing_key="agent-signing-key")
        result = await bridge.x402_to_ap2(
            challenge=challenge_from_402,
            ap2_endpoint="https://ap2.example.com/pay",
            agent_id="my-agent",
        )

    Usage — auto-detect (bridge figures out which direction):

        result = await bridge.pay(
            url="https://example.com/api",
            mandate=my_mandate,
        )
    """

    def __init__(
        self,
        signing_key: str = "bridge-dev-key",
        ap2_signing_key: Optional[str] = None,
        timeout_seconds: float = 30.0,
        simulate_payments: bool = False,
        on_payment: Optional[Callable[[BridgeResult], None]] = None,
    ):
        """
        Args:
            signing_key: Key used for both bridge signing and AP2 mandate signing
                         (if ap2_signing_key is not separately provided).
            ap2_signing_key: Separate key for AP2 mandate signing (optional).
            timeout_seconds: HTTP request timeout.
            simulate_payments: If True, skip actual HTTP calls (useful for testing).
            on_payment: Optional callback invoked after every payment.
        """
        self.signing_key = signing_key
        self.ap2_signing_key = ap2_signing_key or signing_key
        self.timeout_seconds = timeout_seconds
        self.simulate_payments = simulate_payments
        self.on_payment = on_payment

        self._ap2_to_x402 = AP2ToX402Converter(bridge_signing_key=signing_key)
        self._x402_to_ap2 = X402ToAP2Converter()

    # ── AP2 → x402 ────────────────────────────────────────────────────────

    def ap2_to_x402(
        self,
        mandate: AP2Mandate,
        x402_url: str,
        method: str = "GET",
        headers: Optional[dict] = None,
        body: Optional[bytes] = None,
        verify_mandate: bool = True,
    ) -> BridgeResult:
        """
        Execute a request to an x402 endpoint using an AP2 mandate.

        Flow:
          1. Probe the URL (GET/HEAD) to get the 402 challenge
          2. Convert mandate → x402 payment payload
          3. Retry request with X-Payment header
          4. Return BridgeResult with the response
        """
        if verify_mandate:
            try:
                mandate.validate()  # basic validation without signature check
            except AP2Error as e:
                return BridgeResult(
                    success=False,
                    source_protocol="ap2",
                    target_protocol="x402",
                    error=str(e),
                )

        # Step 1: probe for 402 challenge
        try:
            challenge = self._get_x402_challenge(x402_url, headers)
        except X402Error as e:
            return BridgeResult(
                success=False,
                source_protocol="ap2",
                target_protocol="x402",
                error=str(e),
            )

        if challenge is None:
            # No 402 — resource is free or already accessible
            return BridgeResult(
                success=True,
                source_protocol="ap2",
                target_protocol="x402",
                amount_usd=0.0,
                response_status=200,
            )

        # Step 2: convert mandate → x402 payment payload
        try:
            payment_payload = self._ap2_to_x402.convert(mandate, challenge)
        except (AP2Error, X402Error) as e:
            return BridgeResult(
                success=False,
                source_protocol="ap2",
                target_protocol="x402",
                error=str(e),
            )

        payment_header = payment_payload.to_header()
        amount_usd = challenge.amount_usd(mandate.chain)

        # Step 3: retry with payment
        if self.simulate_payments:
            result = BridgeResult(
                success=True,
                source_protocol="ap2",
                target_protocol="x402",
                amount_usd=amount_usd,
                payment_header=payment_header,
                response_status=200,
                response_body={"simulated": True},
                mandate=mandate.to_dict(),
            )
        else:
            result = self._send_x402_request(
                x402_url, method, headers or {}, body,
                payment_header, amount_usd, mandate,
            )

        if self.on_payment and result.success:
            try:
                self.on_payment(result)
            except Exception:
                pass

        return result

    # ── x402 → AP2 ────────────────────────────────────────────────────────

    def x402_to_ap2(
        self,
        challenge: X402Challenge,
        ap2_endpoint: str,
        agent_id: str,
        preferred_network: str = "base",
        headers: Optional[dict] = None,
    ) -> BridgeResult:
        """
        Submit an AP2 mandate to a payee endpoint using an x402 challenge as input.

        Flow:
          1. Convert x402 challenge → AP2 mandate (signed with bridge key)
          2. POST mandate to ap2_endpoint
          3. Return BridgeResult with the AP2 PaymentResult
        """
        try:
            mandate = self._x402_to_ap2.convert(
                challenge, agent_id, self.ap2_signing_key, preferred_network
            )
        except (AP2Error, X402Error) as e:
            return BridgeResult(
                success=False,
                source_protocol="x402",
                target_protocol="ap2",
                error=str(e),
            )

        amount_usd = challenge.amount_usd(preferred_network)

        if self.simulate_payments:
            result = BridgeResult(
                success=True,
                source_protocol="x402",
                target_protocol="ap2",
                amount_usd=amount_usd,
                mandate=mandate.to_dict(),
                response_status=200,
                response_body={"simulated": True},
            )
        else:
            result = self._send_ap2_mandate(
                ap2_endpoint, mandate, headers or {}, amount_usd
            )

        if self.on_payment and result.success:
            try:
                self.on_payment(result)
            except Exception:
                pass

        return result

    # ── auto-detect ────────────────────────────────────────────────────────

    def pay(
        self,
        url: str,
        mandate: Optional[AP2Mandate] = None,
        agent_id: Optional[str] = None,
        preferred_network: str = "base",
    ) -> BridgeResult:
        """
        Auto-detect the payment protocol used by the URL and pay accordingly.

        If a mandate is provided → assume x402 target, use AP2→x402 flow.
        If only agent_id is provided → probe the URL, detect protocol, pay.
        """
        if mandate is not None:
            return self.ap2_to_x402(mandate=mandate, x402_url=url)

        # Probe the URL to detect protocol
        challenge = self._get_x402_challenge(url)
        if challenge is not None:
            if agent_id is None:
                raise ConversionError("agent_id required when no mandate is provided", "x402", "ap2")
            return self.x402_to_ap2(
                challenge=challenge,
                ap2_endpoint=url,
                agent_id=agent_id,
                preferred_network=preferred_network,
            )

        return BridgeResult(
            success=True,
            source_protocol="unknown",
            target_protocol="unknown",
            amount_usd=0.0,
            response_status=200,
        )

    # ── internal helpers ───────────────────────────────────────────────────

    def _get_x402_challenge(
        self, url: str, headers: Optional[dict] = None
    ) -> Optional[X402Challenge]:
        """
        Probe a URL for an x402 challenge.
        Returns X402Challenge if 402 is received, None if 200, raises X402Error on other errors.
        """
        if self.simulate_payments:
            # In simulation mode, synthesize a challenge
            return X402Challenge.simple(url, 2.00, "base", "Simulated payment")

        req = Request(url, headers=headers or {}, method="GET")
        try:
            urlopen(req, timeout=self.timeout_seconds)
            return None  # 200 OK, no payment needed
        except HTTPError as e:
            if e.code == 402:
                try:
                    body = e.read().decode()
                    return X402Challenge.from_json(body)
                except Exception as parse_err:
                    raise X402Error("INVALID_CHALLENGE", f"Could not parse 402 body: {parse_err}")
            raise X402Error("HTTP_ERROR", f"Unexpected HTTP {e.code} from {url}")
        except URLError as e:
            raise X402Error("NETWORK_ERROR", f"Network error reaching {url}: {e}")

    def _send_x402_request(
        self,
        url: str,
        method: str,
        headers: dict,
        body: Optional[bytes],
        payment_header: str,
        amount_usd: float,
        mandate: AP2Mandate,
    ) -> BridgeResult:
        """Send the actual x402-authenticated request."""
        all_headers = {**headers, "X-Payment": payment_header}
        req = Request(url, data=body, headers=all_headers, method=method)
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                status = resp.status
                resp_body = resp.read().decode()
                try:
                    resp_body = json.loads(resp_body)
                except Exception:
                    pass
                return BridgeResult(
                    success=True,
                    source_protocol="ap2",
                    target_protocol="x402",
                    amount_usd=amount_usd,
                    payment_header=payment_header,
                    mandate=mandate.to_dict(),
                    response_status=status,
                    response_body=resp_body,
                )
        except HTTPError as e:
            return BridgeResult(
                success=False,
                source_protocol="ap2",
                target_protocol="x402",
                amount_usd=amount_usd,
                response_status=e.code,
                error=f"HTTP {e.code}: {e.reason}",
            )
        except URLError as e:
            return BridgeResult(
                success=False,
                source_protocol="ap2",
                target_protocol="x402",
                error=f"Network error: {e}",
            )

    def _send_ap2_mandate(
        self,
        endpoint: str,
        mandate: AP2Mandate,
        headers: dict,
        amount_usd: float,
    ) -> BridgeResult:
        """POST an AP2 mandate to an AP2 endpoint."""
        payload = json.dumps(mandate.to_dict()).encode()
        all_headers = {
            **headers,
            "Content-Type": "application/json",
            "X-AP2-Version": "1",
        }
        req = Request(endpoint, data=payload, headers=all_headers, method="POST")
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                status = resp.status
                resp_body = resp.read().decode()
                try:
                    resp_body = json.loads(resp_body)
                except Exception:
                    pass
                return BridgeResult(
                    success=True,
                    source_protocol="x402",
                    target_protocol="ap2",
                    amount_usd=amount_usd,
                    mandate=mandate.to_dict(),
                    response_status=status,
                    response_body=resp_body,
                )
        except HTTPError as e:
            return BridgeResult(
                success=False,
                source_protocol="x402",
                target_protocol="ap2",
                amount_usd=amount_usd,
                response_status=e.code,
                error=f"HTTP {e.code}: {e.reason}",
            )
        except URLError as e:
            return BridgeResult(
                success=False,
                source_protocol="x402",
                target_protocol="ap2",
                error=f"Network error: {e}",
            )
