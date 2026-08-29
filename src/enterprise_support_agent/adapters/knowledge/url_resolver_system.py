"""Production `Resolver` (TASK-0014, `docs/specs/phase2-contracts.md`
§14.1, ADR 0040): the system resolver, and one of exactly two modules
under `src/` permitted to speak to the network at all — pinned by
`tests/invariants/test_outbound_fetch_single_egress.py`.

Deliberately dumb: it resolves and returns EVERY answer, unfiltered. All
judgement lives in `knowledge/url/address_policy.py`, which
`SafeHttpFetcher` applies to the whole tuple before any of it reaches a
socket. A resolver that quietly dropped the forbidden answers would defeat
§14.2's any-forbidden-rejects rule — a host that resolves to one public
and one loopback address must be REFUSED, not silently narrowed to the
public one, because an attacker controlling the DNS response would
otherwise decide per connection which answer the socket reaches.

Not imported by `api/main.py`/`create_app()`; constructed by
`safe_http_fetcher_for` (`safe_http_fetcher.py`)."""
from __future__ import annotations

import asyncio
import socket

__all__ = ["SystemResolver"]


class SystemResolver:
    """`Resolver` (`ports/url_fetch.py`) over the running loop's
    `getaddrinfo`, which performs the lookup in the default executor
    rather than blocking the event loop."""

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        """Every address `host` resolves to, as literals, order preserved
        and duplicates collapsed (`getaddrinfo` reports one entry per
        socket type, so the same address commonly appears more than once).
        Both address families are asked for: an IPv6 answer that resolves
        to `::1` must reach the address policy, not be invisible to it.

        Raises `OSError` (`socket.gaierror`) when the name does not
        resolve — the fetcher maps that to `FetchRefused(kind=
        "transport")`. It never returns a partial answer."""
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(str(info[4][0]) for info in infos))
