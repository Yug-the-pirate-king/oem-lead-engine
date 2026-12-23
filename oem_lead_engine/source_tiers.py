from __future__ import annotations

ASSOCIATION_DIRECTORY = "association_directory"
TRADE_SHOW = "trade_show"
B2B_MARKETPLACE = "b2b_marketplace"
GOVERNMENT_TRADE_DATA = "government_trade_data"
GEO_CLUSTER = "geo_cluster"
DIRECT_SEARCH = "direct_search"

TIER_PRIORITY: dict[str, int] = {
    ASSOCIATION_DIRECTORY: 1,
    TRADE_SHOW: 2,
    B2B_MARKETPLACE: 3,
    GOVERNMENT_TRADE_DATA: 4,
    GEO_CLUSTER: 5,
    DIRECT_SEARCH: 6,
}

# Known discovery source names mapped to the six-tier collection model.
SOURCE_TIER_MAP: dict[str, str] = {
    "pmmai": ASSOCIATION_DIRECTORY,
    "aipma": ASSOCIATION_DIRECTORY,
    "imtma": ASSOCIATION_DIRECTORY,
    "plexconcil": ASSOCIATION_DIRECTORY,
    "plastivision": TRADE_SHOW,
    "plastindia": TRADE_SHOW,
    "indiamart": B2B_MARKETPLACE,
    "tradeindia": B2B_MARKETPLACE,
    "exportersindia": B2B_MARKETPLACE,
    "justdial": B2B_MARKETPLACE,
    "gem": GOVERNMENT_TRADE_DATA,
    "hsn": GOVERNMENT_TRADE_DATA,
    "mca": GOVERNMENT_TRADE_DATA,
    "udyam": GOVERNMENT_TRADE_DATA,
    "gmaps": GEO_CLUSTER,
    "direct_search": DIRECT_SEARCH,
}


def tier_for_source(source: str) -> str:
    """Map a stored source string (possibly semicolon-joined) to its best tier."""
    tiers: list[str] = []
    for token in (source or "").split(";"):
        key = token.strip().casefold()
        if not key:
            continue
        tier = SOURCE_TIER_MAP.get(key, "")
        if not tier:
            # Handle edition-suffixed names such as indiamart_biz10 or pmmai_2026.
            for prefix, mapped in SOURCE_TIER_MAP.items():
                if key == prefix or key.startswith(f"{prefix}_"):
                    tier = mapped
                    break
        if tier:
            tiers.append(tier)
    return best_tier(*tiers)


def best_tier(*values: str) -> str:
    """Return the highest-signal (lowest-numbered) known tier."""
    candidates = [value.strip() for value in values if value and value.strip() in TIER_PRIORITY]
    if not candidates:
        return ""
    return min(candidates, key=lambda value: TIER_PRIORITY[value])


def tier_rank(value: str) -> int:
    return TIER_PRIORITY.get((value or "").strip(), 999)
