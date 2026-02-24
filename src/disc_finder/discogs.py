import time

import requests

from disc_finder.config import get_token

BASE_URL = "https://api.discogs.com"
USER_AGENT = "DiscFinder/0.1.0"


class DiscogsClient:
    def __init__(self, token: str | None = None):
        self.token = token or get_token()
        if not self.token:
            raise RuntimeError("No Discogs token configured. Run: disc-finder setup")
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Discogs token={self.token}",
            "User-Agent": USER_AGENT,
        })
        self._last_request_time = 0.0
        self._release_cache: dict[int, dict | None] = {}

    def _request(self, method: str, path: str, **kwargs):
        """Rate-limited request with 429 retry backoff."""
        # Proactive throttle: 1 request per second
        elapsed = time.monotonic() - self._last_request_time
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)

        url = f"{BASE_URL}{path}"
        for attempt in range(5):
            self._last_request_time = time.monotonic()
            resp = self.session.request(method, url, **kwargs)

            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 2 ** attempt))
                time.sleep(retry_after)
                continue

            resp.raise_for_status()
            return resp.json()

        raise RuntimeError(f"Rate limited after 5 retries: {path}")

    def get_identity(self):
        """Validate token by fetching identity."""
        return self._request("GET", "/oauth/identity")

    def get_seller_inventory(self, username: str, page: int = 1, per_page: int = 100):
        """Fetch a page of seller inventory."""
        return self._request(
            "GET",
            f"/users/{username}/inventory",
            params={"page": page, "per_page": per_page, "sort": "price", "sort_order": "asc"},
        )

    def get_release(self, release_id: int) -> dict | None:
        """Fetch release details, with in-memory cache."""
        if release_id in self._release_cache:
            return self._release_cache[release_id]
        try:
            data = self._request("GET", f"/releases/{release_id}")
            self._release_cache[release_id] = data
            return data
        except requests.HTTPError:
            self._release_cache[release_id] = None
            return None

    def fetch_full_inventory(self, username: str, progress_callback=None):
        """Paginate through entire seller inventory. Yields listings."""
        page = 1
        per_page = 100
        total_pages = None

        while True:
            data = self.get_seller_inventory(username, page=page, per_page=per_page)
            pagination = data.get("pagination", {})

            if total_pages is None:
                total_pages = pagination.get("pages", 1)
                total_items = pagination.get("items", 0)
                if progress_callback:
                    progress_callback("init", total_items, total_pages)

            for item in data.get("listings", []):
                yield item

            if progress_callback:
                progress_callback("page", page, total_pages)

            if page >= total_pages:
                break
            page += 1
