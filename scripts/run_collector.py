#!/usr/bin/env python3
"""CLI entrypoint for running live Arbitrage-AnyPrice snapshot collection."""

from arbitrage_anyprice.engine.pipeline import main_cli

if __name__ == "__main__":
    main_cli()
