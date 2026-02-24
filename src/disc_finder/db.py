import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from disc_finder.config import DB_PATH, APP_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers (
    username       TEXT PRIMARY KEY,
    last_fetched   TEXT,
    total_listings INTEGER DEFAULT 0,
    status         TEXT DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS listings (
    listing_id     INTEGER PRIMARY KEY,
    seller         TEXT NOT NULL,
    release_id     INTEGER NOT NULL,
    release_title  TEXT,
    artist         TEXT,
    condition      TEXT,
    sleeve_cond    TEXT,
    price          REAL,
    currency       TEXT,
    listing_url    TEXT,
    genre_match    INTEGER DEFAULT 0,
    fetched_at     TEXT,
    review_status  TEXT DEFAULT 'pending',
    FOREIGN KEY (seller) REFERENCES sellers(username)
);

CREATE TABLE IF NOT EXISTS tracks (
    track_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id     INTEGER NOT NULL,
    release_id     INTEGER NOT NULL,
    position       TEXT,
    title          TEXT NOT NULL,
    artist         TEXT,
    duration       TEXT,
    youtube_url    TEXT,
    youtube_title  TEXT,
    match_score    REAL,
    rating         INTEGER DEFAULT 0,
    rated_at       TEXT,
    FOREIGN KEY (listing_id) REFERENCES listings(listing_id)
);

CREATE INDEX IF NOT EXISTS idx_listings_seller ON listings(seller);
CREATE INDEX IF NOT EXISTS idx_listings_genre ON listings(genre_match);
CREATE INDEX IF NOT EXISTS idx_listings_review ON listings(review_status);
CREATE INDEX IF NOT EXISTS idx_tracks_listing ON tracks(listing_id);
CREATE INDEX IF NOT EXISTS idx_tracks_rating ON tracks(rating);
"""


@contextmanager
def get_db():
    """Context manager for database connections."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Create tables and indexes."""
    with get_db() as conn:
        conn.executescript(SCHEMA)


# --- Seller CRUD ---

def upsert_seller(conn, username: str, total_listings: int = 0, status: str = "pending"):
    conn.execute(
        """INSERT INTO sellers (username, total_listings, status)
           VALUES (?, ?, ?)
           ON CONFLICT(username) DO UPDATE SET
             total_listings = excluded.total_listings,
             status = excluded.status""",
        (username, total_listings, status),
    )


def get_seller(conn, username: str):
    return conn.execute(
        "SELECT * FROM sellers WHERE username = ?", (username,)
    ).fetchone()


def set_seller_status(conn, username: str, status: str):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE sellers SET status = ?, last_fetched = ? WHERE username = ?",
        (status, now, username),
    )


# --- Listing CRUD ---

def upsert_listing(conn, listing: dict):
    conn.execute(
        """INSERT INTO listings
           (listing_id, seller, release_id, release_title, artist,
            condition, sleeve_cond, price, currency, listing_url,
            genre_match, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(listing_id) DO UPDATE SET
             price = excluded.price,
             condition = excluded.condition,
             sleeve_cond = excluded.sleeve_cond,
             genre_match = excluded.genre_match,
             fetched_at = excluded.fetched_at""",
        (
            listing["listing_id"],
            listing["seller"],
            listing["release_id"],
            listing.get("release_title", ""),
            listing.get("artist", ""),
            listing.get("condition", ""),
            listing.get("sleeve_cond", ""),
            listing.get("price"),
            listing.get("currency", ""),
            listing.get("listing_url", ""),
            listing.get("genre_match", 0),
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def set_listing_genre_match(conn, listing_id: int, match: bool):
    conn.execute(
        "UPDATE listings SET genre_match = ? WHERE listing_id = ?",
        (1 if match else 0, listing_id),
    )


def get_pending_listings(conn, seller: str):
    """Get listings ready for review: genre match, pending status, ordered by price."""
    return conn.execute(
        """SELECT * FROM listings
           WHERE seller = ? AND genre_match = 1 AND review_status IN ('pending', 'in_progress')
           ORDER BY price ASC""",
        (seller,),
    ).fetchall()


def set_listing_review_status(conn, listing_id: int, status: str):
    conn.execute(
        "UPDATE listings SET review_status = ? WHERE listing_id = ?",
        (status, listing_id),
    )


# --- Track CRUD ---

def insert_tracks(conn, tracks: list[dict]):
    conn.executemany(
        """INSERT OR IGNORE INTO tracks
           (listing_id, release_id, position, title, artist, duration)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            (
                t["listing_id"],
                t["release_id"],
                t.get("position", ""),
                t["title"],
                t.get("artist", ""),
                t.get("duration", ""),
            )
            for t in tracks
        ],
    )


def get_unrated_tracks(conn, listing_id: int):
    return conn.execute(
        "SELECT * FROM tracks WHERE listing_id = ? AND rating = 0 ORDER BY position",
        (listing_id,),
    ).fetchall()


def set_track_youtube(conn, track_id: int, url: str, title: str, score: float):
    conn.execute(
        "UPDATE tracks SET youtube_url = ?, youtube_title = ?, match_score = ? WHERE track_id = ?",
        (url, title, score, track_id),
    )


def set_track_rating(conn, track_id: int, rating: int):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tracks SET rating = ?, rated_at = ? WHERE track_id = ?",
        (rating, now, track_id),
    )


def has_any_rating_3(conn, listing_id: int) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) as cnt FROM tracks WHERE listing_id = ? AND rating = 3",
        (listing_id,),
    ).fetchone()
    return row["cnt"] > 0


def get_rated_tracks(conn, min_rating: int = 2):
    return conn.execute(
        """SELECT t.*, l.listing_url, l.release_title as listing_title,
                  l.artist as listing_artist, l.price, l.currency, l.condition
           FROM tracks t
           JOIN listings l ON t.listing_id = l.listing_id
           WHERE t.rating >= ?
           ORDER BY t.rating DESC, t.rated_at DESC""",
        (min_rating,),
    ).fetchall()


def get_seller_stats(conn, seller: str = None):
    if seller:
        return conn.execute(
            """SELECT
                 s.username,
                 s.total_listings,
                 s.status,
                 COUNT(DISTINCT CASE WHEN l.genre_match = 1 THEN l.listing_id END) as house_matches,
                 COUNT(DISTINCT CASE WHEN l.review_status != 'pending' AND l.genre_match = 1
                       THEN l.listing_id END) as reviewed,
                 COUNT(DISTINCT CASE WHEN l.review_status = 'pending' AND l.genre_match = 1
                       THEN l.listing_id END) as remaining
               FROM sellers s
               LEFT JOIN listings l ON s.username = l.seller
               WHERE s.username = ?
               GROUP BY s.username""",
            (seller,),
        ).fetchall()
    return conn.execute(
        """SELECT
             s.username,
             s.total_listings,
             s.status,
             COUNT(DISTINCT CASE WHEN l.genre_match = 1 THEN l.listing_id END) as house_matches,
             COUNT(DISTINCT CASE WHEN l.review_status != 'pending' AND l.genre_match = 1
                   THEN l.listing_id END) as reviewed,
             COUNT(DISTINCT CASE WHEN l.review_status = 'pending' AND l.genre_match = 1
                   THEN l.listing_id END) as remaining
           FROM sellers s
           LEFT JOIN listings l ON s.username = l.seller
           GROUP BY s.username"""
    ).fetchall()


def get_want_listings(conn):
    """Get all listing URLs that have at least one rating-3 track."""
    return conn.execute(
        """SELECT DISTINCT l.listing_id, l.listing_url, l.release_title,
                  l.artist, l.price, l.currency
           FROM listings l
           JOIN tracks t ON l.listing_id = t.listing_id
           WHERE t.rating = 3
           ORDER BY l.artist, l.release_title"""
    ).fetchall()
