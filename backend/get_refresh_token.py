"""One-time helper: get a Google Drive refresh token for the GDRIVE_OAUTH_JSON GitHub secret.

Usage (on your own computer, standard library only):
    python backend/get_refresh_token.py --client-id XXX.apps.googleusercontent.com --client-secret YYY

Your OAuth client must list  http://127.0.0.1:8765/  under "Authorized redirect URIs"
(Web client), or be a "Desktop app" client. The script prints the JSON to paste into the secret.
"""
from __future__ import annotations

import argparse
import http.server
import json
import secrets
import urllib.parse
import urllib.request
import webbrowser

SCOPE = "https://www.googleapis.com/auth/drive"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client-id", required=True)
    ap.add_argument("--client-secret", required=True)
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    redirect = f"http://127.0.0.1:{a.port}/"
    state = secrets.token_urlsafe(16)
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": a.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in qs.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Done - you can close this tab and return to the terminal.</h2>")

        def log_message(self, *args):
            pass

    print("Opening browser for Google sign-in...\nIf it does not open, visit:\n" + url)
    webbrowser.open(url)
    srv = http.server.HTTPServer(("127.0.0.1", a.port), Handler)
    while "code" not in result and "error" not in result:
        srv.handle_request()
    if result.get("error") or result.get("state") != state:
        raise SystemExit(f"Authorization failed: {result}")
    body = urllib.parse.urlencode({"code": result["code"], "client_id": a.client_id, "client_secret": a.client_secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=body)) as r:
        tok = json.loads(r.read())
    if "refresh_token" not in tok:
        raise SystemExit(f"No refresh_token returned: {tok}")
    print("\nPaste this into the GitHub secret GDRIVE_OAUTH_JSON:\n")
    print(json.dumps({"client_id": a.client_id, "client_secret": a.client_secret, "refresh_token": tok["refresh_token"]}))


if __name__ == "__main__":
    main()
