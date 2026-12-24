import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "mods" / "runners"))
import collect

NOW = 1_800_000_000


def job(**over):
    return {
        "id": 1,
        "name": "Build",
        "status": "queued",
        "labels": ["macos-latest"],
        "html_url": "https://github.com/o/r/actions/runs/9/job/1",
        "created_at": "2026-12-24T14:00:00Z",
        "started_at": "2026-12-24T14:05:00Z",
        **over,
    }


RUN = {"id": 9, "workflow": "CI", "event": "push", "branch": "main"}


class FakeGitHub(collect.GitHub):
    """Answers from a dict of path to (etag, body), or to a status or exception for a failure."""

    def __init__(self, answers, repos=("o/r",), seen=None):
        super().__init__("token", seen or {})
        nodes = [{"nameWithOwner": repo} for repo in repos]
        self.answers = {"/graphql": (None, {"data": {"viewer": {"repositories": {"nodes": nodes}}}}), **answers}
        self.sent = []

    def send(self, method, path, body, headers):
        answer = self.answers.get(path, ("empty", {"total_count": 0, "workflow_runs": [], "jobs": []}))
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            self.sent.append((path, answer))
            return answer, {}, b""
        etag, found = answer
        status = 304 if etag and headers.get("If-None-Match") == etag else 200
        self.sent.append((path, status))
        return status, {"etag": etag}, b"" if status == 304 else json.dumps(found).encode()


def runs_path(repo, status, page=""):
    return f"/repos/{repo}/actions/runs?status={status}&per_page=100{page}"


def jobs_path(repo, run, page=""):
    return f"/repos/{repo}/actions/runs/{run}/jobs?per_page=100{page}"


def runs(*ids):
    found = [{"id": i, "name": "CI", "event": "push", "head_branch": "main"} for i in ids]
    return {"total_count": len(ids), "workflow_runs": found}


class Labels(unittest.TestCase):
    def test_system(self):
        for labels, expected in {
            ("macos-latest",): "macOS",
            ("xcode-27",): "macOS",
            ("namespace-profile-mac-large",): "macOS",
            ("self-hosted", "macOS", "ARM64"): "macOS",
            ("windows-2025",): "Windows",
            ("ubuntu-24.04-arm",): "Linux",
            ("self-hosted", "Linux"): "Linux",
            ("bigbox",): "Other",
            (): "Other",
        }.items():
            self.assertEqual(collect.system(list(labels)), expected, labels)

    def test_only_standard_runners_take_slots(self):
        self.assertTrue(collect.hosted(["xcode-27"]))
        self.assertFalse(collect.hosted(["self-hosted", "macOS"]))
        self.assertFalse(collect.hosted(["namespace-profile-mac-large"]))


class Entries(unittest.TestCase):
    def test_running_counts_from_start_and_queued_from_creation(self):
        running = collect.entry("o/r", RUN, job(status="in_progress"))
        queued = collect.entry("o/r", RUN, job())
        self.assertEqual(running["since"] - queued["since"], 300)

    def test_jobs_without_a_claim_on_a_runner_are_left_out(self):
        for status in ("completed", "waiting", "pending", "requested"):
            self.assertIsNone(collect.entry("o/r", RUN, job(status=status)))

    def test_macos_first_then_running_then_longest(self):
        made = [
            collect.entry("o/r", RUN, job(id=1, labels=["ubuntu-latest"], status="in_progress")),
            collect.entry("o/r", RUN, job(id=2, created_at="2026-12-24T14:02:00Z")),
            collect.entry("o/r", RUN, job(id=3)),
            collect.entry("o/r", RUN, job(id=4, status="in_progress")),
        ]
        self.assertEqual([j["id"] for j in collect.order(made)], [4, 3, 2, 1])


class Slots(unittest.TestCase):
    def jobs(self, running, waited, labels=("macos-latest",)):
        mac = {"system": "macOS", "hosted": collect.hosted(list(labels))}
        return [{**mac, "running": True, "since": NOW}] * running + [{**mac, "running": False, "since": NOW - waited}]

    def test_free_slots_and_an_old_queue_is_github(self):
        self.assertTrue(collect.slots(self.jobs(1, 600), NOW)["starved"])

    def test_full_slots_are_ours(self):
        found = collect.slots(self.jobs(5, 600), NOW)
        self.assertEqual((found["starved"], found["macos"]["used"]), (False, 5))

    def test_a_fresh_queue_is_normal(self):
        self.assertFalse(collect.slots(self.jobs(1, 30), NOW)["starved"])

    def test_self_hosted_queue_is_not_github(self):
        self.assertFalse(collect.slots(self.jobs(0, 600, ("self-hosted", "macOS")), NOW)["starved"])

    def test_an_unread_repository_may_hold_the_slots(self):
        self.assertFalse(collect.slots(self.jobs(1, 600), NOW, ["o/r"])["starved"])

    def test_the_total_limit_also_explains_a_queue(self):
        linux = [{"system": "Linux", "hosted": True, "running": True, "since": NOW}] * 19
        self.assertFalse(collect.slots(self.jobs(1, 600) + linux, NOW)["starved"])


class Collecting(unittest.TestCase):
    def test_unchanged_answers_come_from_memory(self):
        answers = {
            runs_path("o/r", "queued"): ("a", runs(9)),
            jobs_path("o/r", 9): ("b", {"total_count": 1, "jobs": [job()]}),
        }
        first = FakeGitHub(answers)
        found = collect.collect(first)
        second = FakeGitHub(answers, seen=json.loads(json.dumps(first.used)))
        self.assertEqual(collect.collect(second), found)
        self.assertEqual((len(found[1]), found[2], {s for p, s in second.sent if p != "/graphql"}), (1, [], {304}))

    def test_a_run_answering_both_questions_counts_once(self):
        answers = {
            runs_path("o/r", "queued"): ("a", runs(9)),
            runs_path("o/r", "in_progress"): ("a", runs(9)),
            jobs_path("o/r", 9): ("b", {"total_count": 1, "jobs": [job()]}),
        }
        self.assertEqual(len(collect.collect(FakeGitHub(answers))[1]), 1)

    def test_the_current_list_decides_and_not_the_known_one(self):
        answers = {
            path: ("a", body)
            for repo, run in (("o/new", 1), ("o/gone", 2))
            for path, body in (
                (runs_path(repo, "queued"), runs(run)),
                (jobs_path(repo, run), {"total_count": 1, "jobs": [job(id=run)]}),
            )
        }
        repos, found, _ = collect.collect(FakeGitHub(answers, ["o/new"]), known=["o/gone"])
        self.assertEqual((repos, [j["repo"] for j in found]), (["o/new"], ["o/new"]))

    def test_every_page_of_a_big_matrix(self):
        pages = [[job(id=n) for n in range(start, start + size)] for start, size in ((0, 100), (100, 30))]
        answers = {
            runs_path("o/r", "queued"): ("a", runs(9)),
            jobs_path("o/r", 9): ("b", {"total_count": 130, "jobs": pages[0]}),
            jobs_path("o/r", 9, "&page=2"): ("c", {"total_count": 130, "jobs": pages[1]}),
        }
        self.assertEqual(len(collect.collect(FakeGitHub(answers))[1]), 130)

    def test_one_unreadable_repository_is_named(self):
        answers = {
            runs_path("o/bad", "queued"): collect.Failure("GitHub answered 502"),
            runs_path("o/r", "queued"): ("a", runs(9)),
            jobs_path("o/r", 9): ("b", {"total_count": 1, "jobs": [job()]}),
        }
        _, found, unread = collect.collect(FakeGitHub(answers, ["o/bad", "o/r"]))
        self.assertEqual((len(found), unread), (1, ["o/bad"]))

    def test_nothing_readable_is_an_error_and_not_an_empty_list(self):
        with self.assertRaises(collect.Failure):
            collect.collect(FakeGitHub({runs_path("o/r", "queued"): collect.Failure("offline")}))

    def test_a_failed_run_leaves_the_others(self):
        answers = {
            runs_path("o/r", "queued"): ("a", runs(1, 2)),
            jobs_path("o/r", 1): 502,
            jobs_path("o/r", 2): ("b", {"total_count": 1, "jobs": [job()]}),
        }
        _, found, unread = collect.collect(FakeGitHub(answers))
        self.assertEqual((len(found), unread), (1, ["o/r"]))

    def test_the_known_repositories_stand_in_for_a_failed_list(self):
        answers = {
            "/graphql": 502,
            runs_path("o/r", "queued"): ("a", runs(9)),
            jobs_path("o/r", 9): ("b", {"total_count": 1, "jobs": [job()]}),
        }
        repos, found, unread = collect.collect(FakeGitHub(answers), known=["o/r"])
        self.assertEqual((repos, len(found), unread), (["o/r"], 1, []))
        with self.assertRaises(collect.Failure):
            collect.collect(FakeGitHub(answers))

    def test_the_runs_of_one_repository_are_read_at_once(self):
        together = threading.Barrier(4, timeout=5)

        class Slow(FakeGitHub):
            def send(self, method, path, body, headers):
                if path.endswith("/jobs?per_page=100"):
                    together.wait()
                return super().send(method, path, body, headers)

        collect.collect(Slow({runs_path("o/r", "queued"): ("a", runs(1, 2, 3, 4))}))
        self.assertFalse(together.broken)


class Refusals(unittest.TestCase):
    known = tuple(f"o/{n}" for n in range(20))

    def test_nothing_is_sent_after_one(self):
        for status, expected in ((429, collect.Limited), (401, collect.Stop)):
            github = FakeGitHub({runs_path("o/3", "in_progress"): status}, self.known)
            with mock.patch.object(collect, "WORKERS", 1), self.assertRaises(expected):
                collect.collect(github, self.known)
            self.assertEqual(github.sent[-1], (runs_path("o/3", "in_progress"), status))

    def check(self, state, answers):
        github = FakeGitHub(answers, self.known, state.get("seen"))
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(collect, "state_file", lambda: Path(folder) / "state.json"),
            mock.patch.object(collect, "token", lambda: "token"),
            mock.patch.object(collect, "GitHub", lambda *_: github),
        ):
            collect.save(collect.state_file(), state)
            with self.assertRaises(collect.Stop):
                collect.snapshot()
            return github, collect.load(collect.state_file())

    def test_a_refused_token_is_tried_with_one_request_next_time(self):
        refused = {"/graphql": 401, **{runs_path(repo, "in_progress"): 401 for repo in self.known}}
        _, state = self.check({"repos": self.known, "seen": {}}, refused)
        github, _ = self.check(state, refused)
        self.assertEqual(github.sent, [("/graphql", 401)])

    def test_a_limit_keeps_what_was_read_and_sends_nothing_until_it_ends(self):
        with mock.patch.object(collect, "WORKERS", 1):
            _, state = self.check({"repos": self.known}, {runs_path("o/3", "in_progress"): 429})
        self.assertIn(runs_path("o/0", "queued"), state["seen"])
        self.assertEqual(self.check(state, {})[0].sent, [])


class RateLimits(unittest.TestCase):
    def test_when_to_try_again(self):
        for status, headers, expected in [
            (200, {}, None),
            (403, {}, None),
            (403, {"retry-after": "30"}, NOW + 30),
            (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 900)}, NOW + 900),
            (429, {}, NOW + 60),
        ]:
            self.assertEqual(collect.limited_until(status, headers, NOW), expected)


class Table(unittest.TestCase):
    def test_says_who_and_why(self):
        jobs = [collect.entry("o/koan", RUN, job(status="in_progress")), collect.entry("o/sando", RUN, job(id=2))]
        now = jobs[1]["since"] + 3900
        text = collect.table({"at": now, "repos": 2, "jobs": jobs, "unread": [], **collect.slots(jobs, now)})
        self.assertIn("macOS: 1 running, 1 queued", text)
        self.assertIn("4 of 5 slots free: the queue is waiting for GitHub", text)
        self.assertRegex(text, r"queued +1h 5m +sando +Build +CI, push on main +macos-latest")

    def test_nothing_active(self):
        snap = {"at": NOW, "repos": 3, "jobs": [], "unread": [], **collect.slots([], NOW)}
        self.assertEqual(collect.table(snap), "No active jobs in 3 repositories.")


if __name__ == "__main__":
    unittest.main()
