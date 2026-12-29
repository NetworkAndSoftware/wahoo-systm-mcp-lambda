"""Wahoo SYSTM clients for the people signed in to the remote server."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from wahoo_systm_mcp.client import AuthenticationError, InvalidCredentialsError, WahooClient

from wahoo_systm_mcp_lambda.athletes import same_name
from wahoo_systm_mcp_lambda.oauth import WahooAccessToken

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from wahoo_systm_mcp_lambda.athletes import Athlete, AthleteStore

# Sign in to Wahoo again after this long, in case its session token has expired
SESSION_MAX_AGE = 60 * 60

RECONNECT_MESSAGE = (
    "Wahoo SYSTM no longer accepts the email and password this connector signed in with. "
    "Disconnect and reconnect it in Claude's connector settings."
)


def _try_later(error: AuthenticationError) -> ToolError:
    """Explain a sign-in that failed for another reason than a wrong email or password.

    Wahoo SYSTM may be unreachable, or have refused the sign-in for now. The stored password
    may still be right, so this doesn't ask anyone to reconnect.
    """
    return ToolError(
        f"Couldn't sign in to Wahoo SYSTM just now ({error.message}). Try again in a few minutes."
    )


# The athlete the current tool call acts for, or None for the user's own account
_athlete: ContextVar[str | None] = ContextVar("athlete", default=None)


@contextmanager
def acting_for(athlete: str) -> Generator[None]:
    """Make UserClients.get() return the client of an athlete the user coaches."""
    reset = _athlete.set(athlete)
    try:
        yield
    finally:
        _athlete.reset(reset)


def signed_in_user() -> WahooAccessToken:
    """Return the access token of the user who made this request."""
    token = get_access_token()
    if not isinstance(token, WahooAccessToken):
        msg = "Not signed in"
        raise ToolError(msg)
    return token


@dataclass
class _Session:
    client: WahooClient
    password_digest: bytes
    signed_in_at: float


class UserClients:
    """A signed-in WahooClient per user, kept for the lifetime of the server instance.

    Each user has their own client: WahooClient caches the rider profile, so sharing one
    between users would leak data. Clients sign in with the Wahoo credentials carried by the
    request's access token, on first use and again after SESSION_MAX_AGE or a password change.

    Within acting_for(), get() returns the client of an athlete the user coaches instead.
    """

    def __init__(
        self,
        client_factory: Callable[[], WahooClient] = WahooClient,
        *,
        athletes: AthleteStore | None = None,
        session_max_age: float = SESSION_MAX_AGE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_factory = client_factory
        self._athletes = athletes
        self._session_max_age = session_max_age
        self._clock = clock
        self._sessions: dict[str, _Session] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def get(self) -> WahooClient:
        """Return the signed-in client for the account this tool call acts on."""
        user = signed_in_user()
        name = _athlete.get()
        if name is not None:
            return await self._athlete_client(await self._find_athlete(user.email, name))
        try:
            return await self._client_for(user.email, user.email, user.password.get_secret_value())
        except InvalidCredentialsError as e:
            raise ToolError(RECONNECT_MESSAGE) from e
        except AuthenticationError as e:
            raise _try_later(e) from e

    async def _find_athlete(self, coach: str, name: str) -> Athlete:
        # Read for every call, so removing an athlete takes effect at once on all instances
        shared = await asyncio.to_thread(self._athletes.of, coach) if self._athletes else []
        for athlete in shared:
            if same_name(athlete.name, name):
                return athlete
        names = ", ".join(athlete.name for athlete in shared) or "nobody yet"
        msg = f"You don't coach anyone called {name}. You coach: {names}."
        raise ToolError(msg)

    async def _athlete_client(self, athlete: Athlete) -> WahooClient:
        try:
            # Not the session of the athlete's own connector, whose password may differ
            key = f"coached:{athlete.email}"
            return await self._client_for(key, athlete.email, athlete.password)
        except InvalidCredentialsError as e:
            msg = (
                f"Wahoo SYSTM no longer accepts the password {athlete.name} shared. "
                f"Send {athlete.name} a new invitation link to coach them again."
            )
            raise ToolError(msg) from e
        except AuthenticationError as e:
            raise _try_later(e) from e

    async def _client_for(self, key: str, email: str, password: str) -> WahooClient:
        digest = hashlib.sha256(password.encode()).digest()
        async with self._locks[key]:
            session = self._sessions.get(key)
            if (
                session is not None
                and session.password_digest == digest
                and self._clock() - session.signed_in_at < self._session_max_age
            ):
                return session.client

            # Sign the existing client in again rather than replacing it, as other requests
            # for this user may still be using it
            client = session.client if session is not None else self._client_factory()
            try:
                await client.authenticate(email, password)
            except BaseException:
                self._sessions.pop(key, None)
                await client.close()
                raise
            self._sessions[key] = _Session(client, digest, self._clock())
            return client

    async def close(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await session.client.close()
