"""Verify and replace generated stage artifacts while preserving local additions."""

import hashlib
import shutil
import tempfile
from pathlib import Path

from .archive import read_json, write_json


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _files(directory, expected=None):
    files = {}
    for path in directory.rglob("*"):
        relative = path.relative_to(directory).as_posix()
        if relative == "stage.json" or (expected is not None and relative not in expected):
            continue
        if not path.is_symlink() and path.is_file():
            checksum = digest(path)
            if expected is None or checksum == expected[relative]:
                files[relative] = checksum
    return files


def _receipt(value):
    return (isinstance(value, dict) and isinstance(value.get("key"), list)
            and isinstance(value.get("files"), dict) and isinstance(value.get("status"), str))


def _carry_local(src, dst, owned, verified, relative=Path()):
    """Copy untracked entries into the replacement without assigning ownership to them."""
    for item in src.iterdir():
        path = relative / item.name
        key = path.as_posix()
        dest = dst / item.name
        if key == "stage.json" or key in verified:
            continue
        if item.is_dir() and not item.is_symlink():
            if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
                raise ValueError(f"Generated file conflicts with local directory {path}.")
            if not any(item.iterdir()):
                dest.mkdir(parents=True, exist_ok=True)
            else:
                _carry_local(item, dest, owned, verified, path)
            continue
        if key in owned or dest.exists() or dest.is_symlink():
            # A locally edited output or a new generated name can collide with a personal file.
            # Reserve a sibling name in both trees before publishing the replacement.
            dest = dst / (item.name + ".before-rebuild")
            while dest.exists() or dest.is_symlink() or (src / dest.name).exists() or (src / dest.name).is_symlink():
                dest = dest.with_name(dest.name + "~")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest, follow_symlinks=False)


def _keep(receipt, verified, result, key):
    retained = dict(receipt, last_attempt={"key": key, "status": result["status"]})
    for field in ("path", "screen_captions", "on_screen_text", "contact_sheet"):
        if retained.get(field) and retained[field] not in verified:
            retained[field] = None
    if "frames" in retained:
        retained["frames"] = [f for f in retained["frames"] if f["file"] in verified]
    if verified != receipt.get("files"):
        retained["status"] = "partial"
    reason = result.get("detail") or " ".join(result.get("notes", [])) or "The retry returned less evidence."
    retained["notes"] = [*receipt.get("notes", []), reason, "Using previously saved stage artifacts."]
    return retained


def _retain_ocr(target, pending, previous, verified, result):
    """Publish new frames and sheet with the last usable OCR track for the same media."""
    kept = []
    for field in ("screen_captions", "on_screen_text"):
        old = previous.get(field)
        new = result.get(field)
        if old in verified and new:
            shutil.copy2(target / old, pending / new)
            kept.append(new)
    if kept:
        result["retained_ocr_key"] = previous.get("retained_ocr_key", previous["key"])
        result["languages"] = previous.get("languages", "")
        result["screen_status"] = "partial"
        result["status"] = "partial"
        result.setdefault("notes", []).append("Using the previously saved OCR output: " + ", ".join(kept) + ".")


def stage(folder, name, key, complete_states, build, *, fallback=None, equivalent_key=None):
    target = folder / name
    previous = folder / f".{name}-previous"
    if target.is_symlink() or previous.is_symlink():
        raise ValueError(f"The {name} stage must be an archive directory.")
    if previous.exists():
        if target.exists():
            shutil.rmtree(previous)
        else:
            previous.rename(target)
    try:
        receipt = read_json(target / "stage.json")
    except ValueError:
        receipt = None
    recovered = not _receipt(receipt)
    if recovered:
        receipt = dict(fallback) if _receipt(fallback) else {}
        receipt.pop("last_attempt", None)
    owned = receipt.get("files", {})
    verified = _files(target, owned)
    intact = target.is_dir() and bool(receipt) and verified == owned
    ready = receipt.get("status") in complete_states
    waiting = receipt.get("status") == "partial" and receipt.get("retryable") is False
    same_media = receipt.get("key", [])[1:2] == key[1:2]
    if recovered and receipt and target.is_dir():
        # The visual stage authenticates individual recovery files against this receipt.
        write_json(target / "stage.json", receipt)
    if intact and receipt["key"] in (key, equivalent_key) and (ready or waiting):
        if receipt["key"] != key:
            receipt = dict(receipt, key=key)
            write_json(target / "stage.json", receipt)
        return receipt

    with tempfile.TemporaryDirectory(dir=folder, prefix=f".{name}-") as work:
        pending = Path(work) / name
        pending.mkdir()
        try:
            result = build(pending, target if same_media and verified else None)
        except (OSError, RuntimeError, ValueError) as error:
            result = {"status": "failed", "notes": [str(error)]}
        new_files = _files(pending)
        lost_subtitles = any(
            old_path in verified and (target / old_path).stat().st_size > 0
            and (old_path not in new_files or (pending / old_path).stat().st_size == 0)
            for old_path in (receipt.get("path"), receipt.get("screen_captions"))
        )
        # Older complete stages kept only the final OCR evidence. If this run could
        # not read every frame, it cannot supersede those readings without a cache.
        old_text = receipt.get("on_screen_text")
        incomplete_coverage = not result.get("used_previous_ocr_cache") or "retained_ocr_key" in receipt
        unverified_ocr = (result.get("screen_status") in {"partial", "unavailable"}
                          and incomplete_coverage and old_text in verified)
        if unverified_ocr:
            evidence = read_json(target / old_text, {})
            unverified_ocr = bool(evidence.get("segments"))
        failed = result["status"] in {"failed", "unavailable"}
        if same_media and target.is_dir():
            if (failed and owned) or (name == "speech" and lost_subtitles):
                return _keep(receipt, verified, result, key)
            if name == "visual" and (lost_subtitles or unverified_ocr):
                _retain_ocr(target, pending, receipt, verified, result)
                new_files = _files(pending)
        if target.exists():
            _carry_local(target, pending, owned, verified)
        result.update(key=key, directory=name, files=new_files)
        write_json(pending / "stage.json", result)
        if target.exists():
            target.rename(previous)
        try:
            pending.rename(target)
        except BaseException:
            if previous.exists():
                previous.rename(target)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        return result
