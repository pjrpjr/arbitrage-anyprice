"""Central configuration for Arbitrage-AnyPrice (read-only public market feeds)."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel, Field


def _default_project_root() -> Path:
    # src/arbitrage_anyprice/config.py -> project root is two levels up from src
    return Path(__file__).resolve().parents[2]


class AppConfig(BaseModel):
    project_root: Path = Field(default_factory=_default_project_root)
    db_path: Path | None = None
    http_timeout_seconds: float = 65.0
    http_user_agent: str = "Arbitrage-AnyPrice/0.1.0 (Read-Only Quantitative Market Research)"
    default_notional_usd: float = 500.0
    default_orderbook_max_age_seconds: int = 300
    default_risk_free_rate_annual: float = 0.0433  # Fallback only if FRED temporarily unreachable
    polymarket_max_pages: int = 5
    polymarket_page_size: int = 100
    polymarket_orderbook_limit: int = 15
    kalshi_max_pages: int = 3
    kalshi_page_size: int = 200
    kalshi_orderbook_limit: int = 15
    manifold_limit: int = 200
    metaculus_limit: int = 15
    vastai_limit: int = 400
    rdap_domains_sample: list[str] = Field(
        default_factory=lambda: ["polymarket.com", "kalshi.com", "vast.ai"]
    )
    server_host: str = "127.0.0.1"
    server_port: int = 8787

    def resolved_db_path(self) -> Path:
        if self.db_path is not None:
            return self.db_path
        env_path = os.environ.get("ANYPRICE_DB_PATH")
        if env_path:
            return Path(env_path)
        return self.project_root / "data" / "ledger.sqlite3"
