"""The page where an athlete accepts an invitation and shares their Wahoo SYSTM account."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import TYPE_CHECKING

from wahoo_systm_mcp_lambda.athletes import (
    SHARE_PATH,
    Athlete,
    AthleteStore,
    Invite,
    open_invite,
)
from wahoo_systm_mcp_lambda.pages import credentials_form, read_credentials, render_page

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from starlette.requests import Request
    from starlette.responses import Response

    from wahoo_systm_mcp_lambda.oauth import Sealer
    from wahoo_systm_mcp_lambda.settings import RemoteSettings

logger = logging.getLogger(__name__)


class SharePage:
    def __init__(
        self,
        settings: RemoteSettings,
        sealer: Sealer,
        athletes: AthleteStore,
        check_password: Callable[[str, str], Awaitable[tuple[int, str] | None]],
    ) -> None:
        self._coaches = settings.allowed_emails
        self._sealer = sealer
        self._athletes = athletes
        self._check_password = check_password

    async def handle(self, request: Request) -> Response:
        """GET shows what the athlete agrees to and a sign-in form; POST stores the account."""
        params = await request.form() if request.method == "POST" else request.query_params
        sealed = params.get("invite")
        invite = open_invite(self._sealer, sealed) if isinstance(sealed, str) else None
        if invite is None or invite.coach not in self._coaches:
            body = "<p>This invitation has expired. Ask your coach for a new link.</p>"
            return render_page(body, status_code=400)
        assert isinstance(sealed, str)  # noqa: S101 - invite was opened from it
        if request.method == "GET":
            return _form(sealed, invite)

        email, password = read_credentials(params)
        failure = await self._share(invite, email, password)
        if failure is not None:
            status_code, message = failure
            return _form(sealed, invite, message, email, status_code)
        logger.info("An athlete shared their account with a coach")
        coach = html.escape(invite.coach)
        return render_page(
            f"<p>Done. <strong>{coach}</strong> can now coach you in Wahoo SYSTM.</p>"
            f'<p class="note">To stop, ask {coach} to remove you, or change your Wahoo SYSTM '
            "password. You can close this page.</p>"
        )

    async def _share(self, invite: Invite, email: str, password: str) -> tuple[int, str] | None:
        """Store the account, or return (HTTP status, message) if it can't be shared."""
        if email == invite.coach:
            return 400, "That's your coach's own account. Sign in with yours."
        failure = await self._check_password(email, password)
        if failure is not None:
            return failure
        # A second use of a link may update the password, but not swap in another account
        existing = await asyncio.to_thread(self._athletes.find, invite.coach, invite.name)
        if existing is not None and existing.email != email:
            return 409, (
                f"{invite.name} already shares a different account. "
                "Ask your coach to remove it first."
            )
        athlete = Athlete(coach=invite.coach, name=invite.name, email=email, password=password)
        await asyncio.to_thread(self._athletes.save, athlete)
        return None


def _form(
    sealed: str, invite: Invite, error: str | None = None, email: str = "", status_code: int = 200
) -> Response:
    e = html.escape
    form = credentials_form(SHARE_PATH, ("invite", sealed), "Sign in and share", email, error)
    body = f"""<p>Hi {e(invite.name)}, <strong>{e(invite.coach)}</strong> wants to coach you in
      Wahoo SYSTM. If you sign in, they can use Claude to:</p>
    <ul>
      <li>see and change your training calendar</li>
      <li>see your rider profile and fitness tests</li>
    </ul>
    {form}
    <p class="note">Wahoo SYSTM has no coach access, so this server stores your password,
      encrypted, and signs in as you. Your coach isn't shown it, but whoever runs this server
      could read it. Don't share if you use the same password elsewhere. Changing your Wahoo
      SYSTM password ends the access.</p>"""
    return render_page(body, status_code)
