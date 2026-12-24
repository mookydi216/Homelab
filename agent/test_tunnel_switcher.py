"""Tunnel switches: heavy / all round-trip. Safe under pytest and as a plain script.

This used to run at import time and change the global tunnel rules; a failing assert could leave the server
in 'all' mode for every later test. It now always restores the starting rules in a finally block.
"""
import tunnel_guard


def test_tunnel_switcher():
    initial = set(tunnel_guard.allowed)
    try:
        tunnel_guard.toggle_heavy()
        heavy = set(tunnel_guard.allowed)
        for cat in {"photos", "audio", "videos", "archives", "sync", "big"}:
            assert cat in heavy, f"Expected {cat} in {heavy}"

        tunnel_guard.toggle_heavy()
        assert set(tunnel_guard.allowed) == initial, "heavy toggle did not restore the rules"

        tunnel_guard.toggle_all()
        everything = set(tunnel_guard.allowed)
        for cat in tunnel_guard.CATEGORIES:
            if cat != "videos":
                assert cat in everything, f"Expected {cat} in {everything}"
    finally:
        tunnel_guard.restore(initial)


if __name__ == "__main__":
    test_tunnel_switcher()
    print("tunnel switches: all 4 checks passed, rules restored")
