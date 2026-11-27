#!/usr/bin/env python3
"""Archive one Instagram Reel. Machine-readable prompts make choices explicit."""

import argparse
import json
import sys
from pathlib import Path

from reel_archive.archive import Choice, select_archive
from reel_archive.pipeline import process
from reel_archive.source import SourceError
from reel_archive.speech import DEFAULT_MODEL


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Instagram Reel URL")
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="User's project directory")
    parser.add_argument("--scope", choices=["project", "shared"], help="Explicit archive choice")
    parser.add_argument("--name", help="Chosen folder name when selecting or creating an archive")
    parser.add_argument("--stats", choices=["saved", "refresh"], help="Explicit repeat-request choice")
    parser.add_argument("--cookies", type=Path, help="Explicitly supplied Instagram cookies file")
    parser.add_argument("--media", type=Path, help="User-supplied copy of this Reel if downloading is unavailable")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Local speech model or cached model identifier")
    parser.add_argument("--ocr-language", default="auto", help="Tesseract languages, e.g. eng+rus")
    args = parser.parse_args(argv)
    try:
        for field in ("cookies", "media"):
            path = getattr(args, field)
            if path:
                path = path.expanduser().resolve(strict=True)
                if not path.is_file():
                    raise ValueError(f"--{field} requires an existing file.")
                setattr(args, field, path)
        archive = select_archive(args.project, args.scope, args.name)
        result = process(archive, args)
        code = 0 if result["status"] == "complete" else 2
    except Choice as choice:
        result, code = choice.receipt, 3
    except SourceError as error:
        result, code = {"status": "error", "kind": error.kind, "message": str(error)}, 1
    except (OSError, ValueError, RuntimeError) as error:
        result, code = {"status": "error", "message": str(error)}, 1
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
