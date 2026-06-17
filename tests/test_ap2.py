"""Tests for AP2 mandate structures."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time
import pytest
from ap2_x402_bridge.ap2 import AP2Mandate, AP2PaymentResult, AP2Error


KEY = "test-signing-key-abc123"


class TestAP2Mandate:
    def test_create_and_sign(self):
        m = AP2Mandate.create("agent-1", "https://example.com/api", 5.00, KEY)
        assert m.agent_id == "agent-1"
        assert m.payee_url == "https://example.com/api"
        assert m.max_amount_usd == 5.00
        assert m.signature != ""

    def test_verify_valid_signature(self):
        m = AP2Mandate.create("agent-1", "https://example.com", 1.00, KEY)
        assert m.verify(KEY) is True

    def test_verify_wrong_key(self):
        m = AP2Mandate.create("agent-1", "https://example.com", 1.00, KEY)
        assert m.verify("wrong-key") is False

    def test_verify_no_signature(self):
        m = AP2Mandate(agent_id="a", payee_url="https://x.com", max_amount_usd=1.0)
        assert m.verify(KEY) is False

    def test_is_expired_future(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, KEY, ttl_seconds=300)
        assert m.is_expired() is False

    def test_is_expired_past(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, KEY, ttl_seconds=-1)
        assert m.is_expired() is True

    def test_validate_expired_raises(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, KEY, ttl_seconds=-1)
        with pytest.raises(AP2Error) as exc_info:
            m.validate()
        assert exc_info.value.code == "MANDATE_EXPIRED"

    def test_validate_bad_amount_raises(self):
        m = AP2Mandate(agent_id="a", payee_url="https://x.com", max_amount_usd=-1.0)
        with pytest.raises(AP2Error) as exc_info:
            m.validate()
        assert exc_info.value.code == "INVALID_AMOUNT"

    def test_validate_bad_url_raises(self):
        m = AP2Mandate(agent_id="a", payee_url="not-a-url", max_amount_usd=1.0)
        with pytest.raises(AP2Error) as exc_info:
            m.validate()
        assert exc_info.value.code == "INVALID_PAYEE_URL"

    def test_validate_bad_signature_raises(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, "key-a")
        with pytest.raises(AP2Error) as exc_info:
            m.validate(signing_key="key-b")
        assert exc_info.value.code == "INVALID_SIGNATURE"

    def test_to_dict_roundtrip(self):
        m = AP2Mandate.create("agent-x", "https://data.io/v1", 2.50, KEY,
                               chain="ethereum", purpose="test")
        d = m.to_dict()
        m2 = AP2Mandate.from_dict(d)
        assert m2.agent_id == m.agent_id
        assert m2.max_amount_usd == m.max_amount_usd
        assert m2.signature == m.signature
        assert m2.chain == "ethereum"

    def test_canonical_payload_deterministic(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, KEY)
        assert m.canonical_payload() == m.canonical_payload()

    def test_different_nonces_different_signatures(self):
        m1 = AP2Mandate.create("a", "https://x.com", 1.0, KEY)
        m2 = AP2Mandate.create("a", "https://x.com", 1.0, KEY)
        # Different nonces → different signatures
        assert m1.nonce != m2.nonce
        assert m1.signature != m2.signature

    def test_metadata_preserved(self):
        m = AP2Mandate.create("a", "https://x.com", 1.0, KEY, metadata={"ref": "order-123"})
        d = m.to_dict()
        m2 = AP2Mandate.from_dict(d)
        assert m2.metadata == {"ref": "order-123"}


class TestAP2PaymentResult:
    def test_success_property(self):
        r = AP2PaymentResult(
            mandate_id="nonce-1",
            status="success",
            amount_charged_usd=1.50,
        )
        assert r.success is True

    def test_failed_property(self):
        r = AP2PaymentResult(
            mandate_id="nonce-1",
            status="failed",
            amount_charged_usd=0.0,
        )
        assert r.success is False

    def test_to_dict(self):
        r = AP2PaymentResult("n", "success", 1.0, transaction_id="tx-abc")
        d = r.to_dict()
        assert d["status"] == "success"
        assert d["transaction_id"] == "tx-abc"


if __name__ == "__main__":
    import unittest
    # Run as plain test runner without pytest
    passed = failed = 0
    suite = TestAP2Mandate()
    result_suite = TestAP2PaymentResult()
    tests = [
        suite.test_create_and_sign,
        suite.test_verify_valid_signature,
        suite.test_verify_wrong_key,
        suite.test_verify_no_signature,
        suite.test_is_expired_future,
        suite.test_is_expired_past,
        suite.test_to_dict_roundtrip,
        suite.test_canonical_payload_deterministic,
        suite.test_different_nonces_different_signatures,
        suite.test_metadata_preserved,
        result_suite.test_success_property,
        result_suite.test_failed_property,
        result_suite.test_to_dict,
    ]
    for t in tests:
        try:
            t()
            print(f"  ✓ {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
            failed += 1

    # Test raises manually
    raises_tests = [
        (suite.test_validate_expired_raises, AP2Error),
        (suite.test_validate_bad_amount_raises, AP2Error),
        (suite.test_validate_bad_url_raises, AP2Error),
        (suite.test_validate_bad_signature_raises, AP2Error),
    ]
    for t, exc_type in raises_tests:
        try:
            t()
            print(f"  ✓ {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
