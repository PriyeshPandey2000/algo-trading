"""TejHQ (Hugging Face `tejhq/indian-markets`) adapter: bulk parquet, no API calls.

Data terms (https://tejhq.dev/data-terms, 2026-11-26): personal research/backtesting/paper use is free; raw data must NOT be
redistributed or published; TejHQ holds no exchange licence and gives no warranty. Downloaded data lives in git-ignored
`data/vendor/` and must never be committed.
"""

from india_algo.vendors.tejhq.actions import ConvertedActions, to_corporate_actions
from india_algo.vendors.tejhq.dataset import TejhqDataset, split_fyers_symbol, to_fyers_symbol
from india_algo.vendors.tejhq.provider import TejhqHistoricalProvider

__all__ = [
    "ConvertedActions",
    "TejhqDataset",
    "TejhqHistoricalProvider",
    "split_fyers_symbol",
    "to_corporate_actions",
    "to_fyers_symbol",
]
