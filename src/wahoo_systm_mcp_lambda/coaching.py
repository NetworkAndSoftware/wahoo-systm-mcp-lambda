"""coach_ versions of the tools, which act on the account of an athlete the user coaches.

They are separate tools because Claude keeps permission settings per tool: allowing changes to
your own calendar then never allows changes to an athlete's.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated

from fastmcp.tools import Tool, ToolResult
from fastmcp.tools.tool_transform import forward_raw
from pydantic import Field
from wahoo_systm_mcp.server import (
    get_calendar,
    get_fitness_test_details,
    get_fitness_test_history,
    get_rider_profile,
    remove_workout,
    reschedule_workout,
    schedule_workout,
)

from wahoo_systm_mcp_lambda.clients import acting_for, signed_in_user

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastmcp import FastMCP

    from wahoo_systm_mcp_lambda.athletes import AthleteStore

INSTRUCTIONS = (
    "Tools act on the user's own Wahoo SYSTM account, except the coach_ tools, which do the same "
    "for athletes the user coaches (coach_list_athletes gives their names). For anything in an "
    "athlete's account, use the coach_ tools: they have their own permission settings. "
    "The workout library is the same for everyone, so it has no coach_ tools."
)

# Every tool that acts on an account
_ACCOUNT_TOOLS = (
    get_calendar,
    schedule_workout,
    reschedule_workout,
    remove_workout,
    get_rider_profile,
    get_fitness_test_history,
    get_fitness_test_details,
)


def register_coach_tools(server: FastMCP, athletes: AthleteStore) -> None:
    async def coach_list_athletes() -> list[str]:
        """List the names of the athletes you coach, which the other coach_ tools take."""
        shared = await asyncio.to_thread(athletes.of, signed_in_user().email)
        return [athlete.name for athlete in shared]

    server.tool(coach_list_athletes)
    for function in _ACCOUNT_TOOLS:
        server.add_tool(_coach_tool(function))
    server.instructions = INSTRUCTIONS


def _coach_tool(function: Callable[..., object]) -> Tool:
    own = Tool.from_function(function)

    async def for_athlete(
        athlete: Annotated[
            str, Field(description="Name of the athlete you coach, from coach_list_athletes")
        ],
        **arguments: object,
    ) -> ToolResult:
        with acting_for(athlete):
            return await forward_raw(**arguments)

    return Tool.from_tool(
        own,
        name=f"coach_{own.name}",
        description=(
            f"For an athlete you coach, not your own account (use {own.name} for that). "
            f"{own.description}"
        ),
        transform_fn=for_athlete,
    )
