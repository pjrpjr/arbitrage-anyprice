#!/usr/bin/env python3
"""CLI entrypoint for launching the read-only Arbitrage-AnyPrice FastAPI terminal."""

from arbitrage_anyprice.server.app import main_cli

if __name__ == "__main__":
    main_cli()
