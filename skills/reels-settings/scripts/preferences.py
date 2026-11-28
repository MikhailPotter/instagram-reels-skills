"""Manage Reel preferences using the same archive registry as Reel Capture."""
import argparse
import json
import os
import sys
from pathlib import Path

# The suite installer places companion skills in sibling directories.
capture_scripts = Path(os.environ.get("REELS_CAPTURE_SCRIPTS") or
                       Path(__file__).resolve().parents[2] / "reel-capture" / "scripts")
if not (capture_scripts / "reel_archive/archive.py").is_file():
    raise SystemExit("Install reel-capture alongside this skill or set REELS_CAPTURE_SCRIPTS.")
sys.path.insert(0, str(capture_scripts))

from reel_archive.archive import Choice, PROJECT_CONFIG, lock, read_json, select_archive, write_json

ENGINES = ("ask", "agent", "local")
PUBLICATION = "publication_analysis_engine"
OPTIONS = {
    "depth": ("brief", "detailed", "annotated"),
    PUBLICATION: ENGINES,
    "profile_review_engine": ENGINES,
    "verification_role": ("ask", "publication", "profile"),
}
DEFAULTS = dict.fromkeys(OPTIONS, "ask")
DEFAULTS["depth"] = "detailed"


def locations(project):
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return {"global": config / "instagram-reels-skills" / "preferences.json",
            "project": project / ".reels-preferences.json"}


def read_preferences(path):
    data = read_json(path, {})
    if not isinstance(data, dict):
        raise ValueError(f"Expected a preferences object in {path}")
    return data


def effective_preferences(project):
    result = {k: {"value": v, "source": "default"} for k, v in DEFAULTS.items()}
    for level, path in locations(project).items():
        data = read_preferences(path)
        if level == "project":
            result["confirm_next_depth"] = bool(data.get("confirm_next_depth"))
        if "executor" in data and PUBLICATION not in data:
            data[PUBLICATION] = data["executor"]
        for key, options in OPTIONS.items():
            if key in data:
                if data[key] not in options:
                    raise ValueError(f"Invalid {key} in {path}")
                result[key] = {"value": data[key], "source": level}
    # Keep the original CLI receipt readable by previously installed clients.
    result["executor"] = result[PUBLICATION].copy()
    return result


def show(project):
    result = effective_preferences(project)
    archive = read_json(project / PROJECT_CONFIG)
    if archive and archive["scope"] == "project":
        archive["path"] = str(project / Path(archive["path"]).name)
    return {**result, "archive": archive}


def edit(project, level, key, value):
    if key == "executor":
        key = PUBLICATION
    if key in OPTIONS and value is not None and value not in OPTIONS[key]:
        raise ValueError(f"Choose one of {OPTIONS[key]}")
    path = locations(project)[level]
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock(path.with_suffix(".lock")):
        data = read_preferences(path)
        if key == PUBLICATION:
            data.pop("executor", None)
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
        if key == "depth":
            data.pop("confirm_next_depth", None)
        write_json(path, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    for action in ("set", "reset"):
        change = sub.add_parser(action)
        change.add_argument("level", choices=["project", "global"])
        change.add_argument("key", choices=(*OPTIONS, "executor"))
        if action == "set":
            change.add_argument("value")
    sub.add_parser("depth-once")
    sub.add_parser("depth-confirmed")
    archive = sub.add_parser("archive")
    archive.add_argument("scope", choices=["project", "shared", "reset"])
    archive.add_argument("--name")
    args = parser.parse_args()
    if args.command == "archive" and args.scope == "reset" and args.name is not None:
        archive.error("--name requires project or shared scope.")
    project = args.project.resolve(strict=True)
    if not project.is_dir():
        parser.error("Project must be a directory.")
    try:
        if args.command == "archive":
            result = effective_preferences(project)
            if args.scope == "reset":
                with lock(project / ".reel-archive.lock"):
                    (project / PROJECT_CONFIG).unlink(missing_ok=True)
                result["archive"] = None
            else:
                path = select_archive(project, args.scope, args.name)
                result["archive"] = {"version": 1, "scope": args.scope, "path": str(path)}
        else:
            if args.command in ("set", "reset"):
                edit(project, args.level, args.key, getattr(args, "value", None))
            elif args.command.startswith("depth-"):
                edit(project, "project", "confirm_next_depth", True if args.command == "depth-once" else None)
            result = show(project)
        print(json.dumps(result, ensure_ascii=False))
    except Choice as choice:
        print(json.dumps(choice.receipt))
        raise SystemExit(3)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
