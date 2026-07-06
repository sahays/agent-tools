"""Bundled, best-effort reference data for Gemini API tiers.

These values are for *labeling and context only* — the live Cloud Quotas API is the
source of truth. Google adjusts tier limits over time (e.g. free-tier quotas were cut
50-80% in Dec 2025), so treat anything here as approximate.
"""

from __future__ import annotations

# Canonical tier keys in ascending order of capacity.
TIER_ORDER: tuple[str, ...] = ("free", "tier_1", "tier_2", "tier_3")

TIER_LABELS: dict[str, str] = {
    "free": "Free",
    "tier_1": "Tier 1",
    "tier_2": "Tier 2",
    "tier_3": "Tier 3",
    "paid": "Paid",
    "unknown": "Unknown",
}

# Substrings (matched against a lowercased, de-punctuated metric/quota id) -> tier key.
# Order matters: more specific tokens first.
_TIER_TOKENS: tuple[tuple[str, str], ...] = (
    ("freetier", "free"),
    ("free", "free"),
    ("tier3", "tier_3"),
    ("tier2", "tier_2"),
    ("tier1", "tier_1"),
    ("paidtier", "paid"),
    ("paid", "paid"),
)

# Documented free-tier limits for common models (RPM / RPD), informational only.
FREE_TIER_REFERENCE: dict[str, dict[str, int]] = {
    "gemini-2.5-pro": {"rpm": 5, "rpd": 100},
    "gemini-2.5-flash": {"rpm": 10, "rpd": 250},
    "gemini-2.5-flash-lite": {"rpm": 15, "rpd": 1000},
}


def normalize(token: str) -> str:
    """Lowercase and strip non-alphanumerics for robust substring matching."""
    return "".join(ch for ch in token.lower() if ch.isalnum())


def tier_from_identifier(*identifiers: str) -> str:
    """Best-effort tier classification from a metric id / quota id / display name."""
    haystack = normalize(" ".join(i for i in identifiers if i))
    for token, tier in _TIER_TOKENS:
        if token in haystack:
            return tier
    return "unknown"


def tier_label(tier: str) -> str:
    return TIER_LABELS.get(tier, tier)


def tier_rank(tier: str) -> int:
    """Higher = more capacity. Unknown/paid sort below named numeric tiers sensibly."""
    if tier in TIER_ORDER:
        return TIER_ORDER.index(tier)
    if tier == "paid":
        return len(TIER_ORDER)  # a project on "paid" is above free but tier is imprecise
    return -1
