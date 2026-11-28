"""Collect, measure, sample and archive an Instagram profile review."""
import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import UUID, uuid4

from catalog import CODE, FORMATS, METRICS, SECTIONS, compare, handle, instant, period, rows, select, stamp, summarize

siblings = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(os.environ.get("REELS_CAPTURE_SCRIPTS") or siblings / "reel-capture/scripts")))
from reel_archive.archive import Choice, lock, read_json, select_archive, write_json, write_text
from profile_source import archived, collect, fetch_post, merge
from review_report import table, undated_note


def import_insights(catalog, path):
    """A normalized export may contain account and publication rows with different windows."""
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            records = list(csv.DictReader(stream))
    else:
        records = json.loads(path.read_text())
    items = rows(catalog)
    for r in records:
        if handle(r["profile"]) != catalog["profile"]:
            raise ValueError("Insights belong to a different profile.")
        key = r["metric"]
        if key not in METRICS:
            raise ValueError(f"Unknown metric: {key}")
        instant(r["at"])
        window = r["window"]
        if window != "lifetime":
            period(*window.split("/"))
        v = r["value"]
        if v is None or v == "":
            continue
        if isinstance(v, str):
            v = float(v) if "." in v else int(v)
        if type(v) not in (float, int) or not (0 <= v < float("inf")):
            raise ValueError(f"Invalid {key}.")
        obs = dict(at=r["at"], source=r.get("source") or path.name, window=window, values={key: v})
        if r.get("code"):
            if r["code"] not in items:
                raise ValueError(f"Identify publication {r['code']} in the catalog before importing Insights.")
            items[r["code"]]["observations"].append(obs)
        else:
            catalog.setdefault("account_observations", []).append(obs)


def formats_for(sections):
    return tuple(kind for kind in FORMATS if set(sections) & (
        {"reel-stats", "reel-content"} if kind == "reel" else {"post-stats", "post-content"}))


def prepare(draft, catalog, args):
    period(args.start, args.end)
    sections = list(dict.fromkeys(args.section))
    plan = dict(id=str(uuid4()), profile=catalog["profile"], as_of=args.as_of or stamp(),
                start=args.start, end=args.end, sections=sections, window=args.window or "lifetime", language=args.language,
                account_windows=[args.window] if args.window else ["lifetime", f"{args.start}/{args.end}"],
                selected=[], selection={},
                publication_analysis_engine=None, profile_review_engine=None, verification_role=None)
    stats = summarize(catalog, args.start, args.end, plan["as_of"], formats_for(sections), plan["window"],
                      plan["account_windows"])
    draft.mkdir(parents=True, exist_ok=True)
    if any(draft.iterdir()):
        raise ValueError("Choose an empty draft directory.")
    for folder in ("details", "evidence"):
        (draft / folder).mkdir()
    write_json(draft / "catalog.json", catalog)
    write_json(draft / "review.json", plan)
    write_json(draft / "statistics.json", stats)
    return dict(draft=str(draft), coverage=catalog["coverage"], found={k: g["found"] for k, g in stats["groups"].items()},
                undated=stats["undated"])


def review_root(root, profile):
    path = root / ("@" + profile) / "profile.reviews"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Reviews must stay inside the selected account archive.")
    return path


def existing_review(parent, name):
    if not name or name.startswith(".") or Path(name).name != name or (parent / name).is_symlink():
        raise ValueError("Select a review returned by history.")
    path = parent / name
    if not (path / "review.json").is_file():
        raise ValueError("Unknown review in this account archive.")
    return path


def publish(base, draft):
    plan = read_json(draft / "review.json")
    catalog = read_json(draft / "catalog.json")
    name = handle(plan["profile"])
    if catalog["profile"] != name or not plan["sections"] or set(plan["sections"]) - set(SECTIONS):
        raise ValueError("Inconsistent review profile or sections.")
    target = review_root(base, name)
    rid = str(UUID(plan["id"]))
    target = target / (instant(plan["as_of"]).date().isoformat() + "-" + rid)
    if draft == target or draft in target.parents:
        raise ValueError("Use a private draft directory outside the archive.")
    account_windows = plan.get("account_windows", [plan["window"], f"{plan['start']}/{plan['end']}"]
                               if plan["window"] == "lifetime" else [plan["window"]])
    stats = summarize(catalog, plan["start"], plan["end"], plan["as_of"], formats_for(plan["sections"]),
                      plan["window"], account_windows)
    content = set(plan["sections"]) & {"post-content", "reel-content"}
    engines = ("agent", "local")
    if content and (plan["publication_analysis_engine"] not in engines or plan["verification_role"] not in ("profile", "publication")):
        raise ValueError("Record the publication engine and verification role.")
    if set(plan["sections"]) - {"post-stats", "reel-stats"} and plan["profile_review_engine"] not in engines:
        raise ValueError("Record the profile review engine.")
    inventory = {r["code"]: r for r in stats["publications"]}
    for family, section in (("posts", "post-content"), ("reels", "reel-content")):
        if section in content and family not in plan["selection"]:
            raise ValueError(f"Record the agreed {family} selection with sample --apply.")
    selected = plan["selected"]
    if len(selected) != len(set(selected)):
        raise ValueError("Duplicate publication selection.")
    expected_paths = {c.encode("ascii").hex() + ".md" for c in selected if c in inventory}
    if any(p.name not in expected_paths for p in (draft / "details").iterdir()):
        raise ValueError("Keep only the selected publication details in the draft.")
    for code in selected:
        section = "reel-content" if inventory.get(code, {}).get("format") == "reel" else "post-content"
        if code not in inventory or section not in content:
            raise ValueError("Selection outside requested content or period.")
        path = draft / "details" / (code.encode("ascii").hex() + ".md")
        if not path.is_file() or not path.read_text().strip():
            raise ValueError(f"Missing detailed analysis or coverage note for {code}.")
    if not (draft / "report.md").read_text().strip():
        raise ValueError("Provide a report body.")
    if not draft.is_dir() or any(f.is_symlink() for f in draft.rglob("*")):
        raise ValueError("Use ordinary files for draft evidence.")
    pub_formats = formats_for([s for s in plan["sections"] if s.endswith("-stats")])
    language = plan.get("language", "en")
    if language not in ("ru", "en"):
        raise ValueError("Use ru or en for the generated table and links.")
    body = final_body(draft, selected, bool(pub_formats), stats["undated"], language)
    target.parent.mkdir(parents=True, exist_ok=True)
    with lock(target.parent / ".publish.lock"):
        if target.exists():
            # Repeated delivery of the same finalized job returns its existing receipt.
            if (read_json(target / "review.json") != plan or read_json(target / "catalog.json") != catalog
                    or not same_body(draft, target, body)):
                raise ValueError("This review ID already exists with different contents. Prepare a new review.")
            return target / "report.md"
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "review"
            stage.mkdir()
            for file in ("catalog.json", "review.json"):
                shutil.copyfile(draft / file, stage / file)
            for folder in ("details", "evidence"):
                shutil.copytree(draft / folder, stage / folder)
            write_json(stage / "statistics.json", stats)
            if pub_formats:
                filtered = summarize(catalog, plan["start"], plan["end"], plan["as_of"], pub_formats,
                                     plan["window"], account_windows)
                write_text(stage / "statistics.md", table(filtered, language))
            write_text(stage / "report.md", body)
            stage.rename(target)
    return target / "report.md"


def final_body(draft, selected, stats, undated, language):
    body = (draft / "report.md").read_text().rstrip()
    if undated:
        body += "\n\n" + undated_note(undated, language)
    label = "Статистика" if language == "ru" else "Statistics"
    links = [f"[{label}](statistics.md)"] if stats else []
    links += [f"[{code}](details/{code.encode('ascii').hex()}.md)" for code in selected]
    return body + "\n\n" + "\n".join("- " + link for link in links) + "\n"


def same_body(draft, target, body):
    from filecmp import cmp

    def paths(base, folder):
        return {p.relative_to(base / folder) for p in (base / folder).rglob("*") if p.is_file()}

    if (target / "report.md").read_text() != body:
        return False
    for folder in ("details", "evidence"):
        files = paths(draft, folder)
        if files != paths(target, folder) or any(not cmp(draft / folder / p, target / folder / p, shallow=False)
                                                 for p in files):
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--scope", choices=("project", "shared"))
    parser.add_argument("--name")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("archive-catalog", "collect", "post-media", "history"):
        cmd = sub.add_parser(name)
        cmd.add_argument("profile", type=handle)
        if name in ("archive-catalog", "collect"):
            cmd.add_argument("--out", required=True, type=Path)
        if name == "post-media":
            cmd.add_argument("code")
        if name == "collect":
            cmd.add_argument("--start", required=True)
            cmd.add_argument("--end", required=True)
            cmd.add_argument("--feed", action="append", choices=("posts", "reels"), default=[])
            cmd.add_argument("--limit", type=int, default=80, help="Maximum entries to inspect per selected feed")
            cmd.add_argument("--include-archive", action="store_true")
            cmd.add_argument("--previous", help="Keep prior observations from this archived review ID")
    cmd = sub.add_parser("prepare")
    for option in ("catalog", "draft", "insights"):
        cmd.add_argument("--" + option, required=option != "insights", type=Path)
    for option in ("start", "end"):
        cmd.add_argument("--" + option, required=True)
    cmd.add_argument("--section", choices=SECTIONS, action="append", required=True)
    cmd.add_argument("--as-of")
    cmd.add_argument("--window")
    cmd.add_argument("--language", choices=("en", "ru"), default="en", help="Language of generated tables and report links")
    cmd = sub.add_parser("sample")
    cmd.add_argument("draft", type=Path)
    cmd.add_argument("family", choices=("reels", "posts"))
    cmd.add_argument("mode", choices=("all", "recent", "spread", "top", "ids"))
    cmd.add_argument("--count", type=int)
    cmd.add_argument("--code", action="append", default=[])
    cmd.add_argument("--apply", action="store_true", help="Record the agreed selection in the draft")
    cmd = sub.add_parser("publish")
    cmd.add_argument("draft", type=Path)
    cmd = sub.add_parser("compare")
    cmd.add_argument("profile", type=handle)
    cmd.add_argument("earlier")
    cmd.add_argument("later")
    args = parser.parse_args()
    try:
        root = select_archive(args.project, args.scope, args.name)
        if args.action == "collect":
            period(args.start, args.end)
            if args.limit < 1:
                raise ValueError("Listing limit must be positive.")
            live = collect(args.profile, args.start, args.end, list(dict.fromkeys(args.feed)), args.limit)
            data = merge(archived(root, args.profile), live) if args.include_archive else live
            if args.previous:
                previous = existing_review(review_root(root, args.profile), args.previous)
                data = merge(read_json(previous / "catalog.json"), data)
            write_json(args.out, data)
            found = {kind: 0 for kind in FORMATS}
            for item in rows(data).values():
                if item["published"] and args.start <= item["published"] <= args.end:
                    found[item["format"]] += 1
            result = dict(catalog=str(args.out), coverage=data["coverage"], found=found,
                          undated=[p["code"] for p in data["publications"] if p["published"] is None],
                          access_issue=data.get("access_issue"))
        elif args.action == "archive-catalog":
            data = archived(root, args.profile)
            write_json(args.out, data)
            result = dict(catalog=str(args.out), found=len(data["publications"]), coverage="partial",
                          undated=[p["code"] for p in data["publications"] if p["published"] is None])
        elif args.action == "post-media":
            result = dict(manifest=str(fetch_post(root, args.profile, args.code)))
        elif args.action == "prepare":
            data = json.loads(args.catalog.read_text())
            data["profile"] = handle(data["profile"])
            if args.insights:
                import_insights(data, args.insights)
            result = prepare(args.draft, data, args)
        elif args.action == "sample":
            stats = read_json(args.draft / "statistics.json")
            chosen = select(stats, args.family, args.mode, args.count, args.code)
            result = dict(selected=chosen, detail_files={c: "details/" + c.encode("ascii").hex() + ".md" for c in chosen})
            if args.apply:
                with lock(args.draft / ".selection.lock"):
                    plan = read_json(args.draft / "review.json")
                    section = "reel-content" if args.family == "reels" else "post-content"
                    if section not in plan["sections"]:
                        raise ValueError("This content section was not selected.")
                    plan["selection"][args.family] = dict(mode=args.mode, count=args.count, selected=chosen)
                    plan["selected"] = [c for group in plan["selection"].values() for c in group["selected"]]
                    write_json(args.draft / "review.json", plan)
        elif args.action == "history":
            parent = review_root(root, args.profile)
            result = sorted((p.parent.name for p in parent.glob("*/review.json")
                             if not p.parent.name.startswith(".")), reverse=True)
            result.sort(key=lambda n: instant(read_json(parent / n / "review.json")["as_of"]), reverse=True)
        elif args.action == "compare":
            parent = review_root(root, args.profile)
            old, new = (existing_review(parent, n) for n in (args.earlier, args.later))
            catalogs = [read_json(p / "catalog.json") for p in (old, new)]
            result = compare(read_json(old / "statistics.json"), read_json(new / "statistics.json"), catalogs[1])
            result["appearance"] = [{k: c.get(k) for k in ("captured_at", "header", "grids")} for c in catalogs]
        else:
            result = dict(report=str(publish(root, args.draft.resolve())))
        print(json.dumps(result, ensure_ascii=False))
    except Choice as choice:
        print(json.dumps(choice.receipt))
        return 3
    except (ValueError, OSError, ImportError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
