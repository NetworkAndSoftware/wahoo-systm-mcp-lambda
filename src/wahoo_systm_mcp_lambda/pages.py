"""The HTML pages people see in their browser: sign-in and sharing."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse, Response

from wahoo_systm_mcp_lambda.settings import normalize_email

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def render_page(body: str, status_code: int = 200, redirects_to: Iterable[str] = ()) -> Response:
    """Wrap trusted HTML in the page layout, with headers that lock the page down.

    Args:
        body: The page's HTML; anything variable in it must already be escaped.
        status_code: The HTTP status.
        redirects_to: URLs a form on the page may redirect to after it's submitted here.

    """
    # Chrome applies form-action to the redirect that answers a form too
    targets = sorted({f"{urlsplit(u).scheme}://{urlsplit(u).netloc}" for u in redirects_to})
    headers = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; "
            f"form-action {' '.join(["'self'", *targets])}; "
            "frame-ancestors 'none'; base-uri 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
    }
    return HTMLResponse(_PAGE.format(body=body), status_code=status_code, headers=headers)


def credentials_form(
    action: str, hidden: tuple[str, str], button: str, email: str = "", error: str | None = None
) -> str:
    """Return a form asking for a Wahoo SYSTM email and password.

    Args:
        action: The path the form posts to.
        hidden: Name and value of a field to send along.
        button: The submit button's text.
        email: The email to fill in, after a failed attempt.
        error: Why the last attempt failed.

    """
    e = html.escape
    name, value = hidden
    error_html = f'<p class="error" role="alert">{e(error)}</p>' if error else ""
    return f"""<form method="post" action="{e(action)}">
      <input type="hidden" name="{e(name)}" value="{e(value)}">
      <label for="email">Your Wahoo SYSTM email</label>
      <input id="email" name="email" type="email" value="{e(email)}" autocomplete="username"
        autocapitalize="none" spellcheck="false" required{"" if email else " autofocus"}>
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password"
        required{" autofocus" if email else ""}>
      {error_html}
      <button type="submit">{e(button)}</button>
    </form>"""


def read_credentials(form: Mapping[str, object]) -> tuple[str, str]:
    """Return the email and password from a submitted credentials_form(), "" where missing."""
    email, password = form.get("email"), form.get("password")
    return (
        normalize_email(email) if isinstance(email, str) else "",
        password if isinstance(password, str) else "",
    )


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wahoo SYSTM MCP sign-in</title>
<style>
  :root {{ color-scheme: light dark; --bg: #f5f6f8; --card: #fff; --text: #16181d;
    --muted: #626873; --accent: #1f5fd1; --error: #b91c1c; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg: #121417; --card: #1d2025;
    --text: #e9ebef; --muted: #9ba1ab; --accent: #6b9cf5; --error: #f87171; }} }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: var(--bg); color: var(--text); font: 16px/1.5 system-ui, sans-serif; }}
  main {{ width: min(380px, calc(100vw - 32px)); background: var(--card); border-radius: 12px;
    padding: 24px; box-sizing: border-box; }}
  h1 {{ font-size: 20px; margin: 0 0 8px; }}
  label {{ display: block; margin-top: 16px; font-weight: 600; }}
  input[type=email], input[type=password] {{ width: 100%; box-sizing: border-box;
    margin-top: 6px; padding: 10px 12px; font: inherit; border: 1px solid var(--muted);
    border-radius: 8px; background: transparent; color: inherit; }}
  button {{ width: 100%; margin-top: 16px; padding: 12px; font: inherit; font-weight: 600;
    border: 0; border-radius: 8px; background: var(--accent); color: #fff; }}
  .error {{ color: var(--error); margin: 8px 0 0; }}
  .note {{ color: var(--muted); font-size: 14px; margin: 16px 0 0; }}
</style>
</head>
<body><main><h1>Wahoo SYSTM MCP</h1>{body}</main></body>
</html>
"""
