"""ASGI entry point.

Telemetry is configured before Django builds its middleware chain, because
OpenTelemetry's Django instrumentation inserts its own middleware. The lifespan
loads the rule engine before Django answers requests and runs the MCP server's
session manager alongside it.
"""

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "iki_server.settings")

from django.conf import settings
from django.core.asgi import get_asgi_application

from iki_server.observability.telemetry import configure_telemetry

configure_telemetry(service_version=settings.IKI_VERSION, environment=settings.IKI_ENVIRONMENT)

import asyncio  # noqa: E402
import contextvars  # noqa: E402
from contextlib import AsyncExitStack  # noqa: E402
from typing import Any  # noqa: E402

_django = get_asgi_application()


async def _lifespan(receive: Any, send: Any) -> None:  # noqa: ANN401 - ASGI callables
    from iki_server.mcp import runtime
    from iki_spec import wasm

    async with AsyncExitStack() as stack:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    # A portable install can spend seconds compiling the shared module.
                    wasm.preload()
                    await stack.enter_async_context(runtime.running())
                except Exception as exc:
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await stack.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return


async def application(scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401
    """Each request starts from an empty context, whatever started its task.

    uvicorn starts a request that came on a connection while the one before it was still
    answering (a browser sends its next request once it has the whole of the last answer)
    from inside that one's last send, so its task begins with the earlier request's
    context. Django keeps a request's database connection in the thread its
    ThreadSensitiveContext names, and the outermost context is the one that counts: the
    later request did its database work in the earlier one's thread, then, with that
    thread gone once the earlier request ended, closed its connections in a thread of its
    own. Its connection stayed out of the pool for good.
    """
    if scope["type"] == "lifespan":
        await _lifespan(receive, send)
    else:
        # Awaiting the task passes a cancellation on to it.
        await asyncio.get_running_loop().create_task(
            _django(scope, receive, send), context=contextvars.Context()
        )
