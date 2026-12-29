"""Tests for coaching: invitations, the share page, and the coach_ tools."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import httpx
import pytest
from wahoo_systm_mcp.server import mcp

from tests.test_admin import FakeLambda, FakeSsm
from tests.test_remote import (
    ALICE,
    BOB,
    MCP_HEADERS,
    PASSWORDS,
    PUBLIC_URL,
    SECRET,
    FakeWahoo,
    Server,
    make_settings,
    query,
)
from wahoo_systm_mcp_lambda import admin
from wahoo_systm_mcp_lambda.admin import Admin
from wahoo_systm_mcp_lambda.app import create_remote_app
from wahoo_systm_mcp_lambda.athletes import (
    INVITE_TTL,
    Athlete,
    AthleteStore,
    clean_name,
    invite_link,
    open_invite,
)
from wahoo_systm_mcp_lambda.clients import UserClients
from wahoo_systm_mcp_lambda.oauth import MAX_FAILED_LOGINS, Sealer
from wahoo_systm_mcp_lambda.settings import SettingsError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from wahoo_systm_mcp_lambda.settings import RemoteSettings

SAM = "sam@example.com"  # Not on the allowlist: athletes don't need to be
SAM_PASSWORD = 'pass "{{word}}" é'
WEEK = {"start_date": "2026-09-01", "end_date": "2026-09-07"}


@pytest.fixture
def ssm() -> FakeSsm:
    return FakeSsm()


@pytest.fixture
def store(ssm: FakeSsm) -> AthleteStore:
    return AthleteStore(ssm)  # type: ignore[arg-type]


@pytest.fixture
def wahoo() -> FakeWahoo:
    wahoo = FakeWahoo()
    wahoo.passwords[SAM] = SAM_PASSWORD
    return wahoo


@asynccontextmanager
async def serve(
    wahoo: FakeWahoo, store: AthleteStore, settings: RemoteSettings | None = None
) -> AsyncGenerator[Server]:
    app = create_remote_app(
        settings or make_settings(),
        verify_login=wahoo.verify_login,
        clients=UserClients(wahoo.new_client, athletes=store),  # type: ignore[arg-type]
        athletes=store,
    )
    async with (
        app.lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC_URL) as http,
    ):
        yield Server(http, wahoo)


def invite(coach: str = ALICE, name: str = "Sam", secret: str = SECRET) -> str:
    return query(invite_link(Sealer(secret), PUBLIC_URL, coach, name))["invite"]


async def share(
    server: Server, sealed: str, email: str = SAM, password: str = SAM_PASSWORD
) -> httpx.Response:
    return await server.http.post(
        "/share", data={"invite": sealed, "email": email, "password": password}
    )


async def token(server: Server, email: str) -> str:
    _, tokens = await server.connect(email)
    return tokens["access_token"]


async def result(server: Server, access_token: str, name: str, **arguments: str) -> dict[str, Any]:
    response = await server.call_tool(access_token, name, arguments)
    assert response.status_code == 200, response.text
    return response.json()["result"]


class TestStore:
    def test_round_trip(self, store: AthleteStore, ssm: FakeSsm) -> None:
        athlete = Athlete(ALICE, "Sam", SAM, SAM_PASSWORD)
        store.save(athlete)

        assert store.of(ALICE) == [athlete]
        assert store.of(BOB) == []
        assert store.find(ALICE, " sAM ") == athlete
        assert set(ssm.types.values()) == {"SecureString"}
        # Under the path the function may write to, without personal data in the name
        (name,) = ssm.values
        assert name.startswith("/wahoo-systm-mcp/coaching/")
        assert "sam" not in name.lower()

        store.remove(athlete)
        assert store.everyone() == []

    def test_reads_every_page(self, store: AthleteStore) -> None:
        for number in range(23):
            store.save(Athlete(ALICE, f"Athlete {number}", SAM, "p"))
        assert len(store.of(ALICE)) == 23

    def test_password_is_not_in_the_repr(self) -> None:
        assert "secret" not in repr(Athlete(ALICE, "Sam", SAM, "secret"))


class TestInvite:
    @pytest.mark.parametrize("name", ["Sam", "Anne-Marie O'Neil", "José", "J. R. 2"])
    def test_names(self, name: str) -> None:
        assert clean_name(f" {name} ") == name

    @pytest.mark.parametrize("name", ["", "-Sam", "<b>", "a\u200bb", "x" * 41])
    def test_unusable_names(self, name: str) -> None:
        with pytest.raises(ValueError, match="Not a usable name"):
            clean_name(name)

    def test_expires(self) -> None:
        sealed = invite()
        assert open_invite(Sealer(SECRET), sealed) is not None
        with patch("wahoo_systm_mcp_lambda.oauth.time.time", return_value=4e9 + INVITE_TTL):
            assert open_invite(Sealer(SECRET), sealed) is None


class TestSharePage:
    async def test_shows_what_is_shared(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            response = await server.http.get("/share", params={"invite": invite(name="O'Neil")})

        assert response.status_code == 200
        assert "O&#x27;Neil" in response.text
        assert ALICE in response.text
        assert "stores your password" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert "form-action 'self';" in response.headers["content-security-policy"]
        assert store.everyone() == []

    async def test_share(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            response = await share(server, invite(), email=" Sam@Example.com ")

        assert response.status_code == 200
        assert SAM_PASSWORD not in response.text
        assert store.of(ALICE) == [Athlete(ALICE, "Sam", SAM, SAM_PASSWORD)]

    @pytest.mark.parametrize(
        "sealed", ["", "garbage", invite(secret="x" * 32), invite(coach="gone@example.com")]
    )
    async def test_invalid_invitation(
        self, wahoo: FakeWahoo, store: AthleteStore, sealed: str
    ) -> None:
        async with serve(wahoo, store) as server:
            assert (await share(server, sealed)).status_code == 400
            assert (await server.http.get("/share")).status_code == 400
        assert store.everyone() == []

    async def test_wrong_passwords_are_limited(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            for _ in range(MAX_FAILED_LOGINS):
                assert (await share(server, invite(), password="wrong")).status_code == 401
            assert (await share(server, invite())).status_code == 429
        assert store.everyone() == []

    async def test_missing_password(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            assert (await share(server, invite(), password="")).status_code == 400

    async def test_not_the_coachs_own_account(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            response = await share(server, invite(), ALICE, PASSWORDS[ALICE])
        assert response.status_code == 400
        assert store.everyone() == []

    async def test_second_use_updates_only_the_same_account(
        self, wahoo: FakeWahoo, store: AthleteStore
    ) -> None:
        async with serve(wahoo, store) as server:
            await share(server, invite())
            assert (await share(server, invite(), BOB, PASSWORDS[BOB])).status_code == 409
            wahoo.passwords[SAM] = "changed"
            assert (await share(server, invite(), password="changed")).status_code == 200
        assert store.of(ALICE) == [Athlete(ALICE, "Sam", SAM, "changed")]

    async def test_not_served_without_a_store(self, wahoo: FakeWahoo) -> None:
        app = create_remote_app(make_settings(), verify_login=wahoo.verify_login)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
            assert (await http.get("/share", params={"invite": invite()})).status_code == 404


class TestCoachTools:
    async def test_every_account_tool_has_a_coach_version(
        self, wahoo: FakeWahoo, store: AthleteStore
    ) -> None:
        async with serve(wahoo, store) as server:
            headers = {**MCP_HEADERS, "Authorization": f"Bearer {await token(server, ALICE)}"}
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            response = await server.http.post("/mcp", json=body, headers=headers)

        tools = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
        own = {tool.name for tool in await mcp.list_tools()}
        # The library is the same for everyone. A new core tool fails here until it's placed.
        library = {"get_workouts", "get_cycling_workouts", "get_workout_details"}
        assert set(tools) == own | {f"coach_{name}" for name in own - library} | {
            "coach_list_athletes"
        }
        schema = tools["coach_get_calendar"]["inputSchema"]
        assert set(schema["required"]) == {"athlete", "start_date", "end_date"}
        assert "athlete" not in tools["get_calendar"]["inputSchema"]["properties"]

    async def test_acts_on_the_athletes_account(
        self, wahoo: FakeWahoo, store: AthleteStore
    ) -> None:
        async with serve(wahoo, store) as server:
            alice = await token(server, ALICE)
            assert (await result(server, alice, "coach_list_athletes"))["structuredContent"] == {
                "result": []
            }
            await share(server, invite())

            listed = await result(server, alice, "coach_list_athletes")
            coached = await result(server, alice, "coach_get_calendar", athlete="sam", **WEEK)
            own = await result(server, alice, "get_calendar", **WEEK)
            await result(server, alice, "coach_get_calendar", athlete="Sam", **WEEK)

        assert listed["structuredContent"] == {"result": ["Sam"]}
        assert f"plan of {SAM}" in json.dumps(coached)
        assert f"plan of {ALICE}" in json.dumps(own)
        assert SAM not in json.dumps(own)
        assert [(c.email, c.logins) for c in wahoo.clients] == [(SAM, 1), (ALICE, 1)]

    async def test_only_for_their_own_coach(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            await share(server, invite())
            bob = await token(server, BOB)
            listed = await result(server, bob, "coach_list_athletes")
            called = await result(server, bob, "coach_get_calendar", athlete="Sam", **WEEK)

        assert listed["structuredContent"] == {"result": []}
        assert called["isError"]
        assert "You coach: nobody yet" in called["content"][0]["text"]
        assert wahoo.clients == []

    async def test_removal_takes_effect_at_once(
        self, wahoo: FakeWahoo, store: AthleteStore
    ) -> None:
        async with serve(wahoo, store) as server:
            alice = await token(server, ALICE)
            await share(server, invite())
            await result(server, alice, "coach_get_calendar", athlete="Sam", **WEEK)
            store.remove(store.of(ALICE)[0])
            called = await result(server, alice, "coach_get_calendar", athlete="Sam", **WEEK)
        assert called["isError"]

    async def test_changed_password(self, wahoo: FakeWahoo, store: AthleteStore) -> None:
        async with serve(wahoo, store) as server:
            alice = await token(server, ALICE)
            await share(server, invite())
            wahoo.passwords[SAM] = "changed"
            called = await result(server, alice, "coach_get_calendar", athlete="Sam", **WEEK)
        assert called["isError"]
        assert "Send Sam a new invitation link" in called["content"][0]["text"]

    async def test_refused_sign_in_keeps_the_invitation(
        self, wahoo: FakeWahoo, store: AthleteStore
    ) -> None:
        async with serve(wahoo, store) as server:
            alice = await token(server, ALICE)
            await share(server, invite())
            wahoo.refusal = "Too many requests"
            called = await result(server, alice, "coach_get_calendar", athlete="Sam", **WEEK)
        assert called["isError"]
        text = called["content"][0]["text"]
        assert "Too many requests" in text
        assert "Try again in a few minutes" in text
        assert "invitation" not in text


class TestAdminCommands:
    @pytest.fixture
    def output(self) -> list[str]:
        return []

    @pytest.fixture
    def cli(self, ssm: FakeSsm, output: list[str]) -> Admin:
        cli = Admin(ssm, FakeLambda(), out=output.append)  # type: ignore[arg-type]
        cli.allow([ALICE])
        ssm.values["/wahoo-systm-mcp/PUBLIC_URL"] = f"{PUBLIC_URL}/"
        output.clear()
        return cli

    def test_invite(self, cli: Admin, ssm: FakeSsm, output: list[str]) -> None:
        cli.invite("Sam")

        assert output[0] == "Send this link to Sam. It works for 7 days:"
        assert output[1].startswith(f"{PUBLIC_URL}/share?invite=")
        sealer = Sealer(ssm.values["/wahoo-systm-mcp/SIGNING_SECRET"])
        opened = open_invite(sealer, query(output[1])["invite"])
        assert opened is not None
        assert (opened.coach, opened.name) == (ALICE, "Sam")

    def test_invite_needs_a_known_coach(self, cli: Admin) -> None:
        with pytest.raises(SettingsError, match="isn't on the allowlist"):
            cli.invite("Sam", BOB)
        cli.allow([BOB])
        with pytest.raises(SettingsError, match="--coach"):
            cli.invite("Sam")
        cli.invite("Sam", " Bob@Example.com")

    def test_invite_before_deploying(self, cli: Admin, ssm: FakeSsm) -> None:
        del ssm.values["/wahoo-systm-mcp/PUBLIC_URL"]
        with pytest.raises(SettingsError, match="Deploy the server first"):
            cli.invite("Sam")

    def test_athletes_and_remove(self, cli: Admin, store: AthleteStore, output: list[str]) -> None:
        cli.athletes()
        store.save(Athlete(ALICE, "Sam", SAM, SAM_PASSWORD))
        cli.athletes()
        cli.remove_athlete("sam")
        with pytest.raises(SettingsError, match="doesn't coach anyone called sam"):
            cli.remove_athlete("sam")

        assert output == [
            "No athletes yet. Invite one with: invite <name>",
            f"{ALICE} coaches Sam ({SAM})",
            f"Deleted Sam's account: {ALICE} can no longer coach them here.",
        ]
        assert store.everyone() == []

    def test_deny_points_out_stored_accounts(
        self, cli: Admin, store: AthleteStore, output: list[str]
    ) -> None:
        store.save(Athlete(ALICE, "Sam", SAM, SAM_PASSWORD))
        cli.deny([ALICE])
        assert output[-1].endswith(f'remove-athlete "Sam" --coach {ALICE}')
        cli.remove_athlete("Sam", ALICE)
        assert store.everyone() == []

    @pytest.mark.parametrize("command", [["invite"], ["invite", "Sam", "Smith"]])
    def test_needs_one_name(self, command: list[str]) -> None:
        with pytest.raises(SystemExit):
            admin.main(command)
