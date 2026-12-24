"""Stand-in for the full agent's change feed: the locator-only server has no phone sync to wake."""


class _Hub:
    async def bump(self, *_a: object, **_k: object) -> None:
        return None


hub = _Hub()
