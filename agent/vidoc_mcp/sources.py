"""Turn what an agent calls "the video" into a file: an earlier upload, a link, or a path.

A container cannot open a path on the user's computer. A path inside the shared folder is
translated to the mount; for any other the agent gets a command that uploads the file.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import posixpath
import re
import shlex
import shutil
import socket
import time
import uuid
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import httpx

from . import config

VIDEO_SUFFIXES = (".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v", ".ogv")
MAX_REDIRECTS = 5
KEEP_SECONDS = 24 * 3600
HEAD_BYTES = 16
CHUNK = 1024 * 1024


class SourceError(ValueError):
    """Something the agent or its user can fix; the text says how."""


class NeedsUpload(Exception):
    """A path on the user's computer that this container cannot see."""

    def __init__(self, path: str):
        super().__init__(path)
        self.command = upload_command(path)


# --- is it a video? -------------------------------------------------------------------

def suffix_from_bytes(head: bytes) -> str | None:
    """The container format, judged by the first bytes only. None when it is not a video."""
    if head[4:8] == b"ftyp":
        return ".mov" if head[8:10] == b"qt" else ".mp4"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return ".mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".mkv"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return ".avi"
    if head[:4] == b"OggS":
        return ".ogv"
    return None


def clean_name(name: str, head: bytes) -> str:
    """The original file name, safe to pass on, ending in a suffix the apps accept."""
    name = re.split(r"[\\/]", str(name or ""))[-1]
    name = re.sub(r"[^\w .()\-]", "_", name).strip(" .")
    stem, suffix = os.path.splitext(name)
    if suffix.lower() not in VIDEO_SUFFIXES:
        stem, suffix = name, suffix_from_bytes(head) or ".mp4"
    return (stem[:100] or "video") + suffix


def check_video(head: bytes) -> None:
    if suffix_from_bytes(head) is None:
        raise SourceError("that is not a video file vidoc can read (it takes MP4, MOV, MKV, WebM, AVI, M4V and OGV)")


# --- files this service keeps for a day -----------------------------------------------

def _store() -> str:
    path = os.path.join(config.get("VIDOC_MCP_DATA"), "files")
    os.makedirs(path, exist_ok=True)
    return path


def _entry(file_id: str) -> str:
    return os.path.join(_store(), file_id)


def _read_meta(file_id: str) -> dict | None:
    try:
        with open(os.path.join(_entry(file_id), "meta.json")) as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        return None
    return meta if os.path.exists(os.path.join(_entry(file_id), "video")) else None


def _write_meta(file_id: str, meta: dict) -> None:
    with open(os.path.join(_entry(file_id), "meta.json"), "w") as handle:
        json.dump(meta, handle)


class Incoming:
    """Write a video as it arrives, stopping as soon as it is not a video or is too big."""

    def __init__(self, file_id: str):
        self.file_id = file_id
        self.folder = _entry(file_id)
        os.makedirs(self.folder, exist_ok=True)
        self.partial = os.path.join(self.folder, f"partial-{uuid.uuid4().hex}")
        self.handle = open(self.partial, "wb")
        self.limit = float(config.get("VIDOC_MAX_GB")) * 1024 ** 3
        self.size = 0
        self.head = b""
        self.checked = False

    def write(self, data: bytes) -> None:
        if not self.checked:
            self.head += data[:HEAD_BYTES]
            if len(self.head) >= HEAD_BYTES:
                check_video(self.head)
                self.checked = True
        self.size += len(data)
        if self.size > self.limit:
            raise SourceError(f"that video is larger than the {config.get('VIDOC_MAX_GB')} GB limit")
        self.handle.write(data)

    def finish(self, name: str, **meta) -> str:
        if not self.checked:
            check_video(self.head)
        self.handle.close()
        os.replace(self.partial, os.path.join(self.folder, "video"))
        name = clean_name(name, self.head)
        _write_meta(self.file_id, {"name": name, **meta})
        return name

    def abort(self) -> None:
        self.handle.close()
        if os.path.exists(self.partial):
            os.remove(self.partial)
        if not os.listdir(self.folder):
            os.rmdir(self.folder)


def purge(in_use: set[str]) -> None:
    """Delete downloads and uploads that are a day old, unless a waiting job needs them."""
    for file_id in os.listdir(_store()):
        folder = _entry(file_id)
        if file_id not in in_use and time.time() - os.path.getmtime(folder) > KEEP_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)


# --- links ----------------------------------------------------------------------------

def url_id(url: str) -> str:
    return "u" + hashlib.sha256(url.encode()).hexdigest()[:24]


def check_url(url: str) -> str:
    """The address to fetch: http(s) only, `localhost` meaning the user's computer."""
    parts = urlsplit(url)
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        raise SourceError("that link is not a valid address") from None
    if parts.scheme not in ("http", "https") or not host:
        raise SourceError("only http and https links can be fetched")
    if host == "localhost" or host == "::1" or re.fullmatch(r"127(\.\d+){3}", host):
        user = parts.netloc.rpartition("@")[0]
        netloc = (user + "@" if user else "") + "host.docker.internal" + (f":{port}" if port else "")
        parts = parts._replace(netloc=netloc)
        host = "host.docker.internal"
    try:
        found = {item[4][0].split("%")[0] for item in socket.getaddrinfo(host, port or 80)}
    except (OSError, UnicodeError):
        raise SourceError(f"cannot find the computer '{host}' - use its network address instead of its name") from None
    for address in map(ipaddress.ip_address, found):
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_link_local or address.is_unspecified or address.is_multicast:
            raise SourceError("that address is not allowed")
    return urlunsplit(parts)


def download(url: str, progress=lambda percent: None) -> tuple[str, str]:
    """(path, name) of the video behind a link, reusing the copy we have if it is unchanged."""
    file_id = url_id(url)
    known = _read_meta(file_id) or {}
    headers = {"User-Agent": "vidoc-mcp", "Accept-Encoding": "identity"}
    if known.get("etag"):
        headers["If-None-Match"] = known["etag"]
    if known.get("modified"):
        headers["If-Modified-Since"] = known["modified"]
    target = url
    try:
        with httpx.Client(timeout=60, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                target = check_url(target)
                with client.stream("GET", target, headers=headers) as answer:
                    if answer.status_code == 304 and known:
                        os.utime(_entry(file_id))
                        return os.path.join(_entry(file_id), "video"), known["name"]
                    if answer.has_redirect_location:
                        target = urljoin(target, answer.headers["location"])
                        continue
                    if answer.status_code in (401, 403):
                        raise SourceError("that link needs a login - use a share link that works without one")
                    if answer.status_code != 200:
                        raise SourceError(f"the link did not work (the server answered {answer.status_code})")
                    return _save(file_id, url, answer, progress)
            raise SourceError("that link redirects too many times")
    except httpx.HTTPError as error:
        host = urlsplit(target).hostname
        hint = (" - if the video is on another machine, use that machine's network address instead of localhost"
                if host == "host.docker.internal" else "")
        raise SourceError(f"could not fetch the video from {host} ({type(error).__name__}){hint}") from None


def _save(file_id: str, url: str, answer: httpx.Response, progress) -> tuple[str, str]:
    total = int(answer.headers.get("content-length") or 0)
    incoming = Incoming(file_id)
    try:
        for block in answer.iter_raw(CHUNK):
            incoming.write(block)
            if total:
                progress(int(100 * incoming.size / total))
        name = incoming.finish(unquote(urlsplit(url).path), etag=answer.headers.get("etag"),
                               modified=answer.headers.get("last-modified"))
    except BaseException:
        incoming.abort()
        raise
    return os.path.join(incoming.folder, "video"), name


# --- paths ----------------------------------------------------------------------------

def is_windows(path: str) -> bool:
    return bool(re.match(r"[A-Za-z]:[\\/]", path)) or path.startswith("\\\\")


def normal_path(path: str) -> tuple[str, bool]:
    """(path with forward slashes, whether case matters not) - /mnt/c/x is C:/x."""
    windows = is_windows(path)
    if windows:
        path = path.replace("\\", "/")
    wsl = re.match(r"/mnt/([A-Za-z])(/.*)?$", path)
    if wsl:
        path, windows = f"{wsl.group(1)}:{wsl.group(2) or '/'}", True
    return posixpath.normpath(path), windows


def inside_folder(path: str) -> str | None:
    """The part of `path` below the shared folder, or None when it is somewhere else."""
    folder = config.get("VIDOC_FOLDER")
    if not folder:
        return None
    (path, windows), (folder, folder_windows) = normal_path(path), normal_path(folder)
    prefix = folder.rstrip("/") + "/"
    start = path[:len(prefix)]
    if windows != folder_windows:
        return None
    same = start.casefold() == prefix.casefold() if windows else start == prefix
    return path[len(prefix):] if same else None


def in_mount(relative: str) -> str:
    """The real file for a path below the shared folder; never anything outside it."""
    mount = os.path.realpath(config.get("VIDOC_FOLDER_MOUNT"))
    path = mount
    for part in posixpath.normpath(relative or ".").split("/"):
        exact = os.path.join(path, part)
        if not os.path.exists(exact) and os.path.isdir(path):   # Windows and Mac ignore case, Linux does not
            part = next((name for name in os.listdir(path) if name.casefold() == part.casefold()), part)
        path = os.path.join(path, part)
    path = os.path.realpath(path)
    if path != mount and not path.startswith(mount + os.sep):
        raise SourceError("that path is outside the shared folder")
    return path


def users_path(path: str) -> str:
    """A file in the mount, named the way the user's computer names it."""
    folder = config.get("VIDOC_FOLDER")
    relative = os.path.relpath(path, os.path.realpath(config.get("VIDOC_FOLDER_MOUNT")))
    if is_windows(folder) and "\\" in folder:
        return folder.rstrip("\\/") + "\\" + relative.replace("/", "\\")
    return folder.rstrip("/") + "/" + relative


def upload_command(path: str) -> str:
    name = quote(re.split(r"[\\/]", path)[-1] if is_windows(path) else posixpath.basename(path))
    address = f"{config.get('VIDOC_PUBLIC_MCP_URL')}/upload?name={name}"
    if is_windows(path):
        # PowerShell expands $ and ` inside double quotes
        quoted = "'" + path.replace("'", "''") + "'" if re.search(r"[$`]", path) else f'"{path}"'
        return f'curl.exe -g -T {quoted} "{address}"'
    quoted = "~/" + shlex.quote(path[2:]) if path.startswith("~/") else shlex.quote(path)
    return f"curl -g -T {quoted} {shlex.quote(address)}"


# --- the three kinds together ---------------------------------------------------------

def check(source: str) -> dict:
    """What `source` is, after every check that is quick. Raises SourceError or NeedsUpload."""
    source = str(source or "").strip().strip('"')
    if not source:
        raise SourceError("say which video: a link, a path, or the source printed by an upload")
    if source.startswith("upload:"):
        file_id = source[len("upload:"):]
        if not re.fullmatch(r"[0-9a-f]{12}", file_id) or _read_meta(file_id) is None:
            raise SourceError("that upload is gone (they are kept for a day) - upload the video again")
        return {"kind": "stored", "file": file_id, "name": _read_meta(file_id)["name"]}
    if source.lower().startswith("file://"):
        source = unquote(source[len("file://"):])
        source = source[1:] if re.match(r"/[A-Za-z]:[\\/]", source) else source
    elif re.match(r"[A-Za-z][A-Za-z0-9+.-]+://", source):
        check_url(source)
        return {"kind": "url", "url": source, "file": url_id(source),
                "name": unquote(posixpath.basename(urlsplit(source).path))}

    if source.startswith(("/", "~/")) or is_windows(source):
        relative = inside_folder(source)
        if relative is None:
            raise NeedsUpload(source)
    elif config.get("VIDOC_FOLDER"):
        relative = source.replace("\\", "/")
    else:
        raise SourceError("give the full path of the video, or a link to it")
    path = in_mount(relative)
    if not os.path.isfile(path):
        raise SourceError("there is no such file in the shared folder - list_videos shows what is there")
    with open(path, "rb") as handle:
        check_video(handle.read(HEAD_BYTES))
    if os.path.getsize(path) > float(config.get("VIDOC_MAX_GB")) * 1024 ** 3:
        raise SourceError(f"that video is larger than the {config.get('VIDOC_MAX_GB')} GB limit")
    return {"kind": "path", "path": path, "name": os.path.basename(path)}


def fetch(plan: dict, progress=lambda percent: None) -> tuple[str, str]:
    """(path, name) of the file for a plan made by check()."""
    if plan["kind"] == "url":
        return download(plan["url"], progress)
    if plan["kind"] == "stored":
        meta = _read_meta(plan["file"])
        if meta is None:
            raise SourceError("that upload is gone - upload the video again")
        return os.path.join(_entry(plan["file"]), "video"), meta["name"]
    with open(plan["path"], "rb") as handle:
        return plan["path"], clean_name(plan["path"], handle.read(HEAD_BYTES))


def list_folder(subfolder: str = "", limit: int = 50) -> list[dict]:
    root = in_mount(subfolder.replace("\\", "/"))
    if not os.path.isdir(root):
        raise SourceError("there is no such folder inside the shared folder")
    found = []
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            if name.lower().endswith(VIDEO_SUFFIXES) and os.path.isfile(path) and not os.path.islink(path):
                info = os.stat(path)
                found.append((info.st_mtime, info.st_size, path))
    return [{"path": users_path(path), "size_mb": round(size / 1e6, 1),
             "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(modified))}
            for modified, size, path in sorted(found, reverse=True)[:max(1, limit)]]
