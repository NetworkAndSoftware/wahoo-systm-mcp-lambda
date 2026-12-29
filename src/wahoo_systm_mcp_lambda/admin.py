"""Manage who can sign in to the Lambda-hosted server, and who they coach.

Run with `uv run python -m wahoo_systm_mcp_lambda.admin <command>` (or `just users <command>`).

The allowlist and the token signing secret are SecureString parameters in SSM Parameter Store,
in the region of your default AWS profile (the one `sam deploy` uses). Lambda reads them once
per cold start, so every change to them also recycles the function's running instances. Athletes'
accounts are read for each request, so changes to those don't need it.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import boto3
from botocore.exceptions import ClientError

from wahoo_systm_mcp_lambda.athletes import INVITE_TTL, AthleteStore, clean_name, invite_link
from wahoo_systm_mcp_lambda.oauth import Sealer
from wahoo_systm_mcp_lambda.settings import (
    DEFAULT_SSM_PREFIX,
    SSM_ALLOWED_EMAILS,
    SSM_PUBLIC_URL,
    SSM_SIGNING_SECRET,
    SettingsError,
    normalize_email,
    parse_allowed_emails,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from botocore.client import BaseClient

FUNCTION_NAME = "wahoo-systm-mcp"  # FunctionName in template.yaml

USAGE = """commands:
  list                 Show the Wahoo SYSTM emails allowed to sign in
  allow EMAIL...       Allow emails to sign in (creates the signing secret the first time)
  deny EMAIL...        Stop emails signing in (signs them out everywhere)
  sign-out-all         Replace the signing secret (signs everyone out)
  athletes             Show who coaches whom
  invite NAME          Make a link for someone to share their account with their coach
  remove-athlete NAME  Delete an athlete's stored account

invite and remove-athlete take --coach EMAIL, which you can leave out if only one person can
sign in."""


class Admin:
    """Reads and writes the server's SSM parameters, and recycles the function after changes."""

    def __init__(
        self,
        ssm: BaseClient,
        lambda_client: BaseClient,
        prefix: str = DEFAULT_SSM_PREFIX,
        out: Callable[[str], None] = print,
    ) -> None:
        self._ssm = ssm
        self._lambda = lambda_client
        self._prefix = prefix
        self._athletes = AthleteStore(ssm, prefix)
        self._out = out

    def list(self) -> None:
        emails = self._load_emails()
        for email in sorted(emails):
            self._out(email)
        if not emails:
            self._out("No emails allowed yet. Add one with: allow <email>")

    def allow(self, emails: Sequence[str]) -> None:
        added = parse_allowed_emails(",".join(emails))
        current = self._load_emails()
        self._save_emails(current | added)
        for email in sorted(added):
            self._out(
                f"{email} already can sign in." if email in current else f"{email} can sign in."
            )
        self._recycle()

    def deny(self, emails: Sequence[str]) -> None:
        removed = parse_allowed_emails(",".join(emails))
        current = self._load_emails()
        unknown = sorted(removed - current)
        if unknown:
            msg = f"Not on the allowlist: {', '.join(unknown)}"
            raise SettingsError(msg)
        remaining = current - removed
        self._save_emails(remaining)
        for email in sorted(removed):
            self._out(f"{email} can no longer sign in.")
        if not remaining:
            self._out("Nobody can sign in now.")
        self._recycle()
        for athlete in self._athletes.everyone():
            if athlete.coach in removed:
                self._out(
                    f"{athlete.name}'s account is still stored for {athlete.coach}. To delete it: "
                    f'remove-athlete "{athlete.name}" --coach {athlete.coach}'
                )

    def sign_out_all(self) -> None:
        self._put(SSM_SIGNING_SECRET, _new_signing_secret())
        self._out("Replaced the signing secret: everyone has to connect again.")
        self._recycle()

    def athletes(self) -> None:
        athletes = self._athletes.everyone()
        for athlete in athletes:
            self._out(f"{athlete.coach} coaches {athlete.name} ({athlete.email})")
        if not athletes:
            self._out("No athletes yet. Invite one with: invite <name>")

    def invite(self, name: str, coach: str | None = None) -> None:
        coach = self._coach(coach)
        secret, public_url = self._get(SSM_SIGNING_SECRET), self._get(SSM_PUBLIC_URL)
        if secret is None or public_url is None:
            msg = "Deploy the server first: the link needs its address"
            raise SettingsError(msg)
        name = clean_name(name)
        link = invite_link(Sealer(secret), public_url, coach, name)
        self._out(f"Send this link to {name}. It works for {INVITE_TTL // 86400} days:")
        self._out(link)

    def remove_athlete(self, name: str, coach: str | None = None) -> None:
        # Not _coach(): the coach may no longer be on the allowlist
        coach = normalize_email(coach) if coach else self._coach(None)
        athlete = self._athletes.find(coach, name)
        if athlete is None:
            msg = f"{coach} doesn't coach anyone called {name}"
            raise SettingsError(msg)
        self._athletes.remove(athlete)
        self._out(f"Deleted {athlete.name}'s account: {coach} can no longer coach them here.")

    def _coach(self, email: str | None) -> str:
        allowed = self._load_emails()
        if email is not None:
            email = normalize_email(email)
            if email not in allowed:
                msg = f"{email} isn't on the allowlist, so they can't coach. Allow them first."
                raise SettingsError(msg)
            return email
        if len(allowed) != 1:
            msg = "Say who the coach is, with --coach EMAIL"
            raise SettingsError(msg)
        (only,) = allowed
        return only

    def _load_emails(self) -> frozenset[str]:
        value = self._get(SSM_ALLOWED_EMAILS)
        return parse_allowed_emails(value) if value else frozenset()

    def _save_emails(self, emails: frozenset[str]) -> None:
        if self._get(SSM_SIGNING_SECRET) is None:
            self._put(SSM_SIGNING_SECRET, _new_signing_secret())
        # A JSON array rather than a comma-separated list, as SSM values can't be empty
        self._put(SSM_ALLOWED_EMAILS, json.dumps(sorted(emails)))

    def _get(self, name: str) -> str | None:
        try:
            response = self._ssm.get_parameter(Name=f"{self._prefix}/{name}", WithDecryption=True)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ParameterNotFound":
                return None
            raise
        return response["Parameter"]["Value"]

    def _put(self, name: str, value: str) -> None:
        self._ssm.put_parameter(
            Name=f"{self._prefix}/{name}", Value=value, Type="SecureString", Overwrite=True
        )

    def _recycle(self) -> None:
        """Change the function's configuration so Lambda starts instances that re-read SSM."""
        try:
            self._lambda.update_function_configuration(
                FunctionName=FUNCTION_NAME,
                Description=f"Settings updated {datetime.now(UTC).isoformat(timespec='seconds')}",
            )
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
                raise
            self._out(f"{FUNCTION_NAME} isn't deployed yet; deploy it next.")
            return
        self._out(f"Recycled {FUNCTION_NAME} so it picks up the change.")


def _new_signing_secret() -> str:
    return secrets.token_hex(32)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m wahoo_systm_mcp_lambda.admin",
        description="Manage who can use the Lambda-hosted Wahoo SYSTM MCP server.",
        epilog=USAGE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "command",
        choices=["list", "allow", "deny", "sign-out-all", "athletes", "invite", "remove-athlete"],
    )
    parser.add_argument("values", nargs="*", metavar="EMAIL or NAME")
    parser.add_argument("--coach", metavar="EMAIL", help="the athlete's coach")
    parser.add_argument("--prefix", default=DEFAULT_SSM_PREFIX, help="SSM parameter path")
    args = parser.parse_args(argv)
    if args.command in ("allow", "deny") and not args.values:
        parser.error(f"{args.command} needs at least one email")
    if args.command in ("invite", "remove-athlete") and len(args.values) != 1:
        parser.error(f"{args.command} needs one name; put quotes around a name with spaces")

    session = boto3.session.Session()
    print(f"Region: {session.region_name}")
    admin = Admin(session.client("ssm"), session.client("lambda"), args.prefix)
    commands: dict[str, Callable[[], None]] = {
        "list": admin.list,
        "allow": lambda: admin.allow(args.values),
        "deny": lambda: admin.deny(args.values),
        "sign-out-all": admin.sign_out_all,
        "athletes": admin.athletes,
        "invite": lambda: admin.invite(args.values[0], args.coach),
        "remove-athlete": lambda: admin.remove_athlete(args.values[0], args.coach),
    }
    try:
        commands[args.command]()
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
