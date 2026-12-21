import re
from app.api.v1.routes.bots import generate_bot_secret_key, hash_bot_key


def test_alphanumeric_secret_key_format():
    keys = set()
    for _ in range(50):
        raw, prefix, digest = generate_bot_secret_key()
        assert raw.startswith("tbk_")
        body = raw[4:]
        assert len(body) == 32
        assert re.fullmatch(r"[A-Za-z0-9]{32}", body)
        assert prefix == raw[:12]
        assert len(digest) == 64
        assert digest == hash_bot_key(raw)
        keys.add(raw)
    assert len(keys) == 50
