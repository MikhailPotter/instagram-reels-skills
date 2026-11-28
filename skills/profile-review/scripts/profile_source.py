"""Optional public Instagram catalog and on-demand original post media."""
import hashlib
import os
import tempfile
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from catalog import CODE, handle, stamp
from reel_archive.archive import locate, lock, place, read_json, write_json


def client():
    try:
        import instaloader
    except ImportError as error:
        raise ValueError("Install instaloader>=4.14,<5 in the selected Python environment or use a browser inventory.") from error
    return instaloader.Instaloader(quiet=True, max_connection_attempts=1, request_timeout=20)


def empty(profile):
    return dict(profile=handle(profile), captured_at=stamp(), header={}, grids={}, coverage={},
                publications=[], account_observations=[])


def counters(post):
    # Read only fields Instagram actually returned. Some convenience properties supply defaults.
    node = post._node.get("iphone_struct") or post._node
    result = {}
    for key, fields in {
        "views": ("video_view_count", "view_count"), "plays": ("play_count",),
        "likes": ("edge_media_preview_like", "edge_liked_by", "like_count"),
        "comments": ("edge_media_to_comment", "edge_media_to_parent_comment", "comment_count"),
    }.items():
        if key == "likes" and node.get("like_and_view_counts_disabled"):
            continue
        for field in fields:
            # Polaris adapters synthesize missing legacy edge counters as zero.
            if "media_type" in node and field.startswith("edge_"):
                continue
            value = node.get(field)
            if isinstance(value, dict):
                value = value.get("count")
            if type(value) is int and value >= 0:
                result[key] = value
                break
    return result


def collect(name, start, end, feeds, limit):
    loader = client()
    from instaloader import Profile, exceptions
    data = empty(name)
    errors = (exceptions.InstaloaderException, OSError, KeyError, ValueError)
    try:
        profile = Profile.from_username(loader.context, name)
        if profile.is_private:
            data["access_issue"] = "This public catalog source cannot list a private profile."
            return data
        data["header"] = dict(name=profile.full_name, bio=profile.biography, link=profile.external_url,
                              avatar_url=profile.profile_pic_url, observed_at=data["captured_at"])
    except errors as error:
        data["access_issue"] = type(error).__name__ + ": " + str(error)
        return data
    entries = {}
    for feed in feeds:
        cover = data["coverage"][feed] = dict(start=start, end=end, complete=False)
        try:
            stream = iter(profile.get_reels() if feed == "reels" else profile.get_posts())
            unknown = 0
            for index, post in enumerate(islice(stream, limit + 1)):
                if index == limit:
                    cover["reason"] = "Listing limit reached."
                    break
                published = post.date_utc.date().isoformat()
                cover["oldest_seen"] = min(cover.get("oldest_seen", published), published)
                cover["newest_seen"] = max(cover.get("newest_seen", published), published)
                if not start <= published <= end:
                    continue
                kind = post.typename
                product = (post._node.get("iphone_struct") or post._node).get("product_type")
                if feed == "reels" or product == "clips":
                    form = "reel"
                elif kind == "GraphSidecar":
                    form = "carousel"
                elif kind == "GraphImage" or product == "feed":
                    form = "post"
                else:
                    unknown += 1
                    continue
                code = post.shortcode
                item = entries.setdefault(code, dict(code=code, published=published, format=form, observations=[]))
                if form == "reel":
                    item["format"] = form
                item["observations"].append(dict(at=data["captured_at"], window="lifetime",
                    source=f"https://www.instagram.com/{'reel' if form == 'reel' else 'p'}/{code}/",
                    values=counters(post)))
            else:
                cover["complete"] = unknown == 0
            if unknown:
                cover["unclassified"] = unknown
        except errors as error:
            cover["reason"] = type(error).__name__ + ": " + str(error)
    data["publications"] = list(entries.values())
    return data


def archived(root, name):
    data = empty(name)
    parent = root / ("@" + name)
    if not parent.is_dir() or parent.is_symlink():
        return data
    for path in sorted(parent.iterdir()):
        if path.is_symlink() or not path.is_dir() or not CODE.fullmatch(path.name.split("~")[0]):
            continue
        publication = read_json(path / "publication.json", {})
        if not publication:
            continue
        meta = publication.get("metadata", {})
        published = meta.get("published_at")
        code = publication["shortcode"]
        data["publications"].append(dict(code=code, published=published[:10] if published else None, format="reel",
            observations=[dict(at=s["observed_at"], source=s["source"], window="lifetime", values=s["metrics"])
                          for s in read_json(path / "statistics.json", []) if s["status"] == "retrieved"]))
    return data


def merge(saved, live):
    if saved["profile"] != live["profile"]:
        raise ValueError("Catalogs refer to different accounts.")
    saved_rows = {p["code"]: p for p in saved["publications"]}
    combined = {}
    for code, p in saved_rows.items():
        feed = "reels" if p["format"] == "reel" else "posts"
        cover = live["coverage"].get(feed, {})
        if not (p["published"] and cover.get("complete") and cover["start"] <= p["published"] <= cover["end"]):
            combined[code] = p
    for p in live["publications"]:
        old = saved_rows.get(p["code"], {})
        combined[p["code"]] = dict(p, published=p["published"] or old.get("published"),
                                   observations=old.get("observations", []) + p["observations"])
    return dict(live, publications=list(combined.values()),
                account_observations=saved.get("account_observations", []) + live.get("account_observations", []))


def fetch_post(root, name, code):
    if not CODE.fullmatch(code):
        raise ValueError("Invalid shortcode.")
    folder = root / ("@" + name)
    previous = locate(root, code)
    if previous and previous.parent != folder:
        raise ValueError("Archived ownership differs. Verify attribution before reusing media.")
    if previous:
        bundle = previous / "post-media"
        if bundle.is_symlink():
            raise ValueError("Expected a local post-media directory.")
        manifest = read_json(bundle / "slides.json")
        if manifest and manifest["complete"] and all(
                Path(s["file"]).name == s["file"] and not (bundle / s["file"]).is_symlink()
                and (bundle / s["file"]).is_file() for s in manifest["slides"]):
            return bundle / "slides.json"
    loader = client()
    from instaloader import Post, exceptions
    post = Post.from_shortcode(loader.context, code)
    if handle(post.owner_username) != name:
        raise ValueError("This publication has a different owner. Verify attribution before archiving.")
    bundle = place(root, code, previous, name) / "post-media"
    if bundle.is_symlink():
        raise ValueError("Expected a local post-media directory.")
    bundle.mkdir(exist_ok=True)
    with lock(bundle / ".download.lock"):
        manifest = dict(code=code, caption=post.caption, observed_at=stamp(), complete=False, slides=[])
        total = post.mediacount
        for n in range(1, total + 1):
            slide = dict(number=n)
            try:
                if post.typename == "GraphSidecar":
                    node = next(post.get_sidecar_nodes(start=n - 1, end=n - 1))
                    video = node.is_video
                    url = node.video_url if video else node.display_url
                else:
                    video = post.is_video
                    url = post.video_url if video else post.url
                slide["kind"] = "video" if video else "image"
                asset = hashlib.sha256(urlsplit(url or "").path.encode()).hexdigest()[:16]
                target = bundle / (f"{n:03d}-{asset}" + (".mp4" if video else ".jpg"))
                if target.is_symlink():
                    raise ValueError("Unexpected symlink in slide cache.")
                if not url:
                    raise ValueError("No original media URL for this slide.")
                if not target.is_file():
                    with loader.context.get_raw(url) as response, tempfile.NamedTemporaryFile(dir=bundle, delete=False) as out:
                        pending = Path(out.name)
                        try:
                            if response.headers.get("Content-Type", "").lower().startswith(("text/", "application/json")):
                                raise ValueError("Instagram returned a page instead of the original media.")
                            for chunk in response.iter_content(128 * 1024):
                                out.write(chunk)
                            out.flush()
                            if not out.tell():
                                raise ValueError("Empty slide.")
                            os.replace(pending, target)
                        finally:
                            pending.unlink(missing_ok=True)
                slide["file"] = target.name
            except (StopIteration, TypeError, KeyError, OSError, ValueError, exceptions.InstaloaderException) as error:
                slide["unavailable"] = str(error) or "Original slide unavailable."
            manifest["slides"].append(slide)
        manifest["complete"] = total > 0 and all("file" in s for s in manifest["slides"])
        write_json(bundle / "slides.json", manifest)
    return bundle / "slides.json"
