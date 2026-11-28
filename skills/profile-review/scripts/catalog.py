"""Snapshot identities, UTC periods, comparable observations and publication sampling."""
import re
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from statistics import median
from urllib.parse import urlsplit

FORMATS = ("reel", "post", "carousel")
SECTIONS = ("profile", "grid", "reels-grid", "post-stats", "reel-stats", "post-content", "reel-content")
METRICS = ("views", "likes", "comments", "saves", "shares", "plays", "reposts", "sends", "reach",
           "watch_time_seconds", "average_watch_time_seconds")
CODE = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def handle(value):
    if "://" in value:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc.lower() not in ("instagram.com", "www.instagram.com", "m.instagram.com"):
            raise ValueError("Expected an Instagram profile URL.")
        value = url.path.strip("/")
    else:
        value = value.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", value) or value in (".", "..") or value.lower() in (
            "p", "reel", "reels", "stories", "explore", "accounts", "direct"):
        raise ValueError("Supply a profile URL or Instagram username.")
    return value.lower()


def day(value):
    return date.fromisoformat(value)


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Measurement timestamps need a time zone.")
    return dt.astimezone(timezone.utc)


def period(start, end):
    days = (day(end) - day(start)).days + 1
    if days < 1:
        raise ValueError("The end must be on or after the start.")
    return days


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rows(catalog):
    result = {}
    for row in catalog["publications"]:
        code = row["code"]
        if not CODE.fullmatch(code) or row["format"] not in FORMATS:
            raise ValueError("Invalid publication identity or format.")
        if row["published"] is not None:
            day(row["published"])
        if code in result:
            raise ValueError(f"Merge observations for duplicate publication {code}.")
        result[code] = row
    return result


def readings(row, as_of, window="lifetime"):
    latest = {}
    for obs in row.get("observations", []):
        measured = instant(obs["at"])
        if measured > as_of or obs["window"] != window:
            continue
        for key, value in obs["values"].items():
            if key not in METRICS or value is None:
                continue
            if type(value) not in (int, float) or not (0 <= value < float("inf")):
                raise ValueError(f"Invalid measurement for {key}.")
            if key not in latest or measured >= instant(latest[key]["at"]):
                latest[key] = dict(value=value, at=obs["at"], source=obs["source"], window=window,
                                   age_days=(measured.date() - day(row["published"])).days)
    return latest


def summarize(catalog, start, end, as_of, formats=FORMATS, window="lifetime", account_windows=None):
    days = period(start, end)
    if window != "lifetime":
        period(*window.split("/"))
    observed = instant(as_of)
    if account_windows is None:
        account_windows = (window,)
    pubs = []
    undated = []
    for row in rows(catalog).values():
        if row["format"] not in formats:
            continue
        if row["published"] is None:
            undated.append(row["code"])
        elif day(start) <= day(row["published"]) <= min(day(end), observed.date()):
            pubs.append(dict(code=row["code"], format=row["format"], published=row["published"],
                             age_days=(observed.date() - day(row["published"])).days,
                             metrics=readings(row, observed, window)))
    pubs.sort(key=lambda p: (p["published"], p["code"]), reverse=True)
    groups = {}
    for kind in formats:
        group = [p for p in pubs if p["format"] == kind]
        cover = catalog["coverage"].get("reels" if kind == "reel" else "posts", {})
        complete = (cover.get("complete") is True and day(cover["start"]) <= day(start)
                    and day(cover["end"]) >= day(end) and observed.date() >= day(end))
        metrics = {}
        for key in METRICS:
            values = [p["metrics"][key]["value"] for p in group if key in p["metrics"]]
            metrics[key] = dict(known=len(values), total=len(group), median=median(values) if values else None)
        groups[kind] = dict(found=len(group), complete=complete,
                            per_week=7 * len(group) / days if complete else None, metrics=metrics)
    return dict(profile=handle(catalog["profile"]), start=start, end=end, as_of=as_of,
                window=window, groups=groups, publications=pubs, undated=undated,
                account_observations=[o for o in catalog.get("account_observations", [])
                                      if o["window"] in account_windows and instant(o["at"]) <= observed])


def select(stats, family, mode, count=None, codes=()):
    pool = [r for r in stats["publications"] if (r["format"] == "reel") == (family == "reels")]
    if mode == "ids":
        available = {p["code"] for p in pool}
        if not codes or set(codes) - available or len(codes) != len(set(codes)):
            raise ValueError("Select distinct IDs from the displayed inventory and period.")
        return list(codes)
    if mode == "all":
        return [p["code"] for p in pool]
    if count is None:
        if mode != "spread":
            raise ValueError("Supply a positive count.")
        count = 12
    if count < 1:
        raise ValueError("Count must be positive.")
    if mode == "top":
        pool = sorted((p for p in pool if "views" in p["metrics"]),
                      key=lambda p: p["metrics"]["views"]["value"], reverse=True)
    if mode == "spread":
        weeks = defaultdict(deque)
        for p in pool:
            weeks[day(p["published"]).isocalendar()[:2]].append(p)
        buckets = list(weeks.values())
        if len(buckets) > count:
            buckets = [buckets[round(i * (len(buckets)-1) / max(1, count-1))] for i in range(count)]
        pool = []
        while len(pool) < count and any(buckets):
            pool.extend(bucket.popleft() for bucket in buckets if bucket)
    return [p["code"] for p in pool[:count]]


def compare(old, new, new_catalog=None):
    if old["profile"] != new["profile"] or instant(old["as_of"]) > instant(new["as_of"]):
        raise ValueError("Choose two ordered reviews of the same profile.")
    previous = {p["code"]: p for p in old["publications"]}
    changes = {}
    later = {p["code"]: p for p in new["publications"]}
    if new_catalog:
        for code, p in rows(new_catalog).items():
            if code in previous and code not in later:
                dated = p if p["published"] else dict(p, published=previous[code]["published"])
                later[code] = dict(code=code, metrics=readings(dated, instant(new["as_of"]), new["window"]))
    for current in later.values():
        before = previous.get(current["code"])
        if before:
            deltas = {}
            for k, after in current["metrics"].items():
                prior = before["metrics"].get(k)
                if prior and prior["window"] == after["window"] and instant(prior["at"]) < instant(after["at"]):
                    deltas[k] = dict(before=prior, after=after, change=after["value"] - prior["value"])
            changes[current["code"]] = deltas
    periods = []
    for summary in (old, new):
        source_ages = {p["code"]: {k: v["age_days"] for k, v in p["metrics"].items()}
                       for p in summary["publications"]}
        periods.append(dict(start=summary["start"], end=summary["end"], as_of=summary["as_of"],
                            window=summary["window"], groups=summary["groups"], undated=summary.get("undated", []),
                            measurement_ages_by_id=source_ages,
                            ages_days={p["code"]: p["age_days"] for p in summary["publications"]}))
    return dict(same_publications=changes, periods=periods)
