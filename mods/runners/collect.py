#!/usr/bin/env python3
"""Lists the GitHub Actions jobs that hold or wait for a runner, across every
repository the signed-in `gh` user owns.

GitHub has no account-wide view of running jobs, so this asks each repository.
Every request carries the ETag of the last answer, and an unchanged answer (304)
does not count against the rate limit, which is what makes asking this often
affordable. Prints a table, or the snapshot the Herdr mod reads with --json.
"""

import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path

HOST = "api.github.com"
# GitHub allows an account 100 concurrent requests, shared with everything else using it.
WORKERS = 32
# A personal account's limits: https://docs.github.com/en/actions/reference/limits
MACOS_SLOTS = 5
TOTAL_SLOTS = 20
# macOS first: it is the scarce one.
SYSTEMS = ["macOS", "Windows", "Linux", "Other"]

# The 100 most recently pushed. Looking in each repository for workflow files would
# narrow this down, and takes GitHub longer than asking all of them for their runs.
REPOS_QUERY = """{
  viewer {
    repositories(first: 100, isArchived: false, ownerAffiliations: [OWNER], orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes { nameWithOwner }
    }
  }
}"""


class Failure(Exception):
    """A problem worth showing as is."""


class Stop(Failure):
    """A refusal that every further request would meet too."""


class Limited(Stop):
    def __init__(self, until):
        self.until = until
        super().__init__(f"GitHub rate limit reached, retrying at {datetime.fromtimestamp(until):%H:%M}")


def epoch(stamp):
    return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()) if stamp else 0


def system(labels):
    text = " ".join(labels).lower()
    if re.search(r"\b(macos|xcode|mac|darwin)", text):
        return "macOS"
    if "windows" in text:
        return "Windows"
    if re.search(r"ubuntu|linux", text):
        return "Linux"
    return "Other"


def hosted(labels):
    """Standard GitHub-hosted runners, the ones the account's slots apply to."""
    return len(labels) == 1 and bool(re.match(r"(macos|xcode|ubuntu|windows)-", labels[0]))


def limited_until(status, headers, now):
    """When to try again if this answer is a rate limit, else None."""
    if status not in (403, 429):
        return None
    if headers.get("retry-after", "").isdigit():
        return now + int(headers["retry-after"])
    if headers.get("x-ratelimit-remaining") == "0":
        return int(headers.get("x-ratelimit-reset", now + 60))
    return now + 60 if status == 429 else None


class GitHub:
    def __init__(self, token, seen):
        self.token = token
        self.seen = seen
        self.used = {}
        self.left = None
        self.stopped = None
        self.local = threading.local()

    def send(self, method, path, body, headers):
        for attempt in range(2):
            conn = getattr(self.local, "conn", None)
            if conn is None:
                conn = self.local.conn = http.client.HTTPSConnection(HOST, timeout=15)
            try:
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                data = response.read()
                return response.status, {k.lower(): v for k, v in response.getheaders()}, data
            except (OSError, http.client.HTTPException) as error:
                conn.close()
                self.local.conn = None
                if attempt:
                    raise Failure(f"GitHub is unreachable ({error})") from error

    def request(self, method, path, body=None, etag=None):
        # Requests still queued when GitHub refused one are never sent.
        if self.stopped:
            raise self.stopped
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "python-http-client",
        }
        if etag:
            headers["If-None-Match"] = etag
        status, found, data = self.send(method, path, body, headers)
        if found.get("x-ratelimit-resource") == "core":
            self.left = int(found["x-ratelimit-remaining"])
        until = limited_until(status, found, int(time.time()))
        if until:
            self.stopped = Limited(until)
        elif status == 401:
            self.stopped = Stop("GitHub refused the token, run gh auth login")
        if self.stopped:
            raise self.stopped
        return status, found, data

    def page(self, path, key, trim):
        """One page as [total, items], from memory when GitHub says it is unchanged."""
        etag, value = self.seen.get(path, (None, None))
        status, headers, data = self.request("GET", path, etag=etag)
        if status == 200:
            body = json.loads(data)
            etag, value = headers.get("etag"), [body["total_count"], [trim(x) for x in body[key]]]
        elif status == 404:
            etag, value = None, [0, []]
        elif status != 304:
            raise Failure(f"GitHub answered {status}")
        self.used[path] = (etag, value)
        return value

    def listing(self, path, key, trim):
        total, items = self.page(f"{path}per_page=100", key, trim)
        items = list(items)
        for number in range(2, -(-total // 100) + 1):
            items += self.page(f"{path}per_page=100&page={number}", key, trim)[1]
        return items

    def repositories(self):
        status, _, data = self.request("POST", "/graphql", json.dumps({"query": REPOS_QUERY}))
        answer = json.loads(data) if status == 200 else {}
        if not answer.get("data"):
            raise Failure("GitHub did not list the repositories")
        return [repo["nameWithOwner"] for repo in answer["data"]["viewer"]["repositories"]["nodes"]]

    def runs(self, repo, status):
        return self.listing(f"/repos/{repo}/actions/runs?status={status}&", "workflow_runs", trim_run)

    def jobs(self, repo, run):
        return self.listing(f"/repos/{repo}/actions/runs/{run}/jobs?", "jobs", trim_job)


def trim_run(run):
    return {"id": run["id"], "workflow": run["name"], "event": run["event"], "branch": run["head_branch"]}


def trim_job(job):
    return {k: job[k] for k in ("id", "name", "status", "labels", "html_url", "created_at", "started_at")}


def entry(repo, run, job):
    """A job as shown, or None when it neither holds a runner nor waits for one."""
    if job["status"] not in ("in_progress", "queued"):
        return None
    running = job["status"] == "in_progress"
    return {
        "id": job["id"],
        "repo": repo,
        "name": job["name"],
        "workflow": run["workflow"],
        "event": run["event"],
        "branch": run["branch"],
        "system": system(job["labels"]),
        "label": ", ".join(job["labels"]),
        "hosted": hosted(job["labels"]),
        "running": running,
        "since": epoch(job["started_at"] if running else job["created_at"]),
        "url": job["html_url"],
    }


def order(jobs):
    return sorted(jobs, key=lambda j: (SYSTEMS.index(j["system"]), not j["running"], j["since"], j["id"]))


def collect(github, known=()):
    """The repositories, their active jobs, and the repositories that could not be read in full.
    The known ones are asked while GitHub is still listing them, and stand in if it cannot."""
    repos, jobs, unread, runs, pending = list(known), [], {}, set(), {}
    with ThreadPoolExecutor(WORKERS) as pool:

        def ask(names):
            for repo in names:
                for status in ("in_progress", "queued"):
                    pending[pool.submit(github.runs, repo, status)] = repo, None

        listing = pool.submit(github.repositories)
        pending[listing] = None, None
        ask(known)
        while pending:
            for future in wait(pending, return_when=FIRST_COMPLETED).done:
                repo, run = pending.pop(future)
                try:
                    found = future.result()
                except Failure as error:
                    if isinstance(error, Stop) or (future is listing and not known):
                        raise
                    if repo:
                        unread[repo] = error
                    continue
                if future is listing:
                    repos = found
                    ask([name for name in found if name not in known])
                elif run:
                    jobs += filter(None, (entry(repo, run, job) for job in found))
                else:
                    # A run can change status between the two questions and answer both.
                    for new in found:
                        if new["id"] not in runs:
                            runs.add(new["id"])
                            pending[pool.submit(github.jobs, repo, new["id"])] = repo, new
    jobs = [job for job in jobs if job["repo"] in repos]
    failed = [repo for repo in repos if repo in unread]
    if repos and not jobs and len(failed) == len(repos):
        raise unread[repos[0]]
    return repos, order(jobs), sorted(failed)


def state_file():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "github-runners" / "state.json"


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(state))
    temporary.replace(path)


def token():
    # The Herdr app's PATH misses tools that version managers add for interactive shells.
    home = Path.home()
    extra = [home / ".local/share/mise/shims", home / ".local/bin", "/opt/homebrew/bin", "/usr/local/bin"]
    path = os.pathsep.join([os.environ.get("PATH", ""), *map(str, extra)])
    try:
        found = subprocess.run(
            ["/usr/bin/env", "gh", "auth", "token"],
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": path},
        )
    except OSError as error:
        raise Failure("gh is not installed") from error
    if found.returncode == 127:
        raise Failure("gh is not installed")
    if found.returncode or not found.stdout.strip():
        raise Failure("gh is not signed in, run gh auth login")
    return found.stdout.strip()


def snapshot():
    path = state_file()
    state = load(path)
    now = int(time.time())
    if state.get("limited", 0) > now:
        raise Limited(state["limited"])
    github = GitHub(token(), state.get("seen", {}))
    try:
        repos, jobs, unread = collect(github, state.get("repos", ()))
    except Stop as error:
        state["seen"] = {**github.seen, **github.used}
        if isinstance(error, Limited):
            state["limited"] = error.until
        else:
            # With no known repositories, the next check starts with a single request.
            state["repos"] = []
        save(path, state)
        raise
    # What failed this time keeps its last ETag; what is no longer asked for goes.
    kept = {p: v for p, v in github.seen.items() if any(p.startswith(f"/repos/{repo}/") for repo in unread)}
    save(path, {"repos": repos, "seen": {**kept, **github.used}})
    found = {"at": int(time.time()), "repos": len(repos), "jobs": jobs, "unread": unread, "left": github.left}
    return {**found, **slots(jobs, now, unread)}


def slots(jobs, now, unread=()):
    """How full the account's macOS slots are, and whether the queue is GitHub's:
    slots are free, yet a job has waited longer than a runner takes to start.
    A repository that could not be read may hold the slots that look free."""
    ours = [j for j in jobs if j["hosted"]]
    busy = [j for j in ours if j["running"]]
    mac = sum(j["system"] == "macOS" for j in busy)
    late = any(j["system"] == "macOS" and not j["running"] and now - j["since"] > 120 for j in ours)
    return {
        "macos": {"used": mac, "slots": MACOS_SLOTS},
        "starved": not unread and late and mac < MACOS_SLOTS and len(busy) < TOTAL_SLOTS,
    }


def duration(seconds):
    minutes = seconds // 60
    if minutes < 1:
        return "<1m"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h {minutes % 60}m"
    return f"{minutes // 1440}d {minutes // 60 % 24}h"


def table(snap):
    now, lines = snap["at"], []
    for name in SYSTEMS:
        jobs = [j for j in snap["jobs"] if j["system"] == name]
        if not jobs:
            continue
        running = sum(j["running"] for j in jobs)
        lines.append(f"{name}: {running} running, {len(jobs) - running} queued")
        if name == "macOS" and snap["starved"]:
            free = snap["macos"]["slots"] - snap["macos"]["used"]
            lines.append(f"  {free} of {snap['macos']['slots']} slots free: the queue is waiting for GitHub")
        rows = [
            (
                "running" if j["running"] else "queued",
                duration(now - j["since"]),
                j["repo"].split("/")[1],
                j["name"],
                f"{j['workflow']}, {j['event']} on {j['branch']}",
                j["label"],
            )
            for j in jobs
        ]
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        lines += ["  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows]
        lines.append("")
    if not lines:
        lines.append(f"No active jobs in {snap['repos']} repositories.")
    if snap["unread"]:
        lines.append(f"Could not read: {', '.join(snap['unread'])}")
    return "\n".join(lines).rstrip()


def main():
    as_json = "--json" in sys.argv[1:]
    try:
        snap = snapshot()
    except Failure as error:
        if as_json:
            print(json.dumps({"error": str(error)}))
            return 0
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(snap) if as_json else table(snap))
    return 0


if __name__ == "__main__":
    sys.exit(main())
