"""Pull per-video metrics from the YouTube Analytics API back into the learning loop."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request


def _get(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


COLS = {"views": "views", "averageViewPercentage": "avg_view_pct", "likes": "likes", "comments": "comments",
        "shares": "shares", "subscribersGained": "subs"}


def fetch(token: str, video_id: str, start: str, end: str, get=_get,
          base: str = "https://youtubeanalytics.googleapis.com") -> dict | None:
    q = urllib.parse.urlencode({"ids": "channel==MINE", "startDate": start, "endDate": end,
                                "metrics": ",".join(COLS), "dimensions": "video", "filters": f"video=={video_id}"})
    data = get(f"{base}/v2/reports?{q}", token)
    heads = [h["name"] for h in data.get("columnHeaders", [])]
    rows = data.get("rows") or []
    if not rows:
        return None
    row = dict(zip(heads, rows[0]))
    return {COLS[k]: float(row[k]) for k in COLS if k in row}


def fetch_curve(token: str, video_id: str, start: str, end: str, get=_get,
                base: str = "https://youtubeanalytics.googleapis.com") -> list[list[float]]:
    """Audience retention curve: [[elapsedVideoTimeRatio, audienceWatchRatio, relativeRetentionPerformance], ...]."""
    q = urllib.parse.urlencode({"ids": "channel==MINE", "startDate": start, "endDate": end,
                                "metrics": "audienceWatchRatio,relativeRetentionPerformance",
                                "dimensions": "elapsedVideoTimeRatio", "filters": f"video=={video_id}"})
    data = get(f"{base}/v2/reports?{q}", token)
    return sorted([[float(c) for c in row] for row in data.get("rows") or []])
