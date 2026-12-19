"""Find which coins a headline is about, using only regexes.

Rules (kept conservative to avoid false positives, which would wrongly block trades):
  * "$SOL" always matches.
  * The bare ticker matches only in UPPERCASE ("SOL", not "sol") and only if it is not a
    common word/acronym (ONE, GAS, AI, SEC, ...).
  * The project name matches case-insensitively ("Solana"), except names that are also
    ordinary English words ("Near", "Optimism", "Stellar", ...). Those need a context
    word next to them ("Near Protocol", "Optimism network", "Stellar (XLM)").
"""
from __future__ import annotations

import re

# Extra names people use in headlines.
ALIASES: dict[str, list[str]] = {
    "BTC": ["Bitcoin"],
    "ETH": ["Ethereum", "Ether"],
    "XRP": ["Ripple", "XRP Ledger"],
    "BNB": ["BNB Chain", "BSC"],
    "DOGE": ["Dogecoin"],
    "ADA": ["Cardano"],
    "AVAX": ["Avalanche"],
    "DOT": ["Polkadot"],
    "POL": ["Polygon"],
    "TON": ["Toncoin"],
    "TRX": ["Tron"],
    "LINK": ["Chainlink"],
    "LTC": ["Litecoin"],
    "BCH": ["Bitcoin Cash"],
    "ATOM": ["Cosmos Hub"],
    "UNI": ["Uniswap"],
    "ARB": ["Arbitrum"],
    "SHIB": ["Shiba Inu"],
    "XLM": ["Stellar"],
    "HBAR": ["Hedera"],
    "FIL": ["Filecoin"],
    "INJ": ["Injective"],
    "WLD": ["Worldcoin", "World Network"],
}

# Tickers that are ordinary words/acronyms; they only match as "$TICKER".
AMBIGUOUS_TICKERS = {
    "A", "AI", "ALL", "ANY", "API", "APR", "APY", "ARE", "ART", "ATH", "BAD", "BIG", "BOT", "BUY",
    "CAT", "CEO", "CEX", "CFO", "CPI", "CTO", "DAO", "DEX", "DOG", "EU", "ETF", "FED", "FOR", "FUN",
    "GAS", "GDP", "GET", "GO", "HOT", "IMF", "IPO", "IT", "KEY", "LOW", "ME", "MOVE", "NEW", "NFT",
    "NOT", "NOW", "OG", "OK", "ONE", "OUT", "PEOPLE", "PR", "RWA", "SAFE", "SEC", "SUN", "TAO",
    "THE", "TOP", "TV", "TVL", "UK", "UP", "US", "USA", "USD", "WIN", "ZK", "ID", "IQ", "MAGIC",
    "HIGH", "TRUMP", "JUP", "BANK", "BOND", "OPEN", "COOKIE", "EDGE", "HOOK", "LAYER", "SIGN",
}

# Names that are also normal English words -> need context.
AMBIGUOUS_NAMES = {
    "near", "optimism", "stellar", "cosmos", "render", "theta", "flow", "maker", "graph",
    "the graph", "jupiter", "sonic", "story", "avalanche", "gala", "immutable", "mantle",
    "movement", "dash", "harmony", "oasis", "curve", "compound", "convex", "sandbox",
    "the sandbox", "ronin", "world", "world network", "chain", "bitcoin cash abc", "ocean",
    "core", "frax", "safe", "space", "wormhole", "zero", "official trump",
}
CONTEXT = (
    r"(?:network|protocol|token|tokens|coin|price|foundation|labs|chain|blockchain|ecosystem|dao|"
    r"mainnet|testnet|holders|whales|etf|developers|team|wallet|bridge|validators|staking)"
)


def _word(term: str) -> str:
    return r"(?<![A-Za-z0-9$])" + re.escape(term) + r"(?![A-Za-z0-9])"


class CoinMatcher:
    def __init__(self, coins: dict[str, str]):
        """coins: {"SOL": "Solana", ...} - ticker -> CoinGecko name."""
        self.patterns: list[tuple[str, re.Pattern]] = []
        for sym, name in coins.items():
            sym = sym.upper()
            parts = [r"\$" + re.escape(sym) + r"(?![A-Za-z0-9])"]
            if len(sym) >= 2 and sym not in AMBIGUOUS_TICKERS:
                parts.append(_word(sym))
            names = {n for n in [name, *ALIASES.get(sym, [])] if n}
            for n in names:
                n = n.strip()
                if len(n) < 3:
                    continue
                if n.upper() == sym and (sym in AMBIGUOUS_TICKERS or len(sym) < 4):
                    continue  # e.g. "ONE"/"One": only the uppercase/$ ticker rules apply
                if n.lower() in AMBIGUOUS_NAMES:
                    parts.append(
                        "(?i:" + _word(n) + r"\s+" + CONTEXT + r"\b)"
                        + "|(?i:" + _word(n) + r")\s*\(\s*\$?" + re.escape(sym) + r"\s*\)"
                    )
                else:
                    parts.append("(?i:" + _word(n) + ")")
            self.patterns.append((sym, re.compile("|".join(parts))))

    def match(self, text: str) -> set[str]:
        found = {sym for sym, rx in self.patterns if rx.search(text)}
        # "Bitcoin Cash" also matches "Bitcoin"; drop BTC if the only BTC hit was inside it.
        if "BTC" in found and "BCH" in found:
            stripped = re.sub(r"(?i)bitcoin cash", "", text)
            if not any(rx.search(stripped) for sym, rx in self.patterns if sym == "BTC"):
                found.discard("BTC")
        return found
