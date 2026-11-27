"""Archive selection, durable writes and Reel identity within one archive."""

import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .source import base_shortcode

PROJECT_CONFIG = ".reel-archive.json"
MARKER = ".reel-archive-format.json"
DEFAULT_NAME = "video_archive"


class Choice(Exception):
    def __init__(self, key, prompt, options, **context):
        self.receipt = dict(status="needs_input", choice=key, prompt=prompt,
                            options=options, **context)
        super().__init__(prompt)


def read_json(path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot read {path.name}. Restore the file before continuing.") from error


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def write_text(path, content):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
        pending = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
    try:
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


@contextmanager
def lock(path):
    with path.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _is_archive(path, scope):
    try:
        if path.is_symlink() or not path.is_dir():
            return False
        marker = path / MARKER
        if not marker.is_file() or marker.is_symlink():
            return False
    except PermissionError:
        return False
    record = read_json(marker)
    return record == {"version": 1, "scope": scope}


def _pick(parent, scope, name, preferred):
    if name and (Path(name).name != name or name.startswith((".", "@")) or
                 "\\" in name or not name.strip() or any(ord(c) < 32 for c in name)):
        raise ValueError("Choose a single visible folder name.")
    if preferred:
        if _is_archive(preferred, scope):
            return preferred
        if name is None:
            raise ValueError("The selected archive was moved or is unavailable. Restore it or select its scope and folder explicitly.")
    found = []
    if parent.is_dir():
        found = sorted(p for p in parent.iterdir() if not p.name.startswith(".") and _is_archive(p, scope))
    if len(found) == 1:
        return found[0]
    if found:
        if name and parent / name in found:
            return parent / name
        raise Choice("archive_name", "Which existing archive should this project use?", [p.name for p in found])
    if name is None:
        raise Choice("archive_name", "What should we call the new archive folder?",
                     [DEFAULT_NAME, "Enter a different name"], scope=scope)
    destination = parent / name
    if _is_archive(destination, scope):
        return destination
    if destination.is_symlink() or (destination.exists() and
            (not destination.is_dir() or any(destination.iterdir()))):
        raise ValueError("That name is already in use. Choose an existing Reel archive or an empty folder.")
    destination.mkdir(parents=True, exist_ok=True)
    write_json(destination / MARKER, {"version": 1, "scope": scope})
    return destination


def select_archive(project, scope=None, name=None):
    project = Path(project).expanduser().resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Project must be an existing directory.")
    config = project / PROJECT_CONFIG
    with lock(project / ".reel-archive.lock"):
        saved = read_json(config, {})
        scope = scope or saved.get("scope")
        if scope not in ("project", "shared"):
            raise Choice("archive_scope", "Which archive should this project use?", ["project", "shared"])
        if scope == "project":
            # A project selection never loads the shared archive registry.
            preferred = Path(saved["path"]) if saved.get("scope") == scope else None
            if preferred and preferred.parent != project:
                # The project may have been moved along with its archive.
                preferred = project / preferred.name
            root = _pick(project, scope, name, preferred)
        else:
            settings = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "instagram-reels-skills"
            settings.mkdir(parents=True, exist_ok=True)
            with lock(settings / ".shared.lock"):
                registry = settings / "shared.json"
                shared = read_json(registry, {})
                registered = (saved.get("path") if saved.get("scope") == scope else None) or shared.get("path")
                parent = Path(os.environ.get("REEL_ARCHIVE_SHARED_PARENT") or Path.home()).expanduser().resolve()
                root = _pick(parent, scope, name, Path(registered) if registered else None)
                if shared.get("path") != str(root):
                    write_json(registry, {"path": str(root)})
        choice = {"version": 1, "scope": scope, "path": str(root)}
        if saved != choice:
            write_json(config, choice)
        return root


def _collision_name(shortcode):
    # Hex encodes case-sensitive Instagram identity even on a case-folding volume.
    return shortcode + "~" + shortcode.encode("ascii").hex()


def _exact(path):
    if path.is_symlink() or not path.is_dir():
        return False
    return any(entry.name == path.name for entry in path.parent.iterdir())


def locate(root, shortcode):
    matches = []
    for owner in root.iterdir():
        if (owner.name == "unknown-author" or owner.name.startswith("@")) and not owner.is_symlink():
            for path in owner.glob(shortcode + "*"):
                raw = path.name.split("~", 1)[0]
                if (re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw) and base_shortcode(raw) == shortcode
                        and path.name in (raw, _collision_name(raw)) and not path.is_symlink() and path.is_dir()):
                    matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"Multiple folders contain {shortcode}. Resolve the duplicate in this archive.")
    return matches[0] if matches else None


def place(root, shortcode, existing, author):
    if author and re.fullmatch(r"[A-Za-z0-9_.]{1,30}", author):
        owner = "@" + author.lower()
    elif existing:
        owner = existing.parent.name
    else:
        owner = "unknown-author"
    parent = root / owner
    if parent.is_symlink():
        raise ValueError("The author folder must be inside the selected archive.")
    parent.mkdir(exist_ok=True)
    target = parent / shortcode
    if target.exists() and not _exact(target):
        target = parent / _collision_name(shortcode)
    if target.is_symlink():
        raise ValueError("The Reel folder must be inside the selected archive.")
    if existing and existing != target:
        if existing.parent == parent and existing.name in (shortcode, _collision_name(shortcode)):
            return existing
        existing.rename(target)
    else:
        target.mkdir(exist_ok=True)
    return target
