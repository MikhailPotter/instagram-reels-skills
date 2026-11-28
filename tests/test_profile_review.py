import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SCRIPTS = SKILLS / "profile-review/scripts"
sys.path.insert(0, str(SCRIPTS))
import review
import profile_source
from catalog import compare, handle, select, summarize
from evaluate import evaluate

START, END = "2026-11-01", "2026-11-28"
AT = END + "T18:00:00Z"


def obs(views, at=AT, window="lifetime"):
    return dict(at=at, source="Instagram", window=window, values={"views": views})


def publication(code, kind="reel", date=START, observations=None):
    return dict(code=code, format=kind, published=date, observations=observations or [])


def catalog(*entries):
    coverage = {f: dict(complete=f == "reels", start=START, end=END) for f in ("reels", "posts")}
    return dict(profile="reader", captured_at=AT, header={}, grids={}, coverage=coverage, publications=list(entries))


class Measurements(unittest.TestCase):
    def test_zero_partial_and_sources(self):
        c = catalog(publication("A", observations=[obs(0), obs(8, window=START+"/"+END)]),
                    publication("B", observations=[obs(19, at="2026-12-01T00:00:00Z")]),
                    publication("C", "carousel"))
        s = summarize(c, START, END, AT)
        self.assertEqual(s["groups"]["reel"]["metrics"]["views"], dict(known=1, total=2, median=0))
        self.assertIsNone(s["groups"]["carousel"]["per_week"])
        self.assertEqual(s["groups"]["reel"]["per_week"], .5)
        self.assertEqual(select(s, "reels", "top", 2), ["A"])
        self.assertEqual(s["publications"][-1]["metrics"]["views"]["age_days"], 27)

    def test_week_sample_and_explicit_ids(self):
        c = catalog(*[publication(str(i), date=f"2026-11-{i:02}") for i in range(1, 26)])
        s = summarize(c, START, END, AT)
        chosen = select(s, "reels", "spread")
        self.assertEqual(len(set(chosen)), 12)
        self.assertLess(min(map(int, chosen)), 5)
        with self.assertRaises(ValueError):
            select(s, "posts", "ids", codes=["1"])

    def test_archive_refresh_does_not_resurrect_removed_rows(self):
        merged = profile_source.merge(catalog(publication("x"), publication("a", observations=[obs(1)])),
                                      catalog(publication("a", observations=[obs(2)])))
        self.assertEqual([r["code"] for r in merged["publications"]], ["a"])
        self.assertEqual(len(merged["publications"][0]["observations"]), 2)

    def test_comparison_separates_later_measurement_and_later_cohort(self):
        first = catalog(publication("A", observations=[obs(7)]))
        later = catalog(publication("A", observations=[obs(10, "2026-12-10T10:00:00Z")]),
                        publication("B", date="2026-12-04"))
        old = summarize(first, START, END, AT)
        new = summarize(later, "2026-12-01", "2026-12-10", "2026-12-10T15:00:00Z")
        change = compare(old, new, later)
        self.assertEqual(change["same_publications"]["A"]["views"]["change"], 3)
        self.assertEqual(set(change["periods"][1]["ages_days"]), {"B"})

    def test_reader_uses_original_polaris_counters(self):
        post = SimpleNamespace(_node={"media_type": 1, "edge_media_preview_like": {"count": 0},
                                      "edge_media_to_parent_comment": {"count": 0}, "comment_count": 0})
        self.assertEqual(profile_source.counters(post), {"comments": 0})
        post._node["like_count"] = 0
        self.assertEqual(profile_source.counters(post)["likes"], 0)
        post._node["like_and_view_counts_disabled"] = True
        self.assertNotIn("likes", profile_source.counters(post))

    def test_profile_input(self):
        self.assertEqual(handle("https://www.instagram.com/Reader/?ref=link"), "reader")
        for value in ("https://example.com/a", "https://instagram.com/reel/X", "../xx"):
            with self.assertRaises(ValueError):
                handle(value)


class ReviewCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(self.root / "cfg"))
        self.cli = [sys.executable, str(SCRIPTS / "review.py"), "--project", str(self.root)]
        self.call("--scope", "project", "--name", "archive", "history", "@reader")

    def call(self, *args):
        return json.loads(subprocess.check_output([*self.cli, *map(str, args)], env=self.env, text=True))

    def published_stats(self, source, name, *options):
        draft = self.root / name
        self.call("prepare", "--catalog", source, "--draft", draft, "--section", "reel-stats",
                  "--start", START, "--end", END, "--as-of", AT, *options)
        (draft / "report.md").write_text("Review")
        return Path(self.call("publish", draft)["report"]).parent

    def test_account_windows_in_published_report(self):
        data = catalog(publication("A"))
        window = f"{START}/{END}"
        data["account_observations"] = [obs(11, window=window), obs(22, window="2026-10-01/2026-10-31"),
                                        obs(33), obs(44, at="2026-12-01T00:00:00Z", window=window)]
        source = self.root / "source.json"
        source.write_text(json.dumps(data))
        for name, options, expected in [("default", [], [11, 33]), ("range", ["--window", window], [11]),
                                        ("lifetime", ["--window", "lifetime"], [33])]:
            with self.subTest(name=name):
                snapshot = self.published_stats(source, name, *options)
                stats = json.loads((snapshot / "statistics.json").read_text())
                self.assertEqual([o["values"]["views"] for o in stats["account_observations"]], expected)
                markdown = (snapshot / "statistics.md").read_text()
                for n in [11, 22, 33, 44]:
                    self.assertEqual(f"views | {n} |" in markdown, n in expected)
                self.assertEqual(json.loads((snapshot / "catalog.json").read_text()), data)

    def test_published_table_dates_each_metric(self):
        first = obs(100, at="2026-11-02T10:00:00Z")
        second = dict(at="2026-11-13T16:00:00Z", source="owner | export.csv", window="lifetime",
                      values={"views": None, "saves": 0})
        source = self.root / "dated.json"
        source.write_text(json.dumps(catalog(publication("A", observations=[first, second]))))
        table = (self.published_stats(source, "dated") / "statistics.md").read_text()
        self.assertIn("Age at cutoff (days)", table)
        self.assertIn("A | views | 100 | 2026-11-02T10:00:00Z | 1 | Instagram", table)
        self.assertIn(r"A | saves | 0 | 2026-11-13T16:00:00Z | 12 | owner \| export.csv", table)

    def test_undated_capture_is_disclosed_but_excluded_from_period(self):
        for code, date in [("Known", START), ("Unknown", None)]:
            folder = self.root / "archive" / "@reader" / code
            folder.mkdir(parents=True)
            (folder / "publication.json").write_text(json.dumps({"shortcode": code, "metadata": {"published_at": date}}))
            (folder / "statistics.json").write_text(json.dumps([
                {"observed_at": AT, "source": "saved", "status": "retrieved", "metrics": {"views": 8}}]))
        source = self.root / "archive.json"
        archive = self.call("archive-catalog", "reader", "--out", source)
        self.assertEqual(archive["found"], 2)
        self.assertEqual(archive["undated"], ["Unknown"])
        draft = self.root / "draft"
        found = self.call("prepare", "--catalog", source, "--draft", draft, "--start", START, "--end", END,
                          "--as-of", AT, "--section", "reel-stats")
        self.assertEqual(found["found"], {"reel": 1})
        self.assertEqual(found["undated"], ["Unknown"])
        self.assertEqual(self.call("sample", draft, "reels", "all")["selected"], ["Known"])
        (draft / "report.md").write_text("Review")
        snapshot = Path(self.call("publish", draft)["report"]).parent
        self.assertIn("Publication date unavailable", (snapshot / "statistics.md").read_text())
        self.assertIn("Unknown", (snapshot / "statistics.md").read_text())
        self.assertEqual(json.loads((snapshot / "statistics.json").read_text())["undated"], ["Unknown"])
        archived = json.loads(source.read_text())
        refreshed = profile_source.merge(archived, catalog(publication("Unknown", observations=[obs(10)])))
        stats = summarize(refreshed, START, END, AT)
        self.assertEqual(stats["undated"], [])
        self.assertEqual({p["code"] for p in stats["publications"]}, {"Unknown"})
        self.assertEqual([o["values"]["views"] for o in refreshed["publications"][0]["observations"]], [8, 10])

    def test_russian_statistics_and_links_preserve_legacy_snapshot(self):
        source = self.root / "source.json"
        data = catalog(publication("A", observations=[obs(0)]), publication("U", date=None))
        data["account_observations"] = [dict(at=AT, window="lifetime", source="owner.csv", values={"reach": 42})]
        source.write_text(json.dumps(data))
        snapshot = self.published_stats(source, "russian", "--language", "ru")
        self.assertEqual(json.loads((snapshot / "review.json").read_text())["language"], "ru")
        self.assertIn("[Статистика](statistics.md)", (snapshot / "report.md").read_text())
        table = (snapshot / "statistics.md").read_text()
        for label in ("Просмотры", "Возраст на дату отчёта", "Возраст на дату замера", "Источник",
                      "Статистика аккаунта", "Охват | 42 | За всё время", "Дата публикации неизвестна"):
            self.assertIn(label, table)
        for label in ("Observed", "Publication", "Source", "Account Insights", "lifetime", "Median", "Age", "views"):
            self.assertNotIn(label, table)
        self.assertEqual(Path(self.call("publish", self.root / "russian")["report"]).parent, snapshot)

        source.write_text(json.dumps(catalog(publication("A", observations=[obs(0)]))))
        legacy = self.published_stats(source, "english")
        for folder in [legacy, self.root / "english"]:
            plan = folder / "review.json"
            saved = json.loads(plan.read_text())
            saved.pop("language", None)
            saved.pop("account_windows", None)
            plan.write_text(json.dumps(saved))
        old_table = "Previously published English table"
        (legacy / "statistics.md").write_text(old_table)
        self.assertEqual(Path(self.call("publish", self.root / "english")["report"]).parent, legacy)
        self.assertEqual((legacy / "statistics.md").read_text(), old_table)
        self.assertIn("[Statistics](statistics.md)", (legacy / "report.md").read_text())

    def test_publish_sample_stats_insights_and_retry(self):
        data = catalog(publication("p", "carousel"), publication("r", observations=[obs(17)]))
        source = self.root / "source.json"
        source.write_text(json.dumps(data))
        csv = self.root / "owner.csv"
        csv.write_text("profile,code,metric,value,at,window,source\n" +
                       f"reader,r,saves,0,{AT},lifetime,export\nreader,,reach,500,{AT},{START}/{END},export\n")
        draft = self.root / "draft"
        self.call("prepare", "--catalog", source, "--draft", draft, "--section", "post-content",
                  "--section", "reel-stats", "--start", START, "--end", END, "--as-of", AT, "--insights", csv)
        result = self.call("sample", draft, "posts", "all", "--apply")
        (draft / result["detail_files"]["p"]).write_text("Slide 1 shows a price.")
        plan = draft / "review.json"
        plan.write_text(json.dumps(dict(json.loads(plan.read_text()), publication_analysis_engine="local",
                             profile_review_engine="agent", verification_role="publication")))
        (draft / "report.md").write_text("Price appears on slide 1.")
        receipt = self.call("publish", draft)
        self.assertEqual(self.call("publish", draft), receipt)
        output = Path(receipt["report"])
        self.assertIn("details/70.md", output.read_text())
        table = (output.parent / "statistics.md").read_text()
        self.assertIn("reach | 500", table)
        self.assertIn("saves | 0 | 1 / 1", table)
        self.assertNotIn("## carousel", table)
        self.assertEqual(self.call("history", "reader"), [output.parent.name])
        (draft / result["detail_files"]["p"]).write_text("Changed detail")
        with self.assertRaises(ValueError):
            review.publish(self.root / "archive", draft)
        self.assertIn("price", (output.parent / result["detail_files"]["p"]).read_text())

    def test_missing_archive_choice_and_isolation(self):
        project = self.root / "second"
        project.mkdir()
        receipt = subprocess.run([*self.cli, "--project", str(project), "history", "reader"],
                                 env=self.env, text=True, capture_output=True)
        self.assertEqual(json.loads(receipt.stdout)["choice"], "archive_scope")
        self.assertFalse((self.root / "cfg").exists())

    def test_local_evaluator_keeps_slide_order(self):
        inputs = [dict(kind="image", path=f"/source/{i}.jpg", label=f"Slide {i}") for i in range(1, 6)]
        prompts = []
        def infer(prompt, flag=None, path=None):
            prompts.append((flag, path))
            return "Observed " + (path.name if path else "summary")
        body = evaluate(dict(role="publication", inputs=inputs), self.root, infer)
        self.assertIn("Slide 5\nObserved 5.jpg", body)
        self.assertEqual([path.name for flag, path in prompts if flag], [f"{i}.jpg" for i in range(1, 6)])

    def test_settings_old_key_and_independent_roles(self):
        path = self.root / ".reels-preferences.json"
        path.write_text('{"executor":"local"}')
        cli = [sys.executable, str(SKILLS / "reels-settings/scripts/preferences.py"), "--project", str(self.root)]
        def prefs(*args):
            return json.loads(subprocess.check_output(cli + list(args), env=self.env))
        self.assertEqual(prefs("show")["publication_analysis_engine"]["value"], "local")
        prefs("set", "project", "profile_review_engine", "agent")
        prefs("set", "project", "verification_role", "publication")
        result = prefs("reset", "project", "publication_analysis_engine")
        self.assertEqual(result["executor"]["value"], "ask")
        self.assertEqual(result["profile_review_engine"]["value"], "agent")
        self.assertEqual(result["verification_role"]["value"], "publication")


try:
    import instaloader
except ImportError:
    instaloader = None


@unittest.skipUnless(instaloader, "Optional public catalog adapter")
class PublicReader(unittest.TestCase):
    def test_cross_tab_identity_interruption_and_listing_limit(self):
        from datetime import datetime
        def post(code, typename):
            return SimpleNamespace(_node={}, shortcode=code, typename=typename, date_utc=datetime(2026, 11, 10))
        first = post("A", "GraphImage")
        def reels():
            yield post("R", "GraphVideo")
            raise instaloader.exceptions.ConnectionException("Interrupted")
        profile = SimpleNamespace(is_private=False, full_name="Name", biography="Bio", external_url="",
                                  profile_pic_url="avatar", get_reels=reels,
                                  get_posts=lambda: iter([first, post("B", "GraphImage")]))
        with patch.object(profile_source, "client"), patch.object(instaloader.Profile, "from_username", return_value=profile):
            result = profile_source.collect("reader", START, END, ["posts", "reels"], 1)
        self.assertEqual([p["code"] for p in result["publications"]], ["A", "R"])
        self.assertFalse(result["coverage"]["reels"]["complete"])
        self.assertFalse(result["coverage"]["posts"]["complete"])
        first._node["product_type"] = "clips"
        profile.get_reels = lambda: iter([first])
        with patch.object(profile_source, "client"), patch.object(instaloader.Profile, "from_username", return_value=profile):
            result = profile_source.collect("reader", START, END, ["posts", "reels"], 10)
        self.assertEqual(sum(p["code"] == "A" for p in result["publications"]), 1)
        self.assertTrue(result["coverage"]["posts"]["complete"])

    def test_one_unavailable_slide_retry_and_cached_read(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = Mock(return_value=nullcontext(SimpleNamespace(headers={"Content-Type": "image/jpeg"}, iter_content=lambda n: [b"media"])))
            loader = SimpleNamespace(context=SimpleNamespace(get_raw=raw))
            slides = [SimpleNamespace(is_video=False, display_url="https://example.org/a"), None]
            def nodes(start, end):
                return iter([slides[start]] if slides[start] else [])
            post = SimpleNamespace(owner_username="reader", caption="Caption", mediacount=2,
                                   typename="GraphSidecar", get_sidecar_nodes=nodes)
            with patch.object(profile_source, "client", return_value=loader), patch.object(instaloader.Post, "from_shortcode", return_value=post):
                manifest = profile_source.fetch_post(root, "reader", "X")
                partial = json.loads(manifest.read_text())
                self.assertFalse(partial["complete"])
                self.assertEqual(partial["slides"][1]["number"], 2)
                slides[1] = SimpleNamespace(is_video=True, video_url="https://example.org/b")
                profile_source.fetch_post(root, "reader", "X")
                self.assertEqual(raw.call_count, 2)
                full = json.loads(manifest.read_text())
                self.assertTrue(full["complete"])
                self.assertEqual(full["slides"][1]["kind"], "video")
            with patch.object(profile_source, "client", side_effect=AssertionError("cache requested network")):
                self.assertEqual(profile_source.fetch_post(root, "reader", "X"), manifest)
