import pytest

from intel.coins import CoinMatcher
from intel.keywords import score_headline

COINS = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "NEAR": "NEAR Protocol",
         "OP": "Optimism", "XRP": "XRP", "BCH": "Bitcoin Cash", "ONE": "Harmony", "AAVE": "Aave",
         "LINK": "Chainlink", "AVAX": "Avalanche"}


@pytest.mark.parametrize("title,severe,max_score", [
    ("Aave hacked: attacker drains $30M from lending pools", True, -6),
    ("Major DeFi protocol exploited for $12 million", True, -6),
    ("Binance will delist ABC on 2026-12-11", True, -6),
    ("SEC sues Ripple executives over XRP sales", True, -6),
    ("Class-action lawsuit filed against Solana Labs", True, -6),
    ("Exchange halts withdrawals amid liquidity crunch", True, -6),
])
def test_severe_negative(title, severe, max_score):
    s = score_headline(title)
    assert s.severe is severe
    assert s.score <= max_score


@pytest.mark.parametrize("title", [
    "Binance to list Foo token",
    "Spot ETH ETF approval sparks record inflows",
    "Chainlink partners with SWIFT on settlement pilot",
])
def test_positive(title):
    assert score_headline(title).score >= 2


def test_legal_win_is_positive():
    s = score_headline("SEC drops lawsuit against Ripple")
    assert s.score > 0 and not s.severe


def test_denial_dampens_and_unsevere():
    s = score_headline("Project denies being hacked, says funds are safe")
    assert not s.severe and s.score > -3


def test_speculation_dampens():
    assert score_headline("Bitcoin could crash, analyst warns").score > score_headline("Bitcoin crashes").score


def test_same_category_not_double_counted():
    # hacked + stolen + drained are one event
    assert score_headline("Hackers stole $5M; wallet drained").score >= -10


def test_exchange_risk_only_for_binance_itself():
    assert score_headline("Binance hacked, withdrawals suspended").exchange_risk
    assert not score_headline("Bybit hacked for $1.4B").exchange_risk
    assert not score_headline("Binance will delist XYZ").exchange_risk


def test_neutral():
    s = score_headline("Bitcoin hovers near $47K as traders await Fed")
    assert s.score == 0 and not s.severe


def test_blockchain_is_not_blocked_withdrawals():
    assert "withdrawals" not in score_headline("Blockchain analysis of exchange withdrawals").categories


# ---------------------------------------------------------------- coin matching
@pytest.fixture(scope="module")
def m():
    return CoinMatcher(COINS)


@pytest.mark.parametrize("title,expected", [
    ("Solana network halts block production", {"SOL"}),
    ("$SOL and $ETH rally", {"SOL", "ETH"}),
    ("Bitcoin near record high", {"BTC"}),  # 'near' the word must not match NEAR
    ("NEAR Protocol launches upgrade", {"NEAR"}),
    ("Near Protocol launches upgrade", {"NEAR"}),
    ("Optimism grows among traders", set()),  # English word, no context
    ("Optimism network suffers outage", {"OP"}),
    ("Bitcoin Cash hard fork scheduled", {"BCH"}),
    ("Bitcoin and Bitcoin Cash diverge", {"BTC", "BCH"}),
    ("XRP lawsuit update", {"XRP"}),
    ("one of the biggest days", set()),
    ("ONE token pumps", set()),  # ambiguous ticker needs $ONE
    ("$ONE token pumps", {"ONE"}),
    ("Aave exploited", {"AAVE"}),
    ("Avalanche of liquidations hits market", set()),
    ("Avalanche (AVAX) upgrade goes live", {"AVAX"}),
    ("ethereum gas fees drop", {"ETH"}),
    ("Solanas", set()),
])
def test_matcher(m, title, expected):
    assert m.match(title) == expected
