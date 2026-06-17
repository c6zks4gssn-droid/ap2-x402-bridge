"""
ap2-x402-bridge: Bridge between Google AP2 (Agent Payment Protocol) and Coinbase x402.

The only open-source bridge between the two dominant agent payment protocols of 2026.

    from ap2_x402_bridge import BridgeServer

    # AP2 agent → x402 endpoint
    bridge = BridgeServer()
    result = await bridge.ap2_to_x402(mandate=ap2_mandate, x402_url="https://api.example.com")

    # x402 agent → AP2 endpoint
    result = await bridge.x402_to_ap2(challenge=x402_challenge, ap2_endpoint="https://...")
"""

from .ap2 import AP2Mandate, AP2PaymentResult, AP2Error
from .x402 import X402Challenge, X402PaymentResult, X402Error
from .bridge import BridgeServer, BridgeResult, ConversionError
from .converter import AP2ToX402Converter, X402ToAP2Converter

__version__ = "0.1.0"
__all__ = [
    "BridgeServer",
    "BridgeResult",
    "ConversionError",
    "AP2Mandate",
    "AP2PaymentResult",
    "AP2Error",
    "X402Challenge",
    "X402PaymentResult",
    "X402Error",
    "AP2ToX402Converter",
    "X402ToAP2Converter",
]
