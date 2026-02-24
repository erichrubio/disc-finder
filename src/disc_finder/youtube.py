import json
import shutil
import subprocess


def check_playback_deps():
    """Verify mpv and yt-dlp are available."""
    missing = []
    if not shutil.which("mpv"):
        missing.append("mpv")
    if not shutil.which("yt-dlp"):
        missing.append("yt-dlp")
    if missing:
        raise RuntimeError(
            f"Missing required system dependencies: {', '.join(missing)}\n"
            f"Install them with: brew install {' '.join(missing)}"
        )


def search_youtube(query: str, limit: int = 10) -> list[dict]:
    """Search YouTube via yt-dlp and return results."""
    try:
        result = subprocess.run(
            [
                "yt-dlp",
                "--dump-json",
                f"ytsearch{limit}:{query}",
                "--flat-playlist",
                "--no-warnings",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return []

    if result.returncode != 0:
        return []

    results = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        try:
            data = json.loads(line)
            results.append({
                "title": data.get("title", ""),
                "url": data.get("url") or f"https://www.youtube.com/watch?v={data.get('id', '')}",
                "duration": data.get("duration"),
                "channel": data.get("channel", data.get("uploader", "")),
            })
        except json.JSONDecodeError:
            continue

    return results


def play_audio(youtube_url: str) -> subprocess.Popen:
    """Start mpv playing audio only. Returns the process handle."""
    return subprocess.Popen(
        ["mpv", "--no-video", "--really-quiet", youtube_url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_audio(process: subprocess.Popen):
    """Stop mpv playback gracefully."""
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
