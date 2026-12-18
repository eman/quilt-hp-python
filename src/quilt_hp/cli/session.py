"""The account, client and error handling that every CLI command shares."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Annotated, Any

import typer
from rich.markup import escape

from quilt_hp.cli.output import console
from quilt_hp.cli.settings import SettingsStore
from quilt_hp.cli.store import FileStore
from quilt_hp.client import QuiltClient
from quilt_hp.exceptions import QuiltAuthError, QuiltError
from quilt_hp.models.system import SystemSnapshot

store = FileStore()
settings = SettingsStore()

EmailOption = Annotated[str | None, typer.Option(envvar="QUILT_EMAIL", help="Quilt account email")]
HomeOption = Annotated[str | None, typer.Option(help="Specific home name to connect to")]


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a command's coroutine; a Quilt error is printed and exits with status 1."""
    try:
        return asyncio.run(coro)
    except QuiltAuthError as exc:
        console.print(f"[red]Authentication failed: {escape(str(exc))}[/red]")
    except QuiltError as exc:
        console.print(f"[red]Error: {escape(str(exc))}[/red]")
    raise typer.Exit(1)


def new_client(email: str, home: str | None) -> QuiltClient:
    """A client that uses the CLI's saved tokens; not logged in yet."""
    return QuiltClient(email, home=home, token_store=store)


@asynccontextmanager
async def logged_in_client(email: str, home: str | None) -> AsyncIterator[QuiltClient]:
    async with new_client(email, home) as client:
        await client.login()
        yield client


@asynccontextmanager
async def client_snapshot(
    email: str, home: str | None
) -> AsyncIterator[tuple[QuiltClient, SystemSnapshot]]:
    async with logged_in_client(email, home) as client:
        snapshot = await client.get_snapshot()
        settings.remember_account(email, home)
        yield client, snapshot


def resolve(email: str | None, home: str | None) -> tuple[str, str | None]:
    """Return (email, home) from args, saved settings, or token cache.

    Nothing is saved here: ``SettingsStore.remember_account`` does that once they have worked,
    so a mistyped one isn't used by later commands.
    Exits with an error message if email is unavailable.
    """
    saved = settings.load()
    resolved_email = email or saved.email
    # The saved home belongs to the saved account: don't carry it over to another one.
    switching = bool(email and saved.email and email != saved.email)
    resolved_home = home or (None if switching else saved.home)

    # Fall back to token cache: if exactly one account has tokens, use it.
    if not resolved_email:
        cached = store.list_emails()
        if len(cached) == 1:
            resolved_email = cached[0]

    if not resolved_email:
        console.print(
            "[red]Error:[/red] --email is required on first use.\n"
            "It will be saved automatically and is optional on subsequent runs."
        )
        raise typer.Exit(1)

    return resolved_email, resolved_home
