"""The athletes people coach: invitations, and the Wahoo SYSTM accounts athletes have shared.

Wahoo SYSTM has no way to give a coach access, so the server signs in as the athlete. Unlike the
signed-in users' own passwords, which exist only inside their tokens, an athlete's password is
stored: as a SecureString in SSM Parameter Store, under a path for each coach.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from wahoo_systm_mcp_lambda.oauth import Sealed, Sealer
from wahoo_systm_mcp_lambda.settings import SSM_PREFIX

if TYPE_CHECKING:
    from botocore.client import BaseClient

SHARE_PATH = "/share"
INVITE_TTL = 7 * 24 * 60 * 60  # 7 days

_INVITE = b"wahoo-systm-mcp/v1/invite"
_NAME = re.compile(r"^[^\W_](?:[^\W_]|[ .'-]){0,39}$")


class Invite(Sealed):
    """Lets whoever holds the link share their Wahoo SYSTM account with a coach, as `name`."""

    coach: str
    name: str
    exp: float


@dataclass(frozen=True, slots=True)
class Athlete:
    """A Wahoo SYSTM account shared with a coach."""

    coach: str  # The coach's Wahoo SYSTM email
    name: str  # What the coach calls the athlete; unique for that coach
    email: str
    password: str = field(repr=False)


def clean_name(name: str) -> str:
    """Tidy an athlete's name, or raise ValueError if it can't be used."""
    cleaned = " ".join(unicodedata.normalize("NFC", name).split())
    if not _NAME.match(cleaned):
        msg = (
            f"Not a usable name: {name!r}. Use up to 40 letters, digits, spaces, periods, "
            "apostrophes and hyphens, starting with a letter or digit."
        )
        raise ValueError(msg)
    return cleaned


def same_name(a: str, b: str) -> bool:
    return _name_key(a) == _name_key(b)


def invite_link(sealer: Sealer, public_url: str, coach: str, name: str) -> str:
    invite = Invite(coach=coach, name=clean_name(name), exp=time.time() + INVITE_TTL)
    return f"{public_url.rstrip('/')}{SHARE_PATH}?invite={sealer.seal(_INVITE, invite)}"


def open_invite(sealer: Sealer, sealed: str) -> Invite | None:
    return sealer.open(_INVITE, sealed, Invite)


class AthleteStore:
    """Reads and writes shared accounts in SSM. Calls block, so async code uses a thread."""

    def __init__(self, ssm: BaseClient) -> None:
        self._ssm = ssm
        # template.yaml lets the function write only under this path
        self._path = f"{SSM_PREFIX}/coaching"

    def of(self, coach: str) -> list[Athlete]:
        """Return a coach's athletes, by name."""
        return self._read(f"{self._path}/{_digest(coach)}")

    def everyone(self) -> list[Athlete]:
        """Return all athletes, by coach and name."""
        return self._read(self._path)

    def _read(self, path: str) -> list[Athlete]:
        athletes: list[Athlete] = []
        page: dict[str, str] = {}
        while True:
            response = self._ssm.get_parameters_by_path(
                Path=path, Recursive=True, WithDecryption=True, **page
            )
            athletes += [_decode(parameter["Value"]) for parameter in response["Parameters"]]
            if not response.get("NextToken"):
                return sorted(athletes, key=lambda a: (a.coach, _name_key(a.name)))
            page = {"NextToken": response["NextToken"]}

    def find(self, coach: str, name: str) -> Athlete | None:
        return next((a for a in self.of(coach) if same_name(a.name, name)), None)

    def save(self, athlete: Athlete) -> None:
        self._ssm.put_parameter(
            Name=self._parameter(athlete),
            Value=_encode(athlete),
            Type="SecureString",
            Overwrite=True,
        )

    def remove(self, athlete: Athlete) -> None:
        self._ssm.delete_parameter(Name=self._parameter(athlete))

    def _parameter(self, athlete: Athlete) -> str:
        # Digests, as parameter names allow few characters and aren't encrypted
        return f"{self._path}/{_digest(athlete.coach)}/{_digest(_name_key(athlete.name))}"


def _name_key(name: str) -> str:
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _encode(athlete: Athlete) -> str:
    # Base64, as SSM rejects values containing "{{", which a password may
    return base64.b64encode(json.dumps(asdict(athlete)).encode()).decode()


def _decode(value: str) -> Athlete:
    return Athlete(**json.loads(base64.b64decode(value)))
