import sqlite3

import referral


def test_referral_stats_creates_code_before_opening_stats_connection(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(referral, "get_conn", lambda: conn)

    stats = referral.get_referral_stats(100)

    assert stats["code"]
    assert stats["total"] == 0
    assert stats["rewarded"] == 0
    assert stats["pending"] == 0

    referral.record_referral(100, 200, stats["code"])
    updated = referral.get_referral_stats(100)

    assert updated["code"] == stats["code"]
    assert updated["total"] == 1
    assert updated["rewarded"] == 0
    assert updated["pending"] == 1
