"""The browser container's only neighbour.

The browser sits on a Docker network with no route out.  This process is on
that network and on the normal one, and does two things:

* ``:3128`` — HTTP proxy for the browser.  It resolves names itself and connects
  only to public addresses, so a page can reach neither the home network, nor
  Tailscale, nor pebble's own services.
* ``:8000`` — passes the nodes' API calls on to the browser container, so the
  browser container never shares a network with them.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import socket
from urllib.parse import urlsplit

ALLOWED_PORTS = {80, 443}
MAX_HEAD = 64 * 1024
CONNECT_TIMEOUT = 15.0
IDLE_TIMEOUT = 300.0
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class RefusedError(Exception):
    """The destination is not allowed."""


def is_public(addr: str) -> bool:
    """True only for an address on the public internet."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # Addresses that carry an IPv4 address are judged by that one.
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(str(inner))
        if ip.teredo is not None:
            return False
    return ip.is_global and not ip.is_multicast


async def resolve(host: str, port: int) -> list[str]:
    """Public addresses of *host*.  One private address refuses the name."""
    if port not in ALLOWED_PORTS:
        raise RefusedError(f"port {port} is not allowed")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise OSError(f"cannot resolve {host}") from e
    addrs = list(dict.fromkeys(str(i[4][0]) for i in infos))
    if not addrs or not all(is_public(a) for a in addrs):
        raise RefusedError(f"{host} is not a public address")
    return addrs


async def dial(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect to the checked address, not to the name, so it cannot change."""
    error: Exception = OSError("no address")
    for addr in await resolve(host, port):
        try:
            return await asyncio.wait_for(asyncio.open_connection(addr, port), CONNECT_TIMEOUT)
        except (OSError, TimeoutError) as e:
            error = e
    raise OSError(f"cannot connect to {host}") from error


def split_host_port(target: str) -> tuple[str, int]:
    parts = urlsplit(f"//{target}")
    if not parts.hostname or parts.port is None:
        raise ValueError("bad CONNECT target")
    return parts.hostname, parts.port


def rewrite_plain(head: bytes) -> tuple[str, int, bytes]:
    """Turn a proxy request (``GET http://host/path``) into a direct one."""
    lines = head.split(b"\r\n")
    method, target, version = lines[0].decode("latin-1").split(" ")
    url = urlsplit(target)
    if url.scheme != "http" or not url.hostname:
        raise ValueError("bad request target")
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    drop = (b"proxy-", b"connection:", b"keep-alive:")
    kept = [ln for ln in lines[1:] if ln and not ln.lower().startswith(drop)]
    first = f"{method} {path} {version}".encode("latin-1")
    out = b"\r\n".join([first, *kept, b"Connection: close", b"", b""])
    return url.hostname, url.port or 80, out


async def _pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError, TimeoutError):
        while data := await asyncio.wait_for(src.read(65536), IDLE_TIMEOUT):
            dst.write(data)
            await dst.drain()
    with contextlib.suppress(OSError, RuntimeError):
        if dst.can_write_eof():
            dst.write_eof()


async def _join(
    r1: asyncio.StreamReader,
    w1: asyncio.StreamWriter,
    r2: asyncio.StreamReader,
    w2: asyncio.StreamWriter,
) -> None:
    try:
        await asyncio.gather(_pump(r1, w2), _pump(r2, w1))
    finally:
        w2.close()


async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def answer(status: str, text: str) -> None:
        body = text.encode()
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()

    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), CONNECT_TIMEOUT)
        if head.startswith(b"CONNECT "):
            host, port = split_host_port(head.split(b" ", 2)[1].decode("latin-1"))
            up_r, up_w = await dial(host, port)
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            host, port, head = rewrite_plain(head)
            up_r, up_w = await dial(host, port)
            up_w.write(head)
        await _join(reader, writer, up_r, up_w)
    except RefusedError as e:
        print(f"refused: {e}", flush=True)
        with contextlib.suppress(OSError):
            await answer("403 Forbidden", f"Blocked by pebble: {e}")
    except (ValueError, asyncio.LimitOverrunError):
        with contextlib.suppress(OSError):
            await answer("400 Bad Request", "Bad request")
    except (OSError, TimeoutError, asyncio.IncompleteReadError) as e:
        with contextlib.suppress(OSError):
            await answer("502 Bad Gateway", str(e) or "no answer")
    finally:
        writer.close()


async def api(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    host, _, port = os.environ.get("BROWSER_BACKEND", "browser:8000").partition(":")
    try:
        up_r, up_w = await asyncio.open_connection(host, int(port or 8000))
        await _join(reader, writer, up_r, up_w)
    except OSError:
        pass
    finally:
        writer.close()


async def main() -> None:
    servers = [
        await asyncio.start_server(proxy, "0.0.0.0", 3128, limit=MAX_HEAD),
        await asyncio.start_server(api, "0.0.0.0", 8000),
    ]
    print("gateway ready", flush=True)
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
