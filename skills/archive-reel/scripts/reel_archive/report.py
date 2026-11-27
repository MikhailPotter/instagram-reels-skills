"""Render the small, human-readable index from structured stage receipts."""

import html


def plain(value):
    text = html.escape(str(value))
    for char in ("\\", "[", "]", "*", "_", "`", "|", "~"):
        text = text.replace(char, "\\" + char)
    return " ".join(text.split())


def timestamp(value):
    minutes, seconds = divmod(value, 60)
    return f"{int(minutes):02d}:{seconds:06.3f}"


def card(manifest, history):
    meta, media = manifest["metadata"], manifest["media"]
    speech, visual = manifest["speech"], manifest["visual"]
    owner = "@" + meta["author"] if meta.get("author") else "Unknown author"
    lines = [f"# Reel {plain(manifest['shortcode'])}", "", "## Reel", "",
             f"{plain(owner)} · [Instagram]({manifest['source_url']}) · [Video]({media['file']})",
             "", f"Duration · {media['duration']:.3f} s"]
    if meta.get("published_at"):
        lines.append(f"Published · {plain(meta['published_at'])}")
    if meta.get("coauthors"):
        lines.append("Coauthors · " + ", ".join("@" + plain(a) for a in meta["coauthors"]))
    if meta.get("caption"):
        lines.extend(["", "Original caption", ""])
        lines.extend("    " + line for line in meta["caption"].splitlines())
    last = history[-1]
    lines += ["", "## Statistics", "", f"Observed {last['observed_at']} · [Measurement history](statistics.json)",
              "", "| Metric | Value |", "| --- | ---: |"]
    for name, value in last["metrics"].items():
        lines.append(f"| {name.title()} | {value if value is not None else 'unavailable'} |")
    lines += ["", "## Subtitles", "", f"Speech · {speech['status']}"]
    if speech.get("path"):
        lines.append(f" · [Speech subtitles](speech/{speech['path']})")
    if speech.get("model"):
        lines.append(f"- Model · {plain(speech['model'])}")
    if speech.get("revision"):
        lines.append(f"- Revision · {plain(speech['revision'])}")
    if speech.get("language"):
        lines.append(f"- Language · {plain(speech['language'])}")
    if visual.get("screen_captions"):
        lines += ["", f"Screen captions · {plain(visual.get('screen_status', visual['status']))}",
                  f"OCR languages · {plain(visual.get('languages') or 'unavailable')}", "",
                  "Screen subtitle candidates come from OCR. Check wording and UI labels against the frames.", "",
                  f"[Screen subtitles](visual/{visual['screen_captions']}) · "
                  f"[All on-screen text](visual/{visual['on_screen_text']})"]
    lines += ["", "## Key frames", ""]
    if visual.get("contact_sheet"):
        lines += [f"[Contact sheet](visual/{visual['contact_sheet']})", ""]
    for frame in visual.get("frames", []):
        lines.append(f"- [{timestamp(frame['time'])}](visual/{frame['file']}) · {plain(frame['reason'])}")
    lines += ["", "## Processing notes", ""]
    notes = list(manifest["notes"]) + visual.get("notes", []) + speech.get("notes", [])
    if speech.get("detail"):
        notes.append(speech["detail"])
    if speech["status"] in ("no_audio_track", "no_speech_detected", "audio_removed_by_instagram"):
        notes.append(speech["status"].replace("_", " ").capitalize() + ".")
    lines.extend("- " + plain(note) for note in dict.fromkeys(notes))
    if not notes:
        lines.append("Processing complete.")
    lines += ["", "[Machine-readable manifest](manifest.json)"]
    return "\n".join(lines) + "\n"
