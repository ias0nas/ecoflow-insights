"""The few things this needs from Google Drive: signing in, and storing, listing and deleting its own files.

The permission asked for (drive.file) only covers files this app made. Google does not show it any others.
"""
import base64
import hashlib
import http.client
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

# These say which app is asking, not who is using it. For a program on someone's own computer they cannot be kept
# secret, and Google does not expect it: https://developers.google.com/identity/protocols/oauth2#installed
CLIENT_ID = os.environ.get("ECOFLOW_GOOGLE_ID", "965015922104-vjgmh0fosnl9cu88h733hm4rbtrn530e.apps.googleusercontent.com")
CLIENT_SECRET = os.environ.get("ECOFLOW_GOOGLE_SECRET", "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")

SCOPE = "https://www.googleapis.com/auth/drive.file"
URLS = {
    "sign_in": "https://accounts.google.com/o/oauth2/v2/auth",
    "token": "https://oauth2.googleapis.com/token",
    "revoke": "https://oauth2.googleapis.com/revoke",
    "api": "https://www.googleapis.com",
}
FOLDER = "application/vnd.google-apps.folder"
FIELDS = "id,name,size,sha256Checksum,appProperties"
CHUNK = 8 * 1024 * 1024  # Google wants a multiple of 256 KB
TRIES = 5
TIMEOUT = 60


class DriveError(Exception):
    """Something Google said no to. The message is for the user."""


class Offline(DriveError):
    """No answer, or one that says to try again later."""


class NoAccess(DriveError):
    """The connection was ended, here or in the Google account."""


class NotFound(DriveError):
    pass


class _Expired(DriveError):
    """The short-lived access ran out. That is normal, and says nothing about the connection."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would take the user's key along to wherever it leads. While uploading, "308" means "go on"."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(NoRedirects)


def _explain(status, body):
    try:
        error = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        error = {}
    if isinstance(error, str):  # the sign-in service answers in another form than the rest
        return NoAccess("Google no longer accepts the connection. Please connect again.") if error == "invalid_grant" \
            else DriveError(f"Google refused to sign in ({error}).")
    reasons = {e.get("reason") for e in error.get("errors", [])}
    if status == 401:
        return _Expired("Google Drive did not accept the sign-in.")
    if "storageQuotaExceeded" in reasons:
        return DriveError("Your Google Drive is full. Make some room, or keep fewer backups.")
    if status == 404:
        return NotFound("This is no longer in your Google Drive.")
    if status == 429 or status >= 500 or reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
        return Offline("Google Drive is busy.")
    return DriveError(f"Google Drive refused: {error.get('message') or f'error {status}'}")


def _send(method, url, data=None, headers=None, stream=False):
    """Returns (status, headers, body). With stream, the open answer instead of its body."""
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        try:
            answer = _opener.open(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as error:
            with error:
                if error.code == 308:
                    return 308, error.headers, b""
                raise _explain(error.code, error.read()) from None
        if stream:
            return answer.status, answer.headers, answer
        with answer:
            return answer.status, answer.headers, answer.read()
    except (OSError, http.client.HTTPException) as error:
        raise Offline("Google could not be reached. Is this computer online?") from error


def _patiently(call):
    """Try again a few times if the connection is bad. Only for what may safely happen twice."""
    for attempt in range(TRIES):
        try:
            return call()
        except Offline:
            if attempt == TRIES - 1:
                raise
            time.sleep(2 ** attempt)


def available():
    return bool(CLIENT_ID)


def sign_in(redirect):
    """The address of Google's own page to agree on, and what is needed to finish afterwards."""
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {"client_id": CLIENT_ID, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
             "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
             "access_type": "offline", "prompt": "consent"}  # so that Google gives lasting access every time
    return f"{URLS['sign_in']}?{urllib.parse.urlencode(query)}", state, verifier


def _token(**fields):
    data = urllib.parse.urlencode({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, **fields}).encode()
    return json.loads(_send("POST", URLS["token"], data)[2])


def finish_sign_in(code, verifier, redirect):
    """Returns the lasting key to the user's Drive."""
    answer = _token(grant_type="authorization_code", code=code, code_verifier=verifier, redirect_uri=redirect)
    if SCOPE not in answer.get("scope", "").split() or "refresh_token" not in answer:
        raise DriveError("Google did not give permission to store files. Please connect again and allow it.")
    return answer["refresh_token"]


class Drive:
    def __init__(self, key):
        self._key = key
        self._access, self._until = None, 0.0

    def _headers(self):
        if not self._access or time.time() >= self._until:  # the other clock stands still while the Mac sleeps
            answer = _patiently(lambda: _token(grant_type="refresh_token", refresh_token=self._key))
            self._access = answer["access_token"]
            self._until = time.time() + answer.get("expires_in", 3600) - 300
        return {"Authorization": f"Bearer {self._access}"}

    def _api(self, method, path, query=None, body=None, headers=None, stream=False):
        url = URLS["api"] + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = None if body is None else json.dumps(body).encode()
        kind = {} if body is None else {"Content-Type": "application/json; charset=UTF-8"}
        try:
            return _send(method, url, data, {**self._headers(), **kind, **(headers or {})}, stream)
        except _Expired:  # once more with new access. If the connection itself has ended, asking for that says so.
            self._access = None
            return _send(method, url, data, {**self._headers(), **kind, **(headers or {})}, stream)

    def about(self):
        """Whose Drive this is, and its space in bytes. The limit is None if there is none."""
        fields = "user(emailAddress),storageQuota(limit,usage)"
        found = json.loads(_patiently(lambda: self._api("GET", "/drive/v3/about", {"fields": fields}))[2])
        quota = found.get("storageQuota", {})
        return {"account": found.get("user", {}).get("emailAddress"), "taken": int(quota.get("usage", 0)),
                "limit": int(quota["limit"]) if "limit" in quota else None}

    def files(self, query="mimeType != '" + FOLDER + "'"):
        """Everything this app made that is not in the bin."""
        found, page = [], None
        while True:
            asked = {"q": f"trashed = false and {query}", "fields": f"nextPageToken,files({FIELDS})", "pageSize": 1000,
                     "spaces": "drive", **({"pageToken": page} if page else {})}
            answer = json.loads(_patiently(lambda: self._api("GET", "/drive/v3/files", asked))[2])
            found += answer.get("files", [])
            page = answer.get("nextPageToken")
            if not page:
                return found

    def folder(self, known, name, tag):
        """The id of the folder for this tag. It is made again if the user deleted it."""
        if known:
            try:
                asked = {"fields": "id,trashed"}
                found = json.loads(_patiently(lambda: self._api("GET", f"/drive/v3/files/{known}", asked))[2])
                if not found.get("trashed"):
                    return known
            except NotFound:
                pass
        key, value = next(iter(tag.items()))
        for found in self.files(f"mimeType = '{FOLDER}' and appProperties has {{ key='{key}' and value='{value}' }}"):
            return found["id"]
        body = {"name": name, "mimeType": FOLDER, "appProperties": tag}
        return json.loads(self._api("POST", "/drive/v3/files", {"fields": "id"}, body)[2])["id"]

    def upload(self, path, name, folder, properties, progress=lambda part: None):
        """Store a file in pieces, so that a bad connection only costs the last piece."""
        size = path.stat().st_size
        start = lambda: self._api("POST", "/upload/drive/v3/files", {"uploadType": "resumable", "fields": FIELDS},
                                  {"name": name, "parents": [folder], "appProperties": properties},
                                  {"X-Upload-Content-Type": "application/x-xz", "X-Upload-Content-Length": str(size)})
        where = _patiently(start)[1]["Location"]
        sent, failed, ask = 0, 0, False
        with open(path, "rb") as file:
            while True:
                file.seek(sent)
                piece = b"" if ask else file.read(CHUNK)  # after a failure, first ask what has arrived
                try:
                    span = f"bytes {sent}-{sent + len(piece) - 1}/{size}" if piece else f"bytes */{size}"
                    status, headers, body = _send("PUT", where, piece, {"Content-Range": span})
                except Offline:
                    failed, ask = failed + 1, True
                    if failed == TRIES:
                        raise
                    time.sleep(2 ** (failed - 1))
                    continue
                if status != 308:
                    return self._with_checksum(json.loads(body))
                arrived = int(headers["Range"].rpartition("-")[2]) + 1 if headers["Range"] else 0
                if arrived > sent:
                    failed = 0
                elif not ask:  # it took nothing, without saying why
                    failed += 1
                    if failed == TRIES:
                        raise DriveError("Google Drive did not take the backup.")
                sent, ask = arrived, False
                progress(sent / size)

    def _with_checksum(self, file):
        """Google may need a moment to work it out. Without it nobody can tell whether the file is whole."""
        for attempt in range(TRIES):
            if "sha256Checksum" in file:
                break
            time.sleep(2 ** attempt)
            asked = {"fields": FIELDS}
            file = json.loads(_patiently(lambda: self._api("GET", f"/drive/v3/files/{file['id']}", asked))[2])
        return file

    def download(self, file_id, target, progress=lambda part: None):
        """Fetch a file, and check that it arrived whole."""
        known = json.loads(_patiently(lambda: self._api("GET", f"/drive/v3/files/{file_id}", {"fields": FIELDS}))[2])
        digest, got, size = hashlib.sha256(), 0, int(known["size"])
        answer = _patiently(lambda: self._api("GET", f"/drive/v3/files/{file_id}", {"alt": "media"}, stream=True))[2]
        try:
            with answer, open(target, "wb") as file:
                while piece := answer.read(1024 * 1024):
                    file.write(piece)
                    digest.update(piece)
                    got += len(piece)
                    progress(got / size)
        except http.client.HTTPException as error:
            raise Offline("The download was interrupted. Please try again.") from error
        if digest.hexdigest() != known["sha256Checksum"]:
            raise Offline("The download was not complete. Please try again.")

    def delete(self, file_id):
        """At once and for good: in the bin it would still take up space."""
        try:
            _patiently(lambda: self._api("DELETE", f"/drive/v3/files/{file_id}"))
        except NotFound:
            pass  # someone else was first

    def disconnect(self):
        _send("POST", URLS["revoke"], urllib.parse.urlencode({"token": self._key}).encode())
