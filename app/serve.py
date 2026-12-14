"""Run both listeners in one process, sharing a single application lifespan."""

import asyncio
import ipaddress
import os
import signal

import uvicorn

from app.main import app, internal
from app.transport import configure_logging


def public_config(application):
    peers = [item.strip() for item in os.getenv("LIBRARIAN_TRUSTED_PROXIES", "").split(",") if item.strip()]
    for peer in peers:
        try:
            ipaddress.ip_network(peer)
        except ValueError as exc:
            raise ValueError("LIBRARIAN_TRUSTED_PROXIES expects comma-separated IP addresses or CIDR networks") from exc
    return uvicorn.Config(application, host="0.0.0.0", port=8000, access_log=False,
                          log_config=None, proxy_headers=bool(peers), forwarded_allow_ips=peers)


async def serve():
    configure_logging()
    public = uvicorn.Server(public_config(app))
    private = uvicorn.Server(uvicorn.Config(internal, host="0.0.0.0", port=8001, access_log=False,
                                         log_config=None, lifespan="off", proxy_headers=False))
    # Install one handler for both sockets. Server.serve() normally captures
    # signals independently, which makes nested servers race during shutdown.
    from contextlib import nullcontext
    for server in (public, private):
        server.capture_signals = nullcontext

    def stop(*_):
        public.should_exit = private.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    running = [asyncio.create_task(server.serve()) for server in (public, private)]
    try:
        await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop()
        await asyncio.gather(*running)


if __name__ == "__main__":
    asyncio.run(serve())
