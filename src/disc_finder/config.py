from pathlib import Path

APP_DIR = Path.home() / ".disc-finder"
DB_PATH = APP_DIR / "disc-finder.db"
TOKEN_PATH = APP_DIR / "token"

# Discogs condition strings ranked from worst (1) to best (8)
CONDITION_RANK = {
    "Poor (P)": 1,
    "Fair (F)": 2,
    "Good (G)": 3,
    "Good Plus (G+)": 4,
    "Very Good (VG)": 5,
    "Very Good Plus (VG+)": 6,
    "Near Mint (NM or M-)": 7,
    "Mint (M)": 8,
}

SHORT_TO_FULL = {
    "P": "Poor (P)",
    "F": "Fair (F)",
    "G": "Good (G)",
    "G+": "Good Plus (G+)",
    "VG": "Very Good (VG)",
    "VG+": "Very Good Plus (VG+)",
    "NM": "Near Mint (NM or M-)",
    "M-": "Near Mint (NM or M-)",
    "M": "Mint (M)",
}


def condition_meets_minimum(condition: str, minimum: str) -> bool:
    """Check if a condition meets or exceeds the minimum threshold."""
    cond_rank = CONDITION_RANK.get(condition, 0)
    # Allow minimum to be either short or full form
    if minimum in SHORT_TO_FULL:
        minimum = SHORT_TO_FULL[minimum]
    min_rank = CONDITION_RANK.get(minimum, 0)
    return cond_rank >= min_rank


def get_token() -> str | None:
    """Read Discogs personal access token from disk."""
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text().strip()
    return None


def save_token(token: str) -> None:
    """Save Discogs personal access token to disk."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(token)
