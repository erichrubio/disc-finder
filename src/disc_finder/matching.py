from rapidfuzz import fuzz


def build_search_query(artist: str, track_title: str) -> str:
    """Build a YouTube search query from artist and track title."""
    return f"{artist} - {track_title}"


def score_youtube_result(result_title: str, artist: str, track_title: str) -> float:
    """Score a YouTube result against the expected artist/title.

    Uses a weighted combination:
    - 60% token_sort_ratio of full query vs result title
    - 40% partial_ratio of just the track title vs result title
    """
    query = build_search_query(artist, track_title)
    full_score = fuzz.token_sort_ratio(query, result_title)
    title_score = fuzz.partial_ratio(track_title, result_title)
    return full_score * 0.6 + title_score * 0.4


def find_best_match(
    results: list[dict],
    artist: str,
    track_title: str,
    auto_threshold: float = 75.0,
    min_threshold: float = 55.0,
) -> dict | None:
    """Find the best YouTube match and classify confidence.

    Returns dict with keys: url, title, score, confidence
    - confidence: "auto" (>=75), "uncertain" (55-74), "low" (<55)
    Returns None if no results.
    """
    if not results:
        return None

    best = None
    best_score = -1.0

    for r in results:
        score = score_youtube_result(r["title"], artist, track_title)
        if score > best_score:
            best_score = score
            best = r

    if best is None:
        return None

    if best_score >= auto_threshold:
        confidence = "auto"
    elif best_score >= min_threshold:
        confidence = "uncertain"
    else:
        confidence = "low"

    return {
        "url": best["url"],
        "title": best["title"],
        "score": best_score,
        "confidence": confidence,
        "channel": best.get("channel", ""),
        "duration": best.get("duration"),
    }
