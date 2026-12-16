"""Import YouTube Studio analytics exports (CSV) and manual metric logs.

Column names differ by language and export type, so headers are matched
loosely through aliases. Rows are matched to briefs by video id.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

ALIASES = {
    "video_id": ["video id", "videoid", "video_id", "content", "içerik", "icerik", "video"],
    "views": ["views", "görüntüleme", "goruntuleme", "görüntüleme sayısı"],
    "impressions": ["impressions", "gösterim", "gosterim", "izlenme sayısı"],
    "stayed_pct": ["stayed to watch", "stayed to watch (%)", "izlemeye devam etti", "izlemeye devam eden (%)",
                   "viewed vs swiped away", "viewed", "stayed_pct"],
    "avg_view_pct": ["average percentage viewed (%)", "average percentage viewed", "ortalama izlenme yüzdesi (%)",
                     "ortalama izlenen yüzde", "avg_view_pct"],
    "likes": ["likes", "beğenme", "begenme", "beğeni"],
    "comments": ["comments added", "comments", "yorumlar", "eklenen yorumlar"],
    "shares": ["shares", "paylaşımlar", "paylasimlar", "paylaşım"],
    "subs": ["subscribers", "abone", "kazanılan aboneler", "subscribers gained", "subs"],
    "revenue_usd": ["estimated revenue (usd)", "estimated revenue", "tahmini gelir (usd)", "revenue_usd"],
}


def num(s) -> float | None:
    if s is None:
        return None
    s = str(s).strip().replace("%", "").replace("$", "").replace(" ", "").replace(" ", "")
    if s in ("", "-", "--", "N/A"):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", ".") if re.fullmatch(r"-?\d+,\d{1,2}", s) else s.replace(",", "")
    elif s.count(".") > 1 or re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def map_headers(headers: list[str]) -> dict[str, str]:
    norm = {h: h.strip().replace("İ", "i").lower() for h in headers}
    mapping = {}
    for field, names in ALIASES.items():
        for h, n in norm.items():
            if n in names and field not in mapping:
                mapping[field] = h
    return mapping


def read_csv(path: Path) -> tuple[list[dict], dict]:
    text = Path(path).read_text(encoding="utf-8-sig")
    dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    reader = csv.DictReader(text.splitlines(), dialect=dialect)
    mapping = map_headers(reader.fieldnames or [])
    rows = []
    for r in reader:
        row = {f: (r[h].strip() if f == "video_id" else num(r[h])) for f, h in mapping.items()}
        if row.get("video_id"):
            rows.append(row)
    return rows, mapping


def ingest(store, path: Path, captured: str) -> dict:
    rows, mapping = read_csv(path)
    matched, unmatched = 0, []
    for row in rows:
        b = store.by_video_id(row["video_id"])
        if not b:
            unmatched.append(row["video_id"])
            continue
        store.add_metric(b["id"], captured, row)
        matched += 1
    return {"matched": matched, "unmatched": unmatched, "columns": sorted(mapping)}
