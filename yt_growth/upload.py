"""YouTube Data API v3: OAuth (loopback + PKCE) and resumable upload, stdlib only.

UNVERIFIED against the live service (no credentials in the build environment); protocol logic is
tested against a local fake server. Run `ytgrowth autopilot` without --live first.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import secrets
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
CHUNK = 8 * 1024 * 1024


class UploadError(Exception):
    pass


def token_dir() -> Path:
    d = Path(os.environ.get("YTGROWTH_HOME", Path.home() / ".ytgrowth")) / "tokens"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _client(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data.get("installed") or data["web"]


def _form_post(url: str, form: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def authorize(client_secret: str, slug: str, open_browser: bool = True) -> Path:
    """One-time consent per channel. In the Google dialog, pick THIS channel (brand account)."""
    c = _client(client_secret)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    result: dict = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            self.wfile.write("Yetkilendirme tamam, bu sekmeyi kapatabilirsin.".encode())
        def log_message(self, *a): pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    state = secrets.token_urlsafe(16)
    url = c["auth_uri"] + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "access_type": "offline", "prompt": "consent", "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
    print("Open this URL if the browser does not open:\n" + url)
    if open_browser:
        webbrowser.open(url)
    srv.handle_request()
    srv.server_close()
    if result.get("state") != state or "code" not in result:
        raise UploadError(f"authorization failed: {result.get('error', 'no code')}")
    tok = _form_post(c["token_uri"], {"code": result["code"], "client_id": c["client_id"],
                     "client_secret": c.get("client_secret", ""), "redirect_uri": redirect,
                     "grant_type": "authorization_code", "code_verifier": verifier})
    path = token_dir() / f"{slug}.json"
    path.write_text(json.dumps({"refresh_token": tok["refresh_token"], "client_secret_path": str(client_secret)}))
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def access_token(slug: str, form_post=_form_post) -> str:
    p = token_dir() / f"{slug}.json"
    if not p.exists():
        raise UploadError(f"no token for {slug}: run `ytgrowth auth {slug}`")
    saved = json.loads(p.read_text())
    c = _client(saved["client_secret_path"])
    r = form_post(c["token_uri"], {"client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
                                   "refresh_token": saved["refresh_token"], "grant_type": "refresh_token"})
    return r["access_token"]


def _req(method: str, url: str, headers: dict, body: bytes | None = None, timeout: int = 120):
    u = urllib.parse.urlparse(url)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.netloc, timeout=timeout)
    try:
        conn.request(method, u.path + (f"?{u.query}" if u.query else ""), body=body, headers=headers)
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def metadata(title: str, description: str, tags: list[str], category: str, publish_at_utc: str | None,
             synthetic: bool, lang: str | None = None) -> dict:
    status = {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": bool(synthetic)}
    if publish_at_utc:
        status["publishAt"] = publish_at_utc
    snippet = {"title": title[:100], "description": description[:4900], "tags": tags[:15], "categoryId": category}
    if lang:
        snippet.update(defaultLanguage=lang, defaultAudioLanguage=lang)
    return {"snippet": snippet, "status": status}


def set_thumbnail(video_id: str, image: Path, token: str, base: str = "https://www.googleapis.com") -> bool:
    """Needs a channel verified for custom thumbnails; returns False instead of failing the whole upload."""
    st, _, _ = _req("POST", f"{base}/upload/youtube/v3/thumbnails/set?videoId={video_id}&uploadType=media",
                    {"Authorization": f"Bearer {token}", "Content-Type": "image/jpeg",
                     "Content-Length": str(image.stat().st_size)}, image.read_bytes())
    return st == 200


def upload(video: Path, meta: dict, token: str, base: str = "https://www.googleapis.com",
           sleep=time.sleep) -> str:
    size = video.stat().st_size
    hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
           "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"}
    st, h, body = _req("POST", f"{base}/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                       hdr, json.dumps(meta).encode())
    if st != 200 or "location" not in h:
        raise UploadError(f"could not start upload: {st} {body[:300]!r}")
    session, sent = h["location"], 0
    with video.open("rb") as f:
        while sent < size:
            f.seek(sent)
            chunk = f.read(CHUNK)
            end = sent + len(chunk) - 1
            for attempt in range(5):
                try:
                    st, h, body = _req("PUT", session, {"Content-Length": str(len(chunk)), "Content-Type": "video/mp4",
                                       "Content-Range": f"bytes {sent}-{end}/{size}"}, chunk, timeout=300)
                except OSError:
                    st = 599
                if st in (200, 201):
                    return json.loads(body)["id"]
                if st == 308:
                    rng = h.get("range")
                    sent = int(rng.split("-")[1]) + 1 if rng else 0
                    break
                if st >= 500 or st == 599:
                    sleep(2 ** attempt)
                    # ask the server how much it really has, then continue
                    s2, h2, _ = _req("PUT", session, {"Content-Length": "0", "Content-Range": f"bytes */{size}"}, b"")
                    if s2 == 308:
                        rng = h2.get("range")
                        sent = int(rng.split("-")[1]) + 1 if rng else 0
                        break
                    continue
                raise UploadError(f"upload failed: {st} {body[:300]!r}")
            else:
                raise UploadError("upload failed after retries")
    raise UploadError("upload finished without a video id")
