"""Stand-in: the locator-only server cannot make a phone ring (no push service)."""


async def start_ring(*_a: object, **_k: object) -> bool:
    return False
