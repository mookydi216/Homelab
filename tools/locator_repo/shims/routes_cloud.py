"""Stand-in: the locator-only server has no cloud accounts, so no account session ever sees phones."""

from fastapi import HTTPException, Request


def profile_session(request: Request) -> str:
    raise HTTPException(403, "this server has no accounts")


def _needs(name: str, perm: str) -> None:
    raise HTTPException(403, "this server has no accounts")
