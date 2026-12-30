"""Just enough of Google to sign in and to store files. It checks what the real one would."""
import base64
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlsplit


class FakeGoogle(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.files = {}  # id: everything about it, with its content as bytes
        self.uploads = {}
        self.codes = {}
        self.keys = {"key-0"}
        self.log = []  # (method, path) of every request
        self.failures = []  # (method, part of the path, status) that go wrong once, in this order
        self.spoil = False  # whether what is uploaded gets damaged on the way
        self.takes = None  # how much of a piece is kept, if not all
        self.limit = 15 * 10**9
        self.slow_checksums = 0  # how many answers about a file come without one
        self.number = 0
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.urls = {"sign_in": f"{self.url}/sign_in", "token": f"{self.url}/token", "revoke": f"{self.url}/revoke", "api": self.url}

    def agree(self, url):
        """What the browser does on Google's page. Returns the query it comes back with."""
        asked = dict(parse_qsl(urlsplit(url).query))
        assert asked["scope"] == "https://www.googleapis.com/auth/drive.file"
        assert asked["access_type"] == "offline" and asked["code_challenge_method"] == "S256"
        self.codes["code-1"] = asked
        return {"state": asked["state"], "code": "code-1"}

    def next_id(self):
        self.number += 1
        return f"file-{self.number}"

    def backups(self):
        return {i: f for i, f in self.files.items() if "folder" not in f["mimeType"] and not f["trashed"]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, body=None, headers=None):
        data = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Length": str(len(data)), **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, status, reason="error"):
        self.answer(status, {"error": {"code": status, "message": reason, "errors": [{"reason": reason}]}})

    def handle_any(self):
        google, url = self.server, urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        google.log.append((self.command, url.path))
        if google.failures:
            method, part, status = google.failures[0]
            if method == self.command and part in self.path:
                google.failures.pop(0)
                if status == 0:  # the connection breaks
                    self.close_connection = True
                    return self.connection.close()
                return self.refuse(status, {403: "storageQuotaExceeded"}.get(status, "error"))
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path == "/token":
            return self.token({key: values[0] for key, values in parse_qs(body.decode()).items()})
        if url.path == "/revoke":
            google.keys.clear()
            return self.answer(200, {})
        if url.path.startswith("/session/"):
            return self.piece(url.path.rpartition("/")[2], body)
        if self.headers.get("Authorization") != "Bearer access" or not google.keys:
            return self.refuse(401)
        if url.path == "/drive/v3/about":
            taken = sum(len(f["content"]) for f in google.files.values())
            return self.answer(200, {"user": {"emailAddress": "someone@example.com"},
                                     "storageQuota": {"limit": str(google.limit), "usage": str(taken)}})
        if url.path == "/upload/drive/v3/files":
            assert query["uploadType"] == "resumable"
            number = google.next_id()
            google.uploads[number] = {"about": json.loads(body), "content": b"", "size": int(self.headers["X-Upload-Content-Length"])}
            return self.answer(200, headers={"Location": f"{google.url}/session/{number}"})
        if url.path == "/drive/v3/files" and self.command == "POST":
            return self.answer(200, self.shown(self.store(google.next_id(), json.loads(body), b"")))
        if url.path == "/drive/v3/files":
            return self.listing(query)
        found = google.files.get(url.path.rpartition("/")[2])
        if not found:
            return self.refuse(404, "notFound")
        if self.command == "DELETE":
            del google.files[found["id"]]
            return self.answer(204)
        self.answer(200, found["content"] if query.get("alt") == "media" else self.shown(found))

    do_GET = do_POST = do_PUT = do_DELETE = handle_any

    def token(self, form):
        google = self.server
        if form["grant_type"] == "refresh_token":
            if form["refresh_token"] not in google.keys:
                return self.answer(400, {"error": "invalid_grant"})
            return self.answer(200, {"access_token": "access", "expires_in": 3600})
        asked = google.codes.pop(form["code"], None)
        proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if not asked or proof != asked["code_challenge"] or form["redirect_uri"] != asked["redirect_uri"]:
            return self.answer(400, {"error": "invalid_grant"})
        google.keys.add("key-1")
        self.answer(200, {"access_token": "access", "expires_in": 3600, "refresh_token": "key-1", "scope": asked["scope"]})

    def store(self, number, about, content):
        self.server.files[number] = {"id": number, "mimeType": "application/x-xz", "trashed": False, "appProperties": {},
                                     **about, "content": content}
        return self.server.files[number]

    def shown(self, file):
        found = {key: value for key, value in file.items() if key != "content"}
        if "folder" not in file["mimeType"] and self.server.slow_checksums:
            self.server.slow_checksums -= 1
        elif "folder" not in file["mimeType"]:
            found |= {"size": str(len(file["content"])), "sha256Checksum": hashlib.sha256(file["content"]).hexdigest()}
        return found

    def piece(self, number, body):
        upload = self.server.uploads[number]
        span = re.fullmatch(r"bytes (?:(\d+)-(\d+)|\*)/(\d+)", self.headers["Content-Range"])
        assert int(span[3]) == upload["size"]
        if span[1]:
            assert int(span[1]) == len(upload["content"]) and int(span[2]) == int(span[1]) + len(body) - 1
            takes, self.server.takes = self.server.takes, None
            upload["content"] += body if takes is None else body[:takes]
        have = len(upload["content"])
        if have < upload["size"]:
            return self.answer(308, headers={"Range": f"bytes=0-{have - 1}"} if have else {})
        content = upload["content"][:-1] + b"?" if self.server.spoil else upload["content"]
        if number not in self.server.files:
            self.store(number, upload["about"], content)
        self.answer(200, self.shown(self.server.files[number]))

    def listing(self, query):
        asked, found = query["q"], [f for f in self.server.files.values() if not f["trashed"]]
        assert "trashed = false" in asked
        folders = "mimeType = " in asked
        found = [f for f in found if ("folder" in f["mimeType"]) == folders]
        if tag := re.search(r"key='(\w+)' and value='(\w+)'", asked):
            found = [f for f in found if f["appProperties"].get(tag[1]) == tag[2]]
        # Two at a time, to see that all pages are fetched
        start = int(query.get("pageToken", 0))
        more = {"nextPageToken": str(start + 2)} if start + 2 < len(found) else {}
        self.answer(200, {"files": [self.shown(f) for f in found[start:start + 2]], **more})


def start():
    google = FakeGoogle()
    threading.Thread(target=google.serve_forever, daemon=True).start()
    return google
