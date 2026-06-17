"""Tests for AP2 ↔ x402 converters."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from ap2_x402_bridge.ap2 import AP2Mandate, AP2Error
from ap2_x402_bridge.x402 import X402Challenge, X402PaymentPayload, X402Error
from ap2_x402_bridge.converter import AP2ToX402Converter, X402ToAP2Converter

KEY = "test-key-converter"


class TestAP2ToX402Converter:
    def setup_method(self):
        self.converter = AP2ToX402Converter(bridge_signing_key=KEY)

    def _make_mandate(self, amount=5.00, chain="base", ttl=300):
        return AP2Mandate.create("agent-1", "https://data.io/v1", amount, KEY,
                                  chain=chain, ttl_seconds=ttl)

    def _make_challenge(self, amount_usd=2.00, network="base"):
        return X402Challenge.simple("https://data.io/v1", amount_usd, network)

    def test_basic_conversion(self):
        mandate = self._make_mandate(amount=5.00)
        challenge = self._make_challenge(amount_usd=2.00)
        payload = self.converter.convert(mandate, challenge)
        assert isinstance(payload, X402PaymentPayload)
        assert payload.scheme == "exact"
        assert payload.network == "base"

    def test_payment_payload_has_signature(self):
        mandate = self._make_mandate()
        challenge = self._make_challenge()
        payload = self.converter.convert(mandate, challenge)
        assert "signature" in payload.payload
        assert len(payload.payload["signature"]) == 64  # sha256 hex

    def test_payment_payload_encodes_mandate_nonce(self):
        mandate = self._make_mandate()
        challenge = self._make_challenge()
        payload = self.converter.convert(mandate, challenge)
        auth = payload.payload["authorization"]
        assert auth["mandate_nonce"] == mandate.nonce
        assert auth["agent_id"] == "agent-1"

    def test_insufficient_mandate_raises(self):
        mandate = self._make_mandate(amount=1.00)
        challenge = self._make_challenge(amount_usd=5.00)
        with pytest.raises(X402Error) as exc_info:
            self.converter.convert(mandate, challenge)
        assert exc_info.value.code == "MANDATE_INSUFFICIENT"

    def test_expired_mandate_raises(self):
        mandate = self._make_mandate(ttl=-1)  # already expired
        challenge = self._make_challenge()
        with pytest.raises(X402Error) as exc_info:
            self.converter.convert(mandate, challenge)
        assert exc_info.value.code == "MANDATE_EXPIRED"

    def test_network_normalisation(self):
        # "ethereum" mandate chain → "ethereum" x402 network
        mandate = self._make_mandate(chain="ethereum")
        challenge = X402Challenge.simple("https://x.com", 1.0, "ethereum")
        payload = self.converter.convert(mandate, challenge)
        assert payload.network == "ethereum"

    def test_network_alias_normalisation(self):
        # "eth" (AP2 alias) → "ethereum" (x402 name)
        mandate = self._make_mandate(chain="eth")
        challenge = X402Challenge.simple("https://x.com", 1.0, "ethereum")
        payload = self.converter.convert(mandate, challenge)
        assert payload.network == "ethereum"

    def test_header_encodable(self):
        mandate = self._make_mandate()
        challenge = self._make_challenge()
        payload = self.converter.convert(mandate, challenge)
        header = payload.to_header()
        assert isinstance(header, str)
        # Should decode back cleanly
        decoded = X402PaymentPayload.from_header(header)
        assert decoded.scheme == payload.scheme

    def test_no_payment_options_raises(self):
        from ap2_x402_bridge.x402 import X402Challenge
        mandate = self._make_mandate()
        empty_challenge = X402Challenge(accepts=[])
        with pytest.raises(X402Error) as exc_info:
            self.converter.convert(mandate, empty_challenge)
        assert exc_info.value.code == "NO_ACCEPTED_NETWORK"


class TestX402ToAP2Converter:
    def setup_method(self):
        self.converter = X402ToAP2Converter()

    def _make_challenge(self, amount_usd=3.00, network="base"):
        return X402Challenge.simple("https://api.example.com/data", amount_usd, network, "Test data")

    def test_create_unsigned_mandate(self):
        challenge = self._make_challenge(amount_usd=3.00)
        mandate = self.converter.create_unsigned_mandate(challenge, "agent-2")
        assert mandate.agent_id == "agent-2"
        assert mandate.max_amount_usd == 3.00
        assert mandate.signature == ""

    def test_convert_produces_signed_mandate(self):
        challenge = self._make_challenge(amount_usd=1.50)
        mandate = self.converter.convert(challenge, "agent-2", KEY)
        assert mandate.signature != ""
        assert mandate.verify(KEY) is True

    def test_payee_url_from_challenge_resource(self):
        challenge = self._make_challenge()
        mandate = self.converter.convert(challenge, "agent-2", KEY)
        assert mandate.payee_url == "https://api.example.com/data"

    def test_amount_from_challenge(self):
        challenge = self._make_challenge(amount_usd=2.75)
        mandate = self.converter.convert(challenge, "agent-2", KEY)
        assert abs(mandate.max_amount_usd - 2.75) < 0.001

    def test_network_normalised(self):
        challenge = X402Challenge.simple("https://x.com", 1.0, "ethereum")
        mandate = self.converter.convert(challenge, "agent-2", KEY, preferred_network="ethereum")
        # "ethereum" in x402 → "ethereum" stays (bidirectional mapping)
        assert mandate.chain == "ethereum"

    def test_preferred_network_selection(self):
        from ap2_x402_bridge.x402 import X402PaymentDetails
        challenge = X402Challenge(accepts=[
            X402PaymentDetails("exact", "ethereum", "3000000", "https://x.com"),
            X402PaymentDetails("exact", "base", "2800000", "https://x.com"),
        ])
        mandate = self.converter.convert(challenge, "agent-2", KEY, preferred_network="base")
        assert abs(mandate.max_amount_usd - 2.80) < 0.001

    def test_empty_challenge_raises(self):
        from ap2_x402_bridge.x402 import X402Challenge as Ch
        empty = Ch(accepts=[])
        with pytest.raises(AP2Error) as exc_info:
            self.converter.convert(empty, "agent-2", KEY)
        assert exc_info.value.code == "NO_PAYMENT_OPTIONS"

    def test_mandate_request_dict(self):
        challenge = self._make_challenge(amount_usd=5.00)
        params = self.converter.challenge_to_mandate_request(challenge, "agent-x")
        assert params["agent_id"] == "agent-x"
        assert params["max_amount_usd"] == 5.00
        assert "payee_url" in params
        assert "ttl_seconds" in params


if __name__ == "__main__":
    passed = failed = 0
    for cls in [TestAP2ToX402Converter, TestX402ToAP2Converter]:
        inst = cls()
        for name in dir(inst):
            if name.startswith("test_"):
                try:
                    inst.setup_method()
                    getattr(inst, name)()
                    print(f"  ✓ {name}")
                    passed += 1
                except Exception as e:
                    print(f"  ✗ {name}: {e}")
                    failed += 1
    print(f"\n{passed} passed, {failed} failed")
