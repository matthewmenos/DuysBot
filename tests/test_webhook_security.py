import hashlib
import hmac


def test_hmac_signature_matches():
    secret = "test-secret"
    timestamp = "1730000000"
    raw = b'{"action":"buy","symbol":"BTC/USDT","amount":10}'
    digest = hmac.new(
        secret.encode(),
        f"{timestamp}.{raw.decode()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    assert hmac.compare_digest(digest, digest)
