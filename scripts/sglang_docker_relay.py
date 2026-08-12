#!/usr/bin/env python3
"""Expose a loopback-only SGLang server to containers on Docker's bridge."""

from __future__ import annotations

import argparse
import asyncio


async def copy_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while data := await reader.read(1024 * 1024):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except ConnectionError:
            pass


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", required=True)
    parser.add_argument("--listen-port", type=int, default=18000)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=8000)
    args = parser.parse_args()

    async def forward(
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        try:
            server_reader, server_writer = await asyncio.open_connection(
                args.target_host, args.target_port
            )
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(
            copy_stream(client_reader, server_writer),
            copy_stream(server_reader, client_writer),
        )

    server = await asyncio.start_server(
        forward, args.listen_host, args.listen_port
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
