"""Configuration.

Secrets come from the environment (or a ``.env`` file), never hardcoded.
The ranking model name selects the provider (see :mod:`news_agent.llm.providers`):

    deepseek-*                 -> DeepSeek   (OpenAI-compatible)
    gpt-* / o1-* / openai:*    -> OpenAI     (OpenAI-compatible)
    claude-*                   -> Anthropic  (Messages API)
    gemini-* / anything else   -> Gemini     (google-genai SDK)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Repo root = D:\Quant\News_agent (parent of this package).
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Populate os.environ from a ``.env`` file if one exists.

    Looks in the CWD and the project root. Real environment variables always
    win (we only set defaults). Zero-dependency, so no python-dotenv needed.
    """
    seen: set[Path] = set()
    for candidate in (Path.cwd() / ".env", PROJECT_ROOT / ".env"):
        if candidate in seen or not candidate.is_file():
            continue
        seen.add(candidate)
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


# --- Tune these two to your interests ----------------------------------------
INTEREST_PROFILE = """\
The reader is an active US-markets participant trading equities & ETFs, FX, and
options on those underlyings. Surface material, market-moving news across:
- US mega-cap technology & semiconductors (earnings, guidance, ratings, product,
  supply chain, M&A, regulation).
- Broad-market & index context: S&P 500 (SPY), Nasdaq-100 (QQQ), Dow (DIA).
- Macro & policy that moves US markets: Federal Reserve rate decisions, CPI/
  inflation, nonfarm payrolls / jobs data, GDP, and Treasury yields.
- FX drivers: the US dollar (DXY), EUR/USD, USD/JPY, GBP/USD, central-bank
  policy divergence, and geopolitical / war events that move currencies.
Low interest: celebrity, sports, lifestyle, and human-interest stories
unrelated to these markets."""

INTEREST_KEYWORDS = [
    # Equities / tech
    "nvidia", "nvda", "amd", "intel", "intc", "qualcomm", "qcom", "micron",
    "tsmc", "taiwan semiconductor", "asml", "microsoft", "msft", "alphabet",
    "google", "amazon", "apple", "aapl", "tesla", "tsla", "palantir", "pltr",
    "semiconductor", "chip", "chips", "foundry", "gpu", "artificial intelligence",
    "data center", "export control", "earnings", "guidance",
    # Indices / macro
    "s&p 500", "nasdaq", "dow jones", "federal reserve", "interest rate",
    "rate cut", "rate hike", "inflation", "cpi", "nonfarm", "payrolls", "jobs report",
    "treasury", "yield",
    # FX / geopolitics
    "dollar", "dxy", "eur/usd", "usd/jpy", "gbp/usd", "yen", "euro",
    "central bank", "ecb", "boj", "geopolitical", "sanctions", "war",
]


@dataclass
class Config:
    # --- LLM keys (multi-provider) -------------------------------------------
    gemini_api_key: str | None = field(
        default_factory=lambda: os.environ.get("GEMINI_API_KEY"))
    deepseek_api_key: str | None = field(
        default_factory=lambda: os.environ.get("DEEPSEEK_API_KEY"))
    openai_api_key: str | None = field(
        default_factory=lambda: os.environ.get("OPENAI_API_KEY"))
    anthropic_api_key: str | None = field(
        default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY"))

    # --- Market-data keys (W0.2 data/ adapter) -------------------------------
    finnhub_api_key: str | None = field(
        default_factory=lambda: os.environ.get("FINNHUB_API_KEY"))
    alpaca_api_key: str | None = field(
        default_factory=lambda: os.environ.get("ALPACA_API_KEY"))
    # ALPACA_SECRET_KEY preferred; ALPACA_API_SECRET kept for Trading_agent compat.
    alpaca_secret_key: str | None = field(
        default_factory=lambda: (os.environ.get("ALPACA_SECRET_KEY")
                                 or os.environ.get("ALPACA_API_SECRET")))

    # Ranking model. Provider inferred from the name. RANK_MODEL preferred;
    # GEMINI_MODEL kept for backward compat with the old news-agent .env.
    rank_model: str = field(
        default_factory=lambda: (os.environ.get("RANK_MODEL")
                                 or os.environ.get("GEMINI_MODEL")
                                 or "deepseek-v4-flash"))
    graph_model: str = field(default_factory=lambda: os.environ.get("GRAPH_MODEL", ""))

    # --- LLM ranking knobs ---------------------------------------------------
    rank_max_retries: int = 3          # retry transient 429/5xx before falling back
    rank_chunk_size: int = 60          # headlines per LLM scoring call
    rank_workers: int = 5              # concurrent scoring calls

    interest_profile: str = INTEREST_PROFILE
    interest_keywords: list[str] = field(
        default_factory=lambda: list(INTEREST_KEYWORDS))

    # --- Ingestion knobs -----------------------------------------------------
    per_feed_limit: int = 40           # max items pulled per feed
    fetch_workers: int = 8             # concurrent feed fetches
    dedupe_threshold: int = 85         # rapidfuzz token_set_ratio cutoff
    max_age_hours: float = 36.0        # drop anything older than this
    vendor_max_age_hours: dict = field(
        default_factory=lambda: {"The Economist": 336.0,
                                 "SemiAnalysis": 336.0,
                                 "The Big Picture": 120.0})

    # Google News link resolution
    resolve_gnews: bool = True
    gnews_workers: int = 8

    # Full-article body fetch (M0). Off by default (adds a request per story);
    # enable for richer LLM context / archival.
    fetch_articles: bool = False
    article_workers: int = 6
    article_max_chars: int = 20000     # truncate very long bodies

    # --- Paths ---------------------------------------------------------------
    output_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("NEWS_AGENT_OUTPUT",
                                                     str(PROJECT_ROOT / "output"))))
    db_path: Path | None = None        # defaults to output_dir/news_agent.db
    user_sources_path: Path | None = None  # defaults to output_dir/sources.json

    def __post_init__(self) -> None:
        if self.db_path is None:
            self.db_path = self.output_dir / "news_agent.db"
        if self.user_sources_path is None:
            self.user_sources_path = self.output_dir / "sources.json"

    @classmethod
    def load(cls) -> "Config":
        _load_dotenv()
        return cls()
