"""Tests for BridgeServer (simulation mode — no real HTTP calls)."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from ap2_x402_bridge.ap2 import AP2Mandate, AP2Error
from ap2_x402_bridge.x402 import X402Challenge
from ap2_x402_bridge.bridge import BridgeServer, BridgeResult, ConversionError

KEY = "bridge-test-key-xyz"


def make_bridge(**kwargs) -> BridgeServer:
    return BridgeServer(signing_key=KEY, simulate_payments=True, **kwargs)


def make_mandate(amount=5.00, chain="base", ttl=300) -> AP2Mandate:
    return AP2Mandate.create("agent-1", "https://data.io/v1", amount, KEY,
                              chain=chain, ttl_seconds=ttl)


def make_challenge(amount_usd=2.00, network="base") -> X402Challenge:
    return X402Challenge.simple("https://data.io/v1", amount_usd, network)


class TestAP2ToX402Flow:
    def test_successful_payment(self):
        bridge = make_bridge()
        mandate = make_mandate(amount=5.00)
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.success is True
        assert result.source_protocol == "ap2"
        assert result.target_protocol == "x402"
        assert result.amount_usd == 2.00

    def test_bridge_result_has_payment_header(self):
        bridge = make_bridge()
        mandate = make_mandate()
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.payment_header != ""

    def test_bridge_result_has_mandate(self):
        bridge = make_bridge()
        mandate = make_mandate()
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.mandate is not None
        assert result.mandate["agent_id"] == "agent-1"

    def test_expired_mandate_returns_failure(self):
        bridge = make_bridge()
        mandate = make_mandate(ttl=-1)
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.success is False
        assert "expired" in result.error.lower()

    def test_insufficient_mandate_returns_failure(self):
        bridge = make_bridge()
        # Mandate only covers $1 but challenge costs $2
        mandate = make_mandate(amount=1.00)
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.success is False
        assert "insufficient" in result.error.lower()

    def test_ok_property(self):
        bridge = make_bridge()
        mandate = make_mandate()
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.ok is True

    def test_result_has_request_id(self):
        bridge = make_bridge()
        mandate = make_mandate()
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert result.request_id != ""

    def test_on_payment_callback_called(self):
        calls = []
        bridge = make_bridge(on_payment=lambda r: calls.append(r))
        mandate = make_mandate()
        bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert len(calls) == 1
        assert calls[0].success is True

    def test_on_payment_callback_not_called_on_failure(self):
        calls = []
        bridge = make_bridge(on_payment=lambda r: calls.append(r))
        mandate = make_mandate(ttl=-1)
        bridge.ap2_to_x402(mandate, "https://data.io/v1")
        assert len(calls) == 0

    def test_verify_mandate_false_skips_validation(self):
        bridge = make_bridge()
        # Expired mandate with verify=False — should reach conversion step
        mandate = make_mandate(ttl=-1)
        result = bridge.ap2_to_x402(mandate, "https://data.io/v1", verify_mandate=False)
        # The converter will still reject expired mandates
        # but the outer validate() is skipped
        assert isinstance(result, BridgeResult)


class TestX402ToAP2Flow:
    def test_successful_conversion(self):
        bridge = make_bridge()
        challenge = make_challenge(amount_usd=1.50)
        result = bridge.x402_to_ap2(challenge, "https://ap2.io/pay", "agent-2")
        assert result.success is True
        assert result.source_protocol == "x402"
        assert result.target_protocol == "ap2"
        assert result.amount_usd == 1.50

    def test_mandate_in_result(self):
        bridge = make_bridge()
        challenge = make_challenge()
        result = bridge.x402_to_ap2(challenge, "https://ap2.io/pay", "agent-2")
        assert result.mandate is not None
        assert result.mandate["agent_id"] == "agent-2"

    def test_empty_challenge_returns_failure(self):
        bridge = make_bridge()
        empty = X402Challenge(accepts=[])
        result = bridge.x402_to_ap2(empty, "https://ap2.io/pay", "agent-2")
        assert result.success is False
        assert "NO_PAYMENT_OPTIONS" in result.error

    def test_result_timestamp(self):
        import time
        bridge = make_bridge()
        before = time.time()
        result = bridge.x402_to_ap2(make_challenge(), "https://ap2.io/pay", "agent-2")
        assert result.timestamp >= before


class TestAutoDetect:
    def test_pay_with_mandate(self):
        bridge = make_bridge()
        mandate = make_mandate()
        result = bridge.pay("https://data.io/v1", mandate=mandate)
        assert result.success is True
        assert result.source_protocol == "ap2"

    def test_pay_without_mandate_needs_agent_id(self):
        bridge = make_bridge()
        with pytest.raises(ConversionError):
            bridge.pay("https://data.io/v1")  # no mandate, no agent_id → error

    def test_pay_without_mandate_with_agent_id(self):
        bridge = make_bridge()
        result = bridge.pay("https://data.io/v1", agent_id="agent-3")
        assert result.success is True
        assert result.source_protocol == "x402"


class TestBridgeResult:
    def test_ok_alias(self):
        r = BridgeResult(success=True, source_protocol="ap2", target_protocol="x402")
        assert r.ok is True

    def test_metadata_dict(self):
        r = BridgeResult(
            success=True, source_protocol="ap2", target_protocol="x402",
            metadata={"order_id": "ord-123"}
        )
        assert r.metadata["order_id"] == "ord-123"


if __name__ == "__main__":
    passed = failed = 0
    for cls in [TestAP2ToX402Flow, TestX402ToAP2Flow, TestAutoDetect, TestBridgeResult]:
        inst = cls()
        for name in dir(inst):
            if name.startswith("test_"):
                try:
                    getattr(inst, name)()
                    print(f"  ✓ {name}")
                    passed += 1
                except Exception as e:
                    print(f"  ✗ {name}: {e}")
                    failed += 1
    print(f"\n{passed} passed, {failed} failed")
