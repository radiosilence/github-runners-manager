export const SYSTEMS = ["macOS", "Windows", "Linux", "Other"];

export function duration(seconds) {
  const m = Math.floor(seconds / 60);
  if (m < 1) return "<1m";
  if (m < 60) return `${m}m`;
  if (m < 1440) return `${Math.floor(m / 60)}h ${m % 60}m`;
  return `${Math.floor(m / 1440)}d ${Math.floor(m / 60) % 24}h`;
}

export const short = (repo) => repo.split("/").pop();

/** One entry per system with active jobs, macOS first, each saying which repositories the jobs belong to. */
export function groups(jobs) {
  return SYSTEMS.map((system) => {
    const mine = jobs.filter((j) => j.system === system);
    const repos = new Map();
    for (const j of mine) repos.set(j.repo, (repos.get(j.repo) ?? 0) + 1);
    const running = mine.filter((j) => j.running).length;
    return {
      system,
      jobs: mine,
      running,
      queued: mine.length - running,
      repos: [...repos].map(([repo, count]) => ({ repo: short(repo), count })).sort((a, b) => b.count - a.count || a.repo.localeCompare(b.repo)),
    };
  }).filter((g) => g.jobs.length);
}

/** Seconds between checks: fewer when little is left of the hourly rate limit, which other tools share. */
export const interval = (snap) => (snap?.left != null && snap.left < 1000 ? 120 : 30);

/** Why macOS jobs are queued, when the snapshot can tell. */
export function reason(snap) {
  const { used, slots } = snap.macos;
  if (used >= slots) return `All ${slots} slots are in use.`;
  if (snap.starved) return `${slots - used} of ${slots} slots are free. The queue is waiting for GitHub to start a runner.`;
  return null;
}
