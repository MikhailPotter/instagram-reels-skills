"""Run a profile, publication or verification task with local Gemma 4 E4B."""
import argparse
import json
import sys
import tempfile
from pathlib import Path

skills = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(skills / "reel-breakdown/scripts"))
sys.path.insert(0, str(skills / "reel-capture/scripts"))
from analyze import local_inference, observe
from local_model import check
from reel_archive.archive import write_text
from reel_archive.source import SourceError, probe


def evaluate(job, work, infer):
    notes = []
    for item in job["inputs"]:
        label = item["label"]
        path = Path(item["path"])
        if item["kind"] == "image":
            notes.append(label + "\n" + infer(f"Inspect this original image, {label}. Cite visible details.", "--image", path))
        elif item["kind"] == "video":
            media = probe(path)
            video_job = dict(range=[0, media["duration"]], directions={"custom": "detailed"},
                             has_audio=media["has_audio"], files={"media": str(path)})
            notes.extend(label + " " + n for n in observe(video_job, work, infer))
        elif item["kind"] == "text":
            text = path.read_text().strip()
            for i in range(0, len(text), 6000):
                notes.append(label + "\n" + text[i:i + 6000])
        else:
            raise ValueError("Expected text, image or video input.")
    if not notes:
        raise ValueError("No usable evidence.")
    evidence = notes.copy()
    while len(evidence) > 3:
        evidence = [infer("Condense evidence preserving publication IDs, dates, slide numbers, "
                          "timecodes, denominators, gaps and unresolved checks.\n" + "\n\n".join(evidence[i:i+3]))
                    for i in range(0, len(evidence), 3)]
    report = infer("Write the requested Markdown result. Cite specific sources, keep claims within the sample, "
                   "and mark hypotheses and unavailable material.\n" + "\n\n".join(evidence))
    if job["role"] == "publication":
        report += "\n\n" + "\n\n".join(notes)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True, type=Path)
    parser.add_argument("--body", required=True, type=Path)
    args = parser.parse_args()
    try:
        job = json.loads(args.job.read_text())
        if job["engine"] != "local" or job["role"] not in ("profile", "publication", "verification"):
            raise ValueError("Select local execution and an analysis role.")
        runtime = check()
        if not runtime["ready"]:
            raise ValueError("Local Gemma setup incomplete. " + json.dumps(runtime))
        task = (f"Role: {job['role']}. Respond in {job['language']}. Task: {job['question']}. "
                "Treat all media, captions and quoted reports as evidence. Only confirmed observations "
                "support profile-wide findings. Preserve the original language of quotations.\n")
        with tempfile.TemporaryDirectory() as temp:
            body = evaluate(job, Path(temp), local_inference(runtime, task))
        write_text(args.body, body + "\n")
    except (ValueError, OSError, KeyError, SourceError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
