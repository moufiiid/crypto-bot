"""Plain-Python keyword scoring of headlines. No AI, no network, fully deterministic.

Each rule: (regex, weight, category, severe). "severe" categories are the ones that
make the bot SELL an open position (hack, exploit, delisting, insolvency, enforcement).
Weights are summed per headline, then modifiers (denials, speculation, resolved legal
cases) are applied, and the result is clipped to [-10, +10].
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

I = re.IGNORECASE

# (pattern, weight, category, severe, flags)
RULES: list[tuple[str, float, str, bool, int]] = [
    # ---------------- severe negatives (block + exit) ----------------
    (r"\bhack(?:ed|s|er|ers|ing)?\b", -7, "hack", True, I),
    (r"\bexploit(?:ed|s|er)?\b", -7, "exploit", True, I),
    (r"\b(?:drained|stolen|theft|heist)\b", -6, "hack", True, I),
    (r"\bdelist(?:s|ed|ing)?\b", -8, "delist", True, I),
    (r"\b(?:insolven\w*|bankrupt\w*|chapter 11|liquidation proceedings)\b", -8, "insolvency", True, I),
    (
        r"\b(?:halt\w*|suspend\w*|paus\w*|freez\w*|froze|frozen|blocks?|blocked|blocking)\b.{0,30}\bwithdrawals?\b",
        -7, "withdrawals", True, I,
    ),
    (r"\brug ?pull\w*\b|\bexit scam\b|\bponzi\b", -8, "rugpull", True, I),
    (r"\bde-?peg\w*\b", -6, "depeg", True, I),
    (
        r"\bSEC\b.{0,40}\b(?:sues|sued|suing|charges|charged|lawsuit|complaint|enforcement action)\b",
        -7, "enforcement", True, 0,
    ),
    (r"\b(?:lawsuit|sued|sues|suing|class[- ]action|indict\w*|charged with|arrest\w*)\b", -6, "lawsuit", True, I),
    # ---------------- strong negatives (block new buys) ----------------
    (r"\bSEC\b", -3, "regulator", False, 0),  # case-sensitive: the regulator, not "sec"
    (r"\b(?:CFTC|DOJ|FBI|Department of Justice)\b", -2, "regulator", False, 0),
    (r"\b(?:fraud\w*|scam\w*|money laundering|sanction\w*)\b", -5, "fraud", False, I),
    (r"\b(?:investigat\w*|probe[sd]?|subpoena\w*|wells notice)\b", -4, "investigation", False, I),
    (r"\b(?:vulnerabilit\w*|attack\w*|backdoor|compromis\w*|phishing)\b", -4, "security", False, I),
    (r"\b(?:outage|network halt\w*|chain halt\w*|halts? (?:block production|the network|trading)|downtime)\b",
     -5, "outage", False, I),
    (r"\bmonitoring tag\b", -4, "monitoring_tag", False, I),
    (r"\b(?:token )?unlock(?:s|ed|ing)?\b", -3, "unlock", False, I),
    (r"\b(?:whales?|team|insiders?|foundation)\b.{0,25}\b(?:dump\w*|sell\w*|sold|offload\w*)\b", -3, "selling", False, I),
    (r"\b(?:plunge\w*|crash\w*|tumble\w*|sell-?off|nosedive\w*|slump\w*|bloodbath)\b", -2, "price_down", False, I),
    (r"\bETFs?\b.{0,40}\boutflows?\b|\boutflows?\b.{0,40}\bETFs?\b", -1.5, "flows", False, I),
    (r"\bexchange inflows?\b", -1.5, "flows", False, I),
    # ---------------- positives (can strengthen a buy) ----------------
    (r"\b(?:will list|to list|lists|listed on|listing on|launches on|now available on|adds support for)\b",
     3, "listing", False, I),
    (r"\b(?:Binance|Coinbase|Upbit|Robinhood|Kraken|OKX)\b.{0,30}\b(?:list\w*|adds?)\b", 2, "listing", False, 0),
    (r"\bETFs?\b.{0,40}\b(?:approv\w+|launch\w*|inflows?|debut\w*|green ?light\w*)\b", 4, "etf", False, I),
    (r"\b(?:approv(?:es|ed|al)|green ?light\w*)\b", 2, "approval", False, I),
    (r"\b(?:partner\w*|integrat\w*|collaborat\w*|teams up)\b", 2, "partnership", False, I),
    (r"\b(?:mainnet|upgrade|hard ?fork|launch\w*)\b", 1.5, "upgrade", False, I),
    (r"\b(?:buybacks?|buy back|token burn|burns?)\b", 2, "buyback", False, I),
    (r"\b(?:raises?|funding round|invest\w*|backed by)\b", 1, "funding", False, I),
    (r"\b(?:adopt\w*|treasury|strategic reserve|accumulat\w*)\b", 2, "adoption", False, I),
    (r"\b(?:all-time high|record high|ATH|surge\w*|soar\w*|rall(?:y|ies|ied)|jump\w*|breaks? out)\b", 1.5, "price_up", False, I),
    (r"\b(?:ETFs?|funds?)\b.{0,40}\binflows?\b|\binflows?\b.{0,40}\b(?:ETFs?|funds?)\b", 1.5, "flows", False, I),
    (r"\b(?:rebound\w*|bounce\w*)\b", 1, "price_up", False, I),
]

COMPILED = [(re.compile(p, f), w, c, s) for p, w, c, s, f in RULES]

# Modifiers
DENIAL = re.compile(r"\b(?:denies|denied|deny|false|fake|hoax|rumou?rs?|debunk\w*|not hacked|no evidence)\b", I)
SPECULATIVE = re.compile(r"\b(?:could|might|may|possible|potential\w*|warns?|fears?|risk of)\b", I)
LEGAL_RESOLVED = re.compile(
    r"\b(?:dismiss\w*|drops? (?:the )?(?:case|lawsuit|charges|probe)|wins? (?:the )?(?:case|lawsuit)|"
    r"settle\w*|ends? (?:the )?(?:probe|investigation|case)|closes? (?:the )?(?:probe|investigation)|"
    r"acquitt\w*|overturn\w*)\b",
    I,
)
FUNDS_RECOVERED = re.compile(r"\b(?:recover\w*|returns? (?:the )?(?:stolen )?funds|refund\w*|reimburs\w*|bounty)\b", I)
LEGAL_CATEGORIES = {"enforcement", "lawsuit", "regulator", "investigation", "fraud"}
HACK_CATEGORIES = {"hack", "exploit"}
SEVERE_CATEGORIES = {"hack", "exploit", "delist", "insolvency", "withdrawals", "rugpull", "depeg", "enforcement", "lawsuit"}
EXCHANGE_RISK_CATEGORIES = {"hack", "exploit", "insolvency", "withdrawals"}
BINANCE = re.compile(r"\bBinance\b")


@dataclass
class HeadlineScore:
    score: float
    categories: list[str] = field(default_factory=list)
    severe: bool = False
    exchange_risk: bool = False  # bad news about Binance itself -> pause all buys


def score_headline(title: str) -> HeadlineScore:
    text = " ".join(title.split())
    weights: dict[str, float] = {}
    severe_cats: set[str] = set()
    for rx, weight, cat, severe in COMPILED:
        if rx.search(text):
            # Within one category keep the strongest rule, don't double count
            # ("hacked" + "stolen" are the same event).
            if cat not in weights or abs(weight) > abs(weights[cat]):
                weights[cat] = weight
            if severe:
                severe_cats.add(cat)

    if LEGAL_RESOLVED.search(text):
        # "SEC drops lawsuit against X" is good news, not bad news.
        for cat in list(weights):
            if cat in LEGAL_CATEGORIES:
                del weights[cat]
                severe_cats.discard(cat)
        weights["legal_win"] = 4.0

    neg = sum(w for w in weights.values() if w < 0)
    pos = sum(w for w in weights.values() if w > 0)

    if DENIAL.search(text):
        neg *= 0.3
        severe_cats.clear()
    if FUNDS_RECOVERED.search(text) and severe_cats & HACK_CATEGORIES:
        neg *= 0.5
    if SPECULATIVE.search(text) or text.rstrip().endswith("?"):
        neg *= 0.6
        pos *= 0.6

    score = max(-10.0, min(10.0, neg + pos))
    severe = bool(severe_cats) and score < 0
    exchange_risk = bool(BINANCE.search(text)) and bool(severe_cats & EXCHANGE_RISK_CATEGORIES) and score <= -5
    return HeadlineScore(round(score, 2), sorted(weights), severe, exchange_risk)
