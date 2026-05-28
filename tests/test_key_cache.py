"""Test that the RSA private key is read from disk only once and cached."""
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import kalshi_weather_bot.kalshi_client as kc


def _write_pem(path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path.write_bytes(pem)


def test_key_loaded_once(tmp_path, monkeypatch):
    pem_path = tmp_path / "key.pem"
    _write_pem(pem_path)

    kc._key_cache.clear()
    calls = {"n": 0}
    real_open = open

    def counting_open(p, *a, **k):
        if str(p) == str(pem_path):
            calls["n"] += 1
        return real_open(p, *a, **k)

    monkeypatch.setattr("builtins.open", counting_open)

    k1 = kc._load_private_key(str(pem_path))
    k2 = kc._load_private_key(str(pem_path))
    assert k1 is k2
    assert calls["n"] == 1, f"PEM read {calls['n']} times, expected 1"
