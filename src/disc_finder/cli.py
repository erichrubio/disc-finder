import sys
import webbrowser
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.table import Table

from disc_finder.config import (
    condition_meets_minimum,
    get_token,
    save_token,
    SHORT_TO_FULL,
)
from disc_finder.db import (
    get_db,
    init_db,
    upsert_seller,
    set_seller_status,
    upsert_listing,
    insert_tracks,
    get_pending_listings,
    set_listing_review_status,
    get_unrated_tracks,
    set_track_youtube,
    set_track_rating,
    has_any_rating_3,
    get_seller_stats,
    get_rated_tracks,
    get_want_listings,
)
from disc_finder.discogs import DiscogsClient
from disc_finder.matching import build_search_query, find_best_match
from disc_finder.youtube import (
    check_playback_deps,
    search_youtube,
    play_audio,
    stop_audio,
)

app = typer.Typer(help="Discover cheap house music vinyl from Discogs sellers.")
console = Console()


@app.command()
def setup():
    """Configure your Discogs personal access token."""
    console.print(
        "\n[bold]Discogs Setup[/bold]\n"
        "You need a personal access token from Discogs.\n"
        "Get one at: https://www.discogs.com/settings/developers\n"
    )

    token = typer.prompt("Enter your Discogs personal access token")

    console.print("Validating token...", style="dim")
    try:
        client = DiscogsClient(token=token)
        identity = client.get_identity()
        username = identity.get("username", "unknown")
    except Exception as e:
        console.print(f"[red]Token validation failed: {e}[/red]")
        raise typer.Exit(1)

    save_token(token)
    init_db()

    console.print(f"\n[green]Authenticated as: {username}[/green]")
    console.print("[green]Token saved. Database initialized.[/green]")


@app.command()
def scan(
    sellers: list[str] = typer.Argument(..., help="Discogs seller usernames"),
    max_price: float = typer.Option(5.0, "--max-price", "-p", help="Maximum price"),
    min_condition: str = typer.Option("VG+", "--min-condition", "-c", help="Minimum condition (e.g. VG+, NM)"),
):
    """Scan seller inventories for affordable house music vinyl."""
    init_db()
    client = DiscogsClient()

    # Normalize min_condition to full form
    if min_condition in SHORT_TO_FULL:
        min_condition_full = SHORT_TO_FULL[min_condition]
    else:
        min_condition_full = min_condition

    for seller in sellers:
        console.print(f"\n[bold]Scanning: {seller}[/bold]")

        with get_db() as conn:
            upsert_seller(conn, seller, status="fetching")

        # Phase 1: Fetch inventory and filter by price/condition
        filtered_listings = []
        total_seen = 0

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(f"Fetching {seller}'s inventory...", total=None)

            def on_progress(event, val1, val2):
                nonlocal task
                if event == "init":
                    progress.update(task, total=val2, description=f"Fetching {seller}: {val1} items, {val2} pages")
                elif event == "page":
                    progress.update(task, completed=val1)

            for item in client.fetch_full_inventory(seller, progress_callback=on_progress):
                total_seen += 1
                price_val = item.get("price", {})
                if isinstance(price_val, dict):
                    price = price_val.get("value", 999)
                    currency = price_val.get("currency", "")
                else:
                    price = float(price_val) if price_val else 999
                    currency = ""

                condition = item.get("condition", "")
                sleeve_cond = item.get("sleeve_condition", "")

                if price > max_price:
                    continue
                if not condition_meets_minimum(condition, min_condition_full):
                    continue

                release = item.get("release", {})
                release_id = release.get("id", 0)
                listing_url = item.get("uri", "")
                # Build a web URL from the API URI
                if listing_url and "api.discogs.com" in listing_url:
                    listing_url = listing_url.replace("api.discogs.com", "www.discogs.com")

                filtered_listings.append({
                    "listing_id": item.get("id", 0),
                    "seller": seller,
                    "release_id": release_id,
                    "release_title": release.get("description", ""),
                    "artist": release.get("artist", ""),
                    "condition": condition,
                    "sleeve_cond": sleeve_cond,
                    "price": price,
                    "currency": currency,
                    "listing_url": listing_url,
                })

        console.print(f"  Found {len(filtered_listings)} listings under ${max_price} in {min_condition}+ condition (from {total_seen} total)")

        if not filtered_listings:
            with get_db() as conn:
                set_seller_status(conn, seller, "done")
                upsert_seller(conn, seller, total_listings=total_seen, status="done")
            continue

        # Phase 2: Check genres for each release
        house_count = 0
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Checking genres & fetching tracks...", total=len(filtered_listings))

            for listing in filtered_listings:
                release_id = listing["release_id"]
                release_data = client.get_release(release_id)

                genre_match = False
                tracks_data = []

                if release_data:
                    genres = release_data.get("genres", []) + release_data.get("styles", [])
                    genre_match = any("house" in g.lower() for g in genres)

                    if genre_match:
                        house_count += 1
                        # Extract artist from release if not in listing
                        artists = release_data.get("artists", [])
                        if artists:
                            listing["artist"] = ", ".join(
                                a.get("name", "") for a in artists if a.get("name")
                            )
                        listing["release_title"] = release_data.get("title", listing["release_title"])

                        # Get tracklist
                        for track in release_data.get("tracklist", []):
                            if track.get("type_") == "heading":
                                continue
                            track_artists = track.get("artists", artists)
                            artist_name = ", ".join(
                                a.get("name", "") for a in track_artists if a.get("name")
                            ) if track_artists else listing.get("artist", "")

                            tracks_data.append({
                                "listing_id": listing["listing_id"],
                                "release_id": release_id,
                                "position": track.get("position", ""),
                                "title": track.get("title", "Untitled"),
                                "artist": artist_name,
                                "duration": track.get("duration", ""),
                            })

                listing["genre_match"] = 1 if genre_match else 0

                with get_db() as conn:
                    upsert_listing(conn, listing)
                    if tracks_data:
                        insert_tracks(conn, tracks_data)

                progress.update(task, advance=1)

        with get_db() as conn:
            upsert_seller(conn, seller, total_listings=total_seen, status="done")
            set_seller_status(conn, seller, "done")

        console.print(f"  [green]{house_count} house music releases found![/green]")

    # Summary table
    console.print()
    _print_status_table()


@app.command()
def review(
    seller: str = typer.Argument(..., help="Seller to review"),
):
    """Interactively review and rate tracks from a seller's house listings."""
    init_db()
    check_playback_deps()

    with get_db() as conn:
        listings = get_pending_listings(conn, seller)

    if not listings:
        console.print(f"[yellow]No pending house listings to review for {seller}.[/yellow]")
        console.print("Run [bold]disc-finder scan {seller}[/bold] first, or all listings have been reviewed.")
        raise typer.Exit()

    console.print(f"\n[bold]Reviewing {len(listings)} listings from {seller}[/bold]\n")

    current_process = None

    try:
        for idx, listing in enumerate(listings, 1):
            # Show listing header
            panel = Panel(
                f"[bold]{listing['artist']}[/bold] — {listing['release_title']}\n"
                f"Condition: {listing['condition']}  |  "
                f"Price: {listing['price']} {listing['currency']}  |  "
                f"Listing {idx}/{len(listings)}",
                title="[bold cyan]Now Reviewing[/bold cyan]",
                border_style="cyan",
            )
            console.print(panel)

            with get_db() as conn:
                set_listing_review_status(conn, listing["listing_id"], "in_progress")
                tracks = get_unrated_tracks(conn, listing["listing_id"])

            if not tracks:
                console.print("  [dim]No unrated tracks, skipping.[/dim]")
                with get_db() as conn:
                    set_listing_review_status(conn, listing["listing_id"], "done")
                continue

            skip_listing = False

            for track in tracks:
                if skip_listing:
                    break

                console.print(
                    f"\n  [bold]Track {track['position']}:[/bold] "
                    f"{track['artist']} — {track['title']}"
                )

                # Search YouTube
                query = build_search_query(track["artist"], track["title"])
                console.print(f"  [dim]Searching: {query}[/dim]")
                results = search_youtube(query)

                match = find_best_match(results, track["artist"], track["title"])

                if match is None or match["confidence"] == "low":
                    console.print("  [yellow]No good YouTube match found.[/yellow]")
                    if match:
                        console.print(f"  Best result ({match['score']:.0f}%): {match['title']}")

                    choice = _prompt_no_match()
                    if choice == "s":
                        with get_db() as conn:
                            set_track_rating(conn, track["track_id"], 1)
                        continue
                    elif choice == "m":
                        manual_query = typer.prompt("  Enter search query")
                        results = search_youtube(manual_query)
                        match = find_best_match(results, track["artist"], track["title"])
                        if not match:
                            console.print("  [red]Still no results. Skipping.[/red]")
                            with get_db() as conn:
                                set_track_rating(conn, track["track_id"], 1)
                            continue
                        # Force auto confidence for manual search
                        match["confidence"] = "auto"
                    elif choice == "n":
                        skip_listing = True
                        continue
                    elif choice == "q":
                        _cleanup(current_process)
                        raise typer.Exit()

                should_play = True

                if match["confidence"] == "uncertain":
                    # Bell alert for uncertain match
                    sys.stdout.write("\a")
                    sys.stdout.flush()
                    console.print(
                        f"  [yellow]Uncertain match ({match['score']:.0f}%):[/yellow] "
                        f"{match['title']} [{match['channel']}]"
                    )
                    confirm = typer.confirm("  Play this?", default=True)
                    should_play = confirm
                elif match["confidence"] == "auto":
                    console.print(
                        f"  [green]Match ({match['score']:.0f}%):[/green] "
                        f"{match['title']}"
                    )

                if not should_play:
                    with get_db() as conn:
                        set_track_rating(conn, track["track_id"], 1)
                    continue

                # Save YouTube info
                with get_db() as conn:
                    set_track_youtube(
                        conn, track["track_id"],
                        match["url"], match["title"], match["score"],
                    )

                # Play audio
                _cleanup(current_process)
                console.print("  [dim]Playing...[/dim]")
                current_process = play_audio(match["url"])

                # Get rating
                rating = _prompt_rating()

                if rating == "n":
                    _cleanup(current_process)
                    current_process = None
                    skip_listing = True
                    continue
                elif rating == "q":
                    _cleanup(current_process)
                    console.print("\n[yellow]Progress saved. Resume with:[/yellow]")
                    console.print(f"  [bold]disc-finder review {seller}[/bold]")
                    raise typer.Exit()
                else:
                    with get_db() as conn:
                        set_track_rating(conn, track["track_id"], int(rating))

            # Done with listing
            _cleanup(current_process)
            current_process = None

            with get_db() as conn:
                set_listing_review_status(conn, listing["listing_id"], "done")

                if has_any_rating_3(conn, listing["listing_id"]):
                    console.print("\n  [bold green]You WANTed a track from this listing![/bold green]")
                    if listing["listing_url"] and typer.confirm("  Open listing in browser?", default=True):
                        webbrowser.open(listing["listing_url"])

    except KeyboardInterrupt:
        _cleanup(current_process)
        console.print("\n\n[yellow]Interrupted! Progress saved. Resume with:[/yellow]")
        console.print(f"  [bold]disc-finder review {seller}[/bold]")
        raise typer.Exit()


@app.command()
def status(
    seller: Optional[str] = typer.Argument(None, help="Specific seller (or all)"),
):
    """Show scan/review progress."""
    init_db()
    _print_status_table(seller)


@app.command()
def rated(
    min_rating: int = typer.Option(2, "--min", "-m", help="Minimum rating to show (1-3)"),
):
    """Show all rated tracks."""
    init_db()

    with get_db() as conn:
        tracks = get_rated_tracks(conn, min_rating)

    if not tracks:
        console.print("[yellow]No rated tracks found.[/yellow]")
        raise typer.Exit()

    rating_labels = {1: "skip", 2: "decent", 3: "[bold green]WANT[/bold green]"}

    table = Table(title=f"Rated Tracks (>= {min_rating})")
    table.add_column("Rating", justify="center", width=8)
    table.add_column("Artist", style="cyan")
    table.add_column("Track", style="white")
    table.add_column("Release", style="dim")
    table.add_column("Price", justify="right")
    table.add_column("Listing URL", style="dim")

    for t in tracks:
        table.add_row(
            rating_labels.get(t["rating"], str(t["rating"])),
            t["artist"] or t["listing_artist"],
            t["title"],
            t["listing_title"],
            f"{t['price']} {t['currency']}",
            t["listing_url"] or "",
        )

    console.print(table)


@app.command("open-wants")
def open_wants():
    """Open all listing URLs that have WANT-rated tracks in browser."""
    init_db()

    with get_db() as conn:
        listings = get_want_listings(conn)

    if not listings:
        console.print("[yellow]No WANT-rated tracks found.[/yellow]")
        raise typer.Exit()

    table = Table(title="Listings with WANT-rated tracks")
    table.add_column("Artist", style="cyan")
    table.add_column("Release", style="white")
    table.add_column("Price", justify="right")

    for l in listings:
        table.add_row(l["artist"], l["release_title"], f"{l['price']} {l['currency']}")

    console.print(table)

    if typer.confirm(f"\nOpen {len(listings)} listing(s) in browser?", default=True):
        for l in listings:
            if l["listing_url"]:
                webbrowser.open(l["listing_url"])
        console.print("[green]Done![/green]")


# --- Helpers ---

def _print_status_table(seller: str = None):
    with get_db() as conn:
        stats = get_seller_stats(conn, seller)

    if not stats:
        console.print("[yellow]No sellers found. Run disc-finder scan first.[/yellow]")
        return

    table = Table(title="Seller Status")
    table.add_column("Seller", style="cyan")
    table.add_column("Status", justify="center")
    table.add_column("Total Listings", justify="right")
    table.add_column("House Matches", justify="right", style="green")
    table.add_column("Reviewed", justify="right")
    table.add_column("Remaining", justify="right", style="yellow")

    for s in stats:
        table.add_row(
            s["username"],
            s["status"],
            str(s["total_listings"]),
            str(s["house_matches"]),
            str(s["reviewed"]),
            str(s["remaining"]),
        )

    console.print(table)


def _prompt_rating() -> str:
    """Prompt for track rating while playing."""
    aliases = {
        "skip": "1", "s": "1",
        "decent": "2", "d": "2",
        "want": "3", "w": "3",
        "next": "n",
        "quit": "q", "exit": "q",
    }
    while True:
        console.print(
            "  [bold][1][/bold] skip  "
            "[bold][2][/bold] decent  "
            "[bold][3][/bold] WANT  "
            "[bold][n][/bold] next listing  "
            "[bold][q][/bold] quit"
        )
        choice = typer.prompt("  Rate", default="1").strip().lower()
        choice = aliases.get(choice, choice)
        if choice in ("1", "2", "3", "n", "q"):
            return choice
        console.print("  [red]Invalid choice.[/red]")


def _prompt_no_match() -> str:
    """Prompt when no YouTube match found."""
    aliases = {
        "skip": "s",
        "manual": "m", "search": "m",
        "next": "n",
        "quit": "q", "exit": "q",
    }
    while True:
        console.print(
            "  [bold][s][/bold] skip  "
            "[bold][m][/bold] manual search  "
            "[bold][n][/bold] next listing  "
            "[bold][q][/bold] quit"
        )
        choice = typer.prompt("  Choice", default="s").strip().lower()
        choice = aliases.get(choice, choice)
        if choice in ("s", "m", "n", "q"):
            return choice
        console.print("  [red]Invalid choice.[/red]")


def _cleanup(process):
    """Stop audio if playing."""
    if process:
        stop_audio(process)
