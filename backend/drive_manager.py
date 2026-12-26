"""Google Drive storage, queue and delivery.

Folder layout under the root folder (GDRIVE_ROOT_FOLDER_ID), created automatically:
    Assets/Characters  Assets/Backgrounds  Assets/Audio
    Episode_Input/      (queue of episode JSON files)
    Completed_Episodes/ Completed_Shorts/  Logs/

Auth (env vars, first match wins):
    GDRIVE_OAUTH_JSON           {"client_id": "...", "client_secret": "...", "refresh_token": "..."}   (recommended)
    GDRIVE_SERVICE_ACCOUNT_JSON service-account key JSON (only works with Shared Drives: SAs have no storage quota)
"""
from __future__ import annotations

import io
import json
import logging
import mimetypes
import os
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger("anime.drive")

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER_MIME = "application/vnd.google-apps.folder"
STRUCTURE = {
    "assets": "Assets",
    "characters": "Assets/Characters",
    "backgrounds": "Assets/Backgrounds",
    "audio": "Assets/Audio",
    "input": "Episode_Input",
    "episodes": "Completed_Episodes",
    "shorts": "Completed_Shorts",
    "logs": "Logs",
}
FIELDS = "id,name,mimeType,size,createdTime,modifiedTime,parents,webViewLink"


class DriveError(RuntimeError):
    pass


class DriveManager:
    def __init__(self, root_folder_id: str, credentials=None):
        from googleapiclient.discovery import build  # type: ignore

        if not root_folder_id:
            raise DriveError("GDRIVE_ROOT_FOLDER_ID is not set")
        self.root = root_folder_id
        self.creds = credentials or self.credentials_from_env()
        self.service = build("drive", "v3", credentials=self.creds, cache_discovery=False)
        self.folders: Dict[str, str] = {}

    # ------------------------------------------------------------------ auth
    @staticmethod
    def credentials_from_env():
        oauth = os.environ.get("GDRIVE_OAUTH_JSON", "").strip()
        sa = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
        if oauth:
            from google.oauth2.credentials import Credentials  # type: ignore
            from google.auth.transport.requests import Request  # type: ignore

            data = json.loads(oauth)
            if "installed" in data or "web" in data:
                raise DriveError("GDRIVE_OAUTH_JSON must contain client_id, client_secret and refresh_token "
                                 "(run backend/get_refresh_token.py), not the raw client secret file.")
            creds = Credentials(None, refresh_token=data["refresh_token"], client_id=data["client_id"],
                                client_secret=data["client_secret"], token_uri="https://oauth2.googleapis.com/token",
                                scopes=SCOPES)
            try:
                creds.refresh(Request())
            except Exception as exc:  # noqa: BLE001
                raise DriveError(f"OAuth refresh failed ({exc}). If your consent screen is in 'Testing' mode the "
                                 "refresh token expires after 7 days: publish the app and create a new token.") from exc
            return creds
        if sa:
            from google.oauth2 import service_account  # type: ignore

            return service_account.Credentials.from_service_account_info(json.loads(sa), scopes=SCOPES)
        raise DriveError("No Drive credentials: set GDRIVE_OAUTH_JSON (or GDRIVE_SERVICE_ACCOUNT_JSON).")

    @classmethod
    def from_env(cls) -> "DriveManager":
        return cls(os.environ.get("GDRIVE_ROOT_FOLDER_ID", "").strip())

    # ------------------------------------------------------------------ low level
    def _exec(self, request, retries: int = 6):
        from googleapiclient.errors import HttpError  # type: ignore

        for attempt in range(retries):
            try:
                return request.execute(num_retries=2)
            except HttpError as e:
                status = getattr(e.resp, "status", 0)
                body = e.content.decode("utf-8", "replace") if isinstance(e.content, bytes) else str(e)
                if "storageQuotaExceeded" in body and "Service Accounts" in body:
                    raise DriveError("Service accounts have no Drive storage. Use GDRIVE_OAUTH_JSON (see README).") from e
                if status in (403, 429, 500, 502, 503, 504) and ("rateLimit" in body or status != 403) and attempt < retries - 1:
                    wait = min(60, 2 ** attempt)
                    log.warning("Drive API %s, retrying in %ss", status, wait)
                    time.sleep(wait)
                    continue
                raise DriveError(f"Drive API error {status}: {body[:500]}") from e
            except (socket.timeout, ConnectionError, TimeoutError) as e:
                if attempt == retries - 1:
                    raise
                time.sleep(2 ** attempt)

    @staticmethod
    def _q(value: str) -> str:
        return value.replace("\\", "\\\\").replace("'", "\\'")

    def list_folder(self, folder_id: str, folders_only: bool = False, name: Optional[str] = None) -> List[Dict[str, Any]]:
        q = [f"'{folder_id}' in parents", "trashed = false"]
        if folders_only:
            q.append(f"mimeType = '{FOLDER_MIME}'")
        if name:
            q.append(f"name = '{self._q(name)}'")
        out, token = [], None
        while True:
            resp = self._exec(self.service.files().list(
                q=" and ".join(q), fields=f"nextPageToken, files({FIELDS})", pageSize=1000, pageToken=token,
                orderBy="createdTime", supportsAllDrives=True, includeItemsFromAllDrives=True))
            out.extend(resp.get("files", []))
            token = resp.get("nextPageToken")
            if not token:
                return out

    def ensure_folder(self, name: str, parent: str) -> str:
        found = self.list_folder(parent, folders_only=True, name=name)
        if found:
            return found[0]["id"]
        meta = {"name": name, "mimeType": FOLDER_MIME, "parents": [parent]}
        return self._exec(self.service.files().create(body=meta, fields="id", supportsAllDrives=True))["id"]

    def ensure_structure(self) -> Dict[str, str]:
        if self.folders:
            return self.folders
        cache: Dict[str, str] = {"": self.root}
        for key, path in STRUCTURE.items():
            parent = ""
            for part in path.split("/"):
                cur = f"{parent}/{part}".strip("/")
                if cur not in cache:
                    cache[cur] = self.ensure_folder(part, cache[parent])
                parent = cur
            self.folders[key] = cache[path]
        return self.folders

    # ------------------------------------------------------------------ transfer
    def download(self, file_id: str, dest: str | Path) -> Path:
        from googleapiclient.http import MediaIoBaseDownload  # type: ignore

        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = self.service.files().get_media(fileId=file_id, supportsAllDrives=True)
        with io.FileIO(str(dest), "wb") as fh:
            dl = MediaIoBaseDownload(fh, req, chunksize=32 * 1024 * 1024)
            done = False
            while not done:
                _, done = dl.next_chunk(num_retries=5)
        return dest

    def upload(self, path: str | Path, folder_id: str, name: Optional[str] = None, replace: bool = True) -> Dict[str, Any]:
        from googleapiclient.http import MediaFileUpload  # type: ignore

        path = Path(path)
        name = name or path.name
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if replace:
            for f in self.list_folder(folder_id, name=name):
                self.delete(f["id"])
        media = MediaFileUpload(str(path), mimetype=mime, resumable=True, chunksize=16 * 1024 * 1024)
        req = self.service.files().create(body={"name": name, "parents": [folder_id]}, media_body=media,
                                          fields=FIELDS, supportsAllDrives=True)
        resp = None
        last = -1
        while resp is None:
            status, resp = req.next_chunk(num_retries=5)
            if status:
                pct = int(status.progress() * 100)
                if pct // 20 != last // 20:
                    log.info("Uploading %s: %d%%", name, pct)
                last = pct
        log.info("Uploaded %s (%.1f MB) -> %s", name, path.stat().st_size / 1e6, resp.get("webViewLink", resp["id"]))
        return resp

    def delete(self, file_id: str) -> None:
        self._exec(self.service.files().delete(fileId=file_id, supportsAllDrives=True))

    def rename(self, file_id: str, new_name: str) -> None:
        self._exec(self.service.files().update(fileId=file_id, body={"name": new_name}, supportsAllDrives=True))

    def get_meta(self, file_id: str) -> Dict[str, Any]:
        return self._exec(self.service.files().get(fileId=file_id, fields=FIELDS, supportsAllDrives=True))

    # ------------------------------------------------------------------ app logic
    def queued_episodes(self) -> List[Dict[str, Any]]:
        folders = self.ensure_structure()
        files = self.list_folder(folders["input"])
        return [f for f in files if f["name"].lower().endswith((".json", ".txt")) and not f["name"].startswith("FAILED_")]

    def download_assets(self, dest_dir: str | Path, needed_names: Optional[set] = None) -> int:
        """Download asset files. If needed_names is given (lower-case stems/names), only those."""
        folders = self.ensure_structure()
        dest = Path(dest_dir)
        count = 0
        seen = set()
        for key in ("characters", "backgrounds", "audio", "assets"):
            for f in self.list_folder(folders[key]):
                if f["mimeType"] == FOLDER_MIME or f["id"] in seen:
                    continue
                seen.add(f["id"])
                stem = f["name"].split(".")[0].lower()  # "Hero.face.json" -> "hero"
                if needed_names is not None and stem not in needed_names and f["name"].lower() not in needed_names:
                    continue
                target = dest / key / f["name"]
                if target.exists() and str(target.stat().st_size) == str(f.get("size")):
                    continue
                self.download(f["id"], target)
                count += 1
        log.info("Downloaded %d asset file(s)", count)
        return count

    def quota(self) -> Dict[str, int]:
        about = self._exec(self.service.about().get(fields="storageQuota"))
        q = about.get("storageQuota", {})
        return {"limit": int(q.get("limit", 0) or 0), "usage": int(q.get("usage", 0) or 0)}

    def ensure_free_space(self, bytes_needed: int, auto_prune: bool) -> None:
        q = self.quota()
        if not q["limit"]:
            return
        free = q["limit"] - q["usage"]
        log.info("Drive free space: %.2f GB (need %.2f GB)", free / 1e9, bytes_needed / 1e9)
        if free >= bytes_needed:
            return
        if not auto_prune:
            raise DriveError(f"Not enough Drive space ({free / 1e9:.2f} GB free). Delete old renders or set AUTO_PRUNE_OLD=true.")
        folders = self.ensure_structure()
        old = self.list_folder(folders["episodes"]) + self.list_folder(folders["shorts"])
        old.sort(key=lambda f: f.get("createdTime", ""))
        for f in old:
            if free >= bytes_needed:
                break
            log.warning("Auto-prune: deleting old output %s", f["name"])
            self.delete(f["id"])
            free += int(f.get("size", 0) or 0)

    def cleanup_logs(self, keep: int = 20) -> None:
        folders = self.ensure_structure()
        logs = self.list_folder(folders["logs"])
        for f in logs[:-keep] if len(logs) > keep else []:
            self.delete(f["id"])
