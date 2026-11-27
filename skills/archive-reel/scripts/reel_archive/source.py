"""Resolve an Instagram Reel, read its available counters and validate its media."""

import io
import json
import math
import re
import subprocess
import tempfile
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SourceError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
_HANDLE = r"[A-Za-z0-9_.]{1,30}"
_CODE = r"[A-Za-z0-9_-]{1,64}"
_DIRECT = re.compile(rf"/(?:(?!share/){_HANDLE}/)?reels?/({_CODE})/?")
_SHARE = re.compile(rf"/share/(?:reel/)?{_CODE}/?")


def _parts(url):
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f\\]", url):
        raise SourceError("invalid_url", "Supply an HTTPS Instagram Reel URL.")
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname in _HOSTS
                and parts.username is None and parts.password is None
                and parts.port in (443, None)):
            return parts
    except ValueError:
        pass
    raise SourceError("invalid_url", "Supply an HTTPS Instagram Reel URL.")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _share_target(url):
    # Inspect Location before any next request. Never send the user's cookies.
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=20):
            pass
    except HTTPError as error:
        with error:
            if error.code in (301, 302, 303, 307, 308) and error.headers.get("Location"):
                return urljoin(url, error.headers["Location"])
            raise _source_error(str(error)) from None
    except (URLError, OSError):
        raise SourceError("network_error", "Could not connect to Instagram to resolve the share link.") from None
    raise SourceError("unavailable", "Instagram did not resolve the share link. Open it and copy the Reel URL.")


def canonical(url: str) -> tuple[str, str]:
    """Return the case-sensitive shortcode and stable URL, dropping tracking data."""
    for _ in range(5):
        parts = _parts(url)
        match = _DIRECT.fullmatch(parts.path)
        if match and match[1] != "audio":
            return match[1], f"https://www.instagram.com/reel/{match[1]}/"
        if parts.path.startswith("/accounts/login"):
            raise SourceError("login_required", "Instagram directed the share link to sign-in. Copy the direct Reel URL.")
        if not _SHARE.fullmatch(parts.path):
            raise SourceError("invalid_url", "Supply a link to a single Instagram Reel.")
        url = _share_target(f"https://www.instagram.com{parts.path}")
    raise SourceError("unavailable", "The share link redirected too many times. Copy the direct Reel URL.")


def _source_error(message):
    summary = message.lower()
    if any(part in summary for part in ("timed out", "resolve host", "name resolution",
                                        "network is unreachable", "connection refused", "connection reset")):
        return SourceError("network_error", "Could not connect to Instagram. Retry when the network is available.")
    if "429" in summary or "too many requests" in summary:
        return SourceError("rate_limited", "Instagram rate-limited this request. Try again later.")
    if "not available" in summary or "empty media response" in summary or "404" in summary:
        return SourceError("unavailable", "Instagram did not return this Reel. Check that the link is accessible.")
    if any(part in summary for part in ("login required", "log in", "sign in", "login page", "registered users",
                                        "401 unauthorized", "must be logged", "private account")):
        return SourceError("login_required", "Instagram requires sign-in for this Reel.")
    if "ffmpeg" in summary and ("not installed" in summary or "not found" in summary):
        return SourceError("dependency_missing", "Install FFmpeg to combine the downloaded video and audio.")
    return SourceError("unavailable", "Instagram or yt-dlp could not retrieve this Reel.")


def _handle(value):
    if isinstance(value, dict):
        value = value.get("username")
    if isinstance(value, str):
        value = value.removeprefix("@")
        if re.fullmatch(_HANDLE, value):
            return value
    return None


def _count(*values):
    for value in values:
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
            return int(value)
    return None


def _publication_date(info):
    if type(info.get("timestamp")) in (float, int):
        try:
            return datetime.fromtimestamp(info["timestamp"], timezone.utc).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            pass
    try:
        return datetime.strptime(info["upload_date"], "%Y%m%d").date().isoformat()
    except (TypeError, ValueError, KeyError):
        return None


def _record(info):
    # Instagram's uploader is a display name and uploader_id is often a numeric PK.
    author = _handle(info.get("owner")) or _handle(info.get("channel"))
    if not author:
        older_id = _handle(info.get("uploader_id"))
        if older_id and not older_id.isdecimal():
            author = older_id
    seen = {author.lower()} if author else set()
    coauthors = []
    for key in ("coauthor_producers", "coauthors"):
        entries = info.get(key)
        for entry in entries if isinstance(entries, list) else ():
            handle = _handle(entry)
            if handle and handle.lower() not in seen:
                seen.add(handle.lower())
                coauthors.append(handle)
    # yt-dlp's has_audio describes stream availability. Removal requires a platform flag.
    removal_flags = [info[key] for key in ("audio_removed", "is_audio_removed")
                     if isinstance(info.get(key), bool)]
    return {
        "metadata": {
            "author": author,
            "coauthors": coauthors,
            "caption": info.get("description") if isinstance(info.get("description"), str) else None,
            "published_at": _publication_date(info),
            "audio_removed": any(removal_flags) if removal_flags else None,
        },
        "metrics": {
            "views": _count(info.get("view_count"), info.get("video_view_count")),
            "plays": _count(info.get("play_count"), info.get("ig_play_count")),
            "likes": _count(info.get("like_count")),
            "comments": _count(info.get("comment_count")),
            "shares": _count(info.get("share_count"), info.get("reshare_count")),
            "reposts": _count(info.get("repost_count")),
            "saves": _count(info.get("save_count")),
        },
    }


def probe(path: Path) -> dict:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", "-i", str(path.resolve())],
            capture_output=True, check=True, timeout=45,
        )
    except FileNotFoundError:
        raise SourceError("dependency_missing", "Install FFmpeg, including ffprobe, to validate video files.") from None
    except (subprocess.SubprocessError, OSError):
        raise SourceError("invalid_media", "ffprobe could not read the video file.") from None
    try:
        data = json.loads(result.stdout)
        streams = data["streams"]
        video = next(s for s in streams if s.get("codec_type") == "video"
                     and not s.get("disposition", {}).get("attached_pic"))
        for value in (data.get("format", {}).get("duration"), video.get("duration")):
            try:
                duration = float(value)
            except (ValueError, TypeError):
                continue
            if math.isfinite(duration) and duration > 0:
                break
        else:
            raise ValueError
        if not video.get("width") or not video.get("height"):
            raise ValueError
    except (ValueError, TypeError, KeyError, StopIteration):
        raise SourceError("invalid_media", "The file has no usable video stream with a positive duration.") from None
    return {"duration": duration, "width": video["width"], "height": video["height"],
            "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


_RAW_FIELDS = ("coauthor_producers", "coauthors", "play_count", "ig_play_count", "video_view_count",
               "share_count", "reshare_count", "repost_count", "save_count", "audio_removed", "is_audio_removed")


class _QuietLog:
    # Provider messages can contain signed media URLs and session information.
    def debug(self, message):
        pass

    warning = error = debug


def _from_module(url, temp, cookies, download, ipv4):
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.instagram import InstagramIE
    from yt_dlp.utils import DownloadError

    class ReelIE(InstagramIE):
        # The standard extractor drops coauthor usernames and several counters.
        def _extract_product(self, product_info, *args, **kwargs):
            info = super()._extract_product(product_info, *args, **kwargs)
            raw = product_info[0] if isinstance(product_info, list) else product_info
            info.update({k: raw[k] for k in _RAW_FIELDS if k in raw})
            info["owner"] = _handle(raw.get("user"))
            return info

    paths = []
    options = {
        "paths": {"home": str(temp)}, "outtmpl": "media.%(ext)s", "merge_output_format": "mp4",
        "logger": _QuietLog(), "quiet": True, "noprogress": True, "cachedir": False,
        "noplaylist": True, "socket_timeout": 25, "retries": 1, "fragment_retries": 1,
        "extractor_retries": 1, "post_hooks": [paths.append], "ignore_no_formats_error": not download,
    }
    if ipv4:
        options["source_address"] = "0.0.0.0"
    try:
        with YoutubeDL(options, auto_init=False) as ydl:
            if cookies is not None:
                try:
                    # Load into the in-memory jar. No output cookiefile is configured.
                    # yt-dlp prints malformed cookie lines, including their values, to stderr.
                    with io.StringIO() as diagnostics, redirect_stderr(diagnostics):
                        ydl.cookiejar.load(filename=str(cookies))
                        if diagnostics.tell():
                            raise ValueError("malformed cookie file")
                except (OSError, ValueError):
                    raise SourceError("invalid_cookies", "Could not read the supplied Netscape cookies file.") from None
            extractor = ReelIE()
            ydl.add_info_extractor(extractor)
            info = ydl.extract_info(url, download=download, ie_key=extractor.ie_key())
    except DownloadError as error:
        raise _source_error(str(error)) from None
    if not isinstance(info, dict) or info.get("_type") == "playlist" or len(paths) > 1:
        raise SourceError("unavailable", "Instagram did not return a single Reel.")
    return info, paths[0] if paths else None


def _from_cli(url, temp, cookies, download, ipv4):
    if cookies is not None:
        raise SourceError("dependency_missing", "Install yt-dlp in this Python environment to use a cookies file.")
    fields = ("id,filepath,channel,owner,uploader_id,description,timestamp,upload_date,"
              "view_count,like_count,comment_count," + ",".join(_RAW_FIELDS))
    when = "after_move" if download else "video"
    command = ["yt-dlp", "--ignore-config", "--no-plugin-dirs", "--no-cache-dir", "--no-playlist",
               "--no-progress", "--socket-timeout", "25", "--retries", "1", "--extractor-retries", "1",
               "--fragment-retries", "1", "--merge-output-format", "mp4", "-P", str(temp), "-o", "media.%(ext)s",
               "--print", f"{when}:%(.{{{fields}}})j"]
    command.extend(["--no-simulate"] if download else ["--skip-download", "--ignore-no-formats-error"])
    if ipv4:
        command.append("--force-ipv4")
    try:
        result = subprocess.run([*command, "--", url], capture_output=True, timeout=300)
    except FileNotFoundError:
        raise SourceError("dependency_missing", "Install yt-dlp to retrieve Instagram Reels.") from None
    except subprocess.TimeoutExpired:
        raise SourceError("network_error", "The Instagram request timed out.") from None
    if result.returncode:
        raise _source_error(result.stderr.decode(errors="replace"))
    try:
        info = json.loads(result.stdout)
        return info, info.get("filepath") if download else None
    except (ValueError, AttributeError):
        raise SourceError("unavailable", "yt-dlp did not return one Reel record.") from None


def fetch(url: str, stage: Path, cookies: Path | None = None, *, download: bool = True) -> dict:
    code, stable_url = canonical(url)
    stage = Path(stage).resolve()
    stage.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage) as name:
        temp = Path(name)
        try:
            import yt_dlp  # noqa: F401
        except ModuleNotFoundError as error:
            if error.name != "yt_dlp":
                raise SourceError("dependency_missing", "Repair the yt-dlp Python installation.") from None
            extract = _from_cli
        else:
            extract = _from_module
        try:
            info, filename = extract(stable_url, temp, cookies, download, False)
        except SourceError as error:
            if error.kind != "network_error":
                raise
            info, filename = extract(stable_url, temp, cookies, download, True)
        if info.get("id") != code:
            raise SourceError("unavailable", "Instagram returned a different publication.")
        record = _record(info)
        record["media"] = None
        if download:
            path = Path(filename) if filename else None
            if not path or not path.is_file() or path.resolve().parent != temp or path.is_symlink():
                raise SourceError("invalid_media", "yt-dlp did not produce a final video file.")
            probe(path)
            final = stage / path.name
            path.replace(final)
            record["media"] = str(final)
        return record
