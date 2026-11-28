"""Check portable skill metadata and local Markdown links in this repository."""

import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt


def check_metadata(document, text):
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("expected a YAML frontmatter block")
    end = lines.index("---", 1)
    fields = yaml.safe_load("\n".join(lines[1:end]))
    if not isinstance(fields, dict):
        raise ValueError("expected a YAML mapping")
    name = fields.get("name")
    if name != document.parent.name or len(name) > 64 or not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", name):
        raise ValueError("name must be a valid skill name matching its directory")
    description = fields.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise ValueError("description must contain 1 to 1024 characters")
    return "\n".join(lines[end + 1:])


def check_links(parser, document, body, root):
    for block in parser.parse(body):
        for token in block.children or ():
            if token.type not in {"link_open", "image"}:
                continue
            address = token.attrGet("href" if token.type == "link_open" else "src")
            url = urlsplit(address)
            if url.scheme or url.netloc or not url.path:
                continue
            path = unquote(url.path)
            target = root / path.lstrip("/") if path.startswith("/") else document.parent / path
            if not target.resolve().is_relative_to(root) or not target.exists():
                yield f"missing repository target {address}"


def check(root):
    root = root.resolve()
    skills = sorted(p for p in (root / "skills").iterdir() if p.is_dir() and not p.name.startswith("."))
    if not skills:
        yield "skills/: no skills found"
    skills.append(root / "standalone/video-review")
    documents = [root / "README.md"]
    for skill in skills:
        if not (skill / "SKILL.md").is_file():
            yield f"{skill.relative_to(root)}: missing SKILL.md"
        for directory, subdirs, files in os.walk(skill):
            subdirs[:] = [name for name in subdirs if not name.startswith(".")]
            documents.extend(Path(directory) / name for name in sorted(files) if name.endswith(".md"))
    parser = MarkdownIt("commonmark")
    for document in documents:
        try:
            body = document.read_text(encoding="utf-8")
            if document.parent in skills and document.name == "SKILL.md":
                body = check_metadata(document, body)
            for error in check_links(parser, document, body, root):
                yield f"{document.relative_to(root)}: {error}"
        except (ValueError, OSError, yaml.YAMLError) as error:
            yield f"{document.relative_to(root)}: {error}"


if __name__ == "__main__":
    errors = list(check(Path(__file__).resolve().parents[1]))
    if errors:
        sys.exit("\n".join(errors))
    print("Skill metadata and local Markdown links passed.")
