"""Connects a QuiltClient to fake services, without logging in."""

from __future__ import annotations

from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from quilt_hp.client import QuiltClient, _Connection


def connect(client: QuiltClient, **services: Any) -> None:
    """Give ``client`` these services (by ``_Connection`` field), and mocks for the others.

    On a client that is already connected, only the given ones are replaced.
    """
    if client._connection is None:
        client._connection = _Connection(**{f.name: MagicMock() for f in fields(_Connection)})
        client._connection.channel.close = AsyncMock()  # type: ignore[method-assign]
    for name, service in services.items():
        setattr(client._connection, name, service)
