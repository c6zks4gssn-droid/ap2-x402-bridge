"""Tests for x402 data structures."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import pytest
from ap2_x402_bridge.x402 import (
    X402Challenge, X402PaymentDetails, X402PaymentPayload, X402PaymentResult, X402Error
)


class TestX402PaymentDetails:
    def test_from_dict_camel_case(self):
        d = {
            "scheme": "exact",
            "network": "base",
            "maxAmountRequired": "1000000",
            "resource": "https://api.example.com/data",
            "description": "One call",
        }
        opt = X402PaymentDetails.from_dict(d)
        assert opt.scheme == "exact"
        assert opt.network == "base"
        assert opt.max_amount_required == "1000000"
        assert opt.resource == "https://api.example.com/data"

    def test_from_dict_snake_case(self):
        d = {
            "scheme": "exact",
            "network": "ethereum",
            "max_amount_required": "2000000",
            "resource": "https://x.com",
        }
        opt = X402PaymentDetails.from_dict(d)
        assert opt.max_amount_required == "2000000"

    def test_to_dict(self):
        opt = X402PaymentDetails("exact", "base", "500000", "https://x.com")
        d = opt.to_dict()
        assert d["scheme"] == "exact"
        assert d["max_amount_required"] == "500000"


class TestX402Challenge:
    def test_simple_constructor(self):
        ch = X402Challenge.simple("https://api.io/v1", 1.00, "base", "API call")
        assert len(ch.accepts) == 1
        assert ch.preferred.network == "base"
        assert ch.preferred.max_amount_required == "1000000"

    def test_amount_usd_base(self):
        ch = X402Challenge.simple("https://x.com", 2.50, "base")
        assert ch.amount_usd("base") == 2.50

    def test_amount_usd_rounding(self):
        # 1.234567 → 1234567 raw → 1.234567 USD
        ch = X402Challenge.simple("https://x.com", 1.234567, "base")
        assert abs(ch.amount_usd("base") - 1.234567) < 0.000001

    def test_preferred_for_network(self):
        ch = X402Challenge(accepts=[
            X402PaymentDetails("exact", "ethereum", "1000000", "https://x.com"),
            X402PaymentDetails("exact", "base", "900000", "https://x.com"),
        ])
        pref = ch.preferred_for_network("base")
        assert pref.network == "base"
        assert pref.max_amount_required == "900000"

    def test_preferred_for_unknown_network_returns_first(self):
        ch = X402Challenge.simple("https://x.com", 1.0, "base")
        # "solana" not in accepts, falls back to preferred (first)
        pref = ch.preferred_for_network("solana")
        assert pref.network == "base"

    def test_to_dict_roundtrip(self):
        ch = X402Challenge.simple("https://data.io/api", 3.00, "ethereum", "Data access")
        d = ch.to_dict()
        ch2 = X402Challenge.from_dict(d)
        assert ch2.preferred.network == "ethereum"
        assert ch2.amount_usd("ethereum") == 3.00

    def test_from_json(self):
        raw = json.dumps({
            "x402Version": 1,
            "error": "Payment required",
            "accepts": [{
                "scheme": "exact",
                "network": "base",
                "maxAmountRequired": "500000",
                "resource": "https://api.io",
            }],
            "payer": "",
        })
        ch = X402Challenge.from_json(raw)
        assert ch.amount_usd("base") == 0.50

    def test_no_accepts_returns_zero_amount(self):
        ch = X402Challenge(accepts=[])
        assert ch.amount_usd("base") == 0.0
        assert ch.preferred is None


class TestX402PaymentPayload:
    def test_header_roundtrip(self):
        payload = X402PaymentPayload(
            scheme="exact",
            network="base",
            payload={"signature": "0xabc", "nonce": "xyz"},
        )
        header = payload.to_header()
        assert isinstance(header, str)
        # Decode
        p2 = X402PaymentPayload.from_header(header)
        assert p2.scheme == "exact"
        assert p2.network == "base"
        assert p2.payload["signature"] == "0xabc"

    def test_header_no_padding(self):
        # Base64url header should not have = padding
        payload = X402PaymentPayload("exact", "base", {"sig": "abc"})
        header = payload.to_header()
        assert "=" not in header

    def test_to_dict(self):
        payload = X402PaymentPayload("exact", "ethereum", {"sig": "0x1"})
        d = payload.to_dict()
        assert d["x402Version"] == 1
        assert d["scheme"] == "exact"
        assert d["network"] == "ethereum"


class TestX402PaymentResult:
    def test_success(self):
        r = X402PaymentResult(success=True, transaction_id="tx-1", amount_usd=1.50)
        assert r.success is True

    def test_to_dict(self):
        r = X402PaymentResult(success=False, error="Payment failed")
        d = r.to_dict()
        assert d["success"] is False


if __name__ == "__main__":
    passed = failed = 0
    all_tests = []
    for cls in [TestX402PaymentDetails, TestX402Challenge, TestX402PaymentPayload, TestX402PaymentResult]:
        inst = cls()
        for name in dir(inst):
            if name.startswith("test_"):
                all_tests.append(getattr(inst, name))

    for t in all_tests:
        try:
            t()
            print(f"  ✓ {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
