"""Cut a release from the changelog fragments that have landed on the base branch.

ship no longer bumps the version inside a pull request: every PR touching the
same version line, lock file and changelog meant that merging one made the
rest unmergeable. A PR now carries only its changelog fragment
(`<fragment_dir>/<KEY>.<type>.txt`), a file of its own that cannot collide,
and this runs after the merge, on the base branch, in the repo's release
workflow (.github/workflows/release.yaml).

A change that lands without a fragment (a PR merged by hand rather than by
`ship --merge`, or a direct push) is released too: each change since the last
release that added no fragment gets one written for it, its commit subject as
the changelog entry. A change is a commit on the branch's first-parent line,
so a PR merged with a merge commit counts once, as a whole (titled from the
merge's body, where GitHub puts the PR title), and not commit by commit.
Release commits and promotions are skipped, as is any commit whose subject
matches [changelog] skip_commit_pattern (a regex, for a repo's automated
content commits). Before the first release tag there is no baseline, so only
fragments count.

One run releases everything pending: if three PRs merged while CI was busy,
they ship together as one version. Every release bumps the patch number,
whatever the fragment types. A minor or major version is a person's call:
`bumpversion-vg minor` (or `major`) in a PR, and the next release ships that
version as it is instead of bumping past it.

Releasing means: bump the version file, set the same version in the lock file,
build the changelog with the configured command (which consumes the
fragments), commit as "Release vX.Y.Z", tag vX.Y.Z on that commit, and push
both. The workflow serializes runs, and the push is fast-forward only, so two
releases can never claim the same number. A run that lost the race, because
another push reached the branch after it checked out, releases nothing and
ends successfully: that push started a run of its own, queued behind this one,
which releases whatever is still pending.

This file is installed by vibegrunt-init as .github/vibegrunt_release.py and
run by .github/workflows/release.yaml. It needs only Python 3.11+ and git, so
the workflow does not have to install vibegrunt (a private repository). Do not
edit the copy in a repo: vibegrunt-update overwrites it. Change it in vibegrunt
(src/vibegrunt/templates/vibegrunt_release.py).

Usage (from the repo root):
  python3 .github/vibegrunt_release.py            # release if anything is pending
  python3 .github/vibegrunt_release.py --check    # print the version a release would produce

Prints `version=X.Y.Z` and `released=true|false` on the last two lines, and
appends the same to $GITHUB_OUTPUT when set.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import tomllib
from pathlib import Path

# Defaults for the .vibegrunt.toml keys this reads; the same as
# vibegrunt.config.DEFAULTS (a test keeps them in step).
DEFAULT_VERSION = {"file": "pyproject.toml"}
DEFAULT_CHANGELOG = {
    "enabled": "true",
    "fragment_dir": "docs/changelog.d",
    "build_command": "towncrier build --yes --version {version}",
    "post_build_command": "",
    "skip_commit_pattern": "",
}
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")

# Commit subject prefix the release commit carries, so tooling can tell a
# release commit from a merged PR.
RELEASE_SUBJECT = "Release v{version}"
# Commits that are not changes of their own: this script's release and changelog
# commits, and promote's merge of already-released work.
NOT_A_CHANGE_SUBJECTS = ("Release v", "Changelog ", "Promote ")
# The fragment type written for a commit that brought none, ship's own default.
COMMIT_FRAGMENT_TYPE = "feature"
# towncrier's prefix for a fragment with no issue (its orphan_prefix default).
ORPHAN_PREFIX = "+"


class ReleaseError(RuntimeError):
    """A release step failed; the message says which."""


def load_config(repo_root: Path) -> dict:
    """The [version] and [changelog] sections of .vibegrunt.toml, over the defaults."""
    config_file = repo_root / ".vibegrunt.toml"
    data = tomllib.loads(config_file.read_text()) if config_file.exists() else {}
    return {"version": {**DEFAULT_VERSION, **data.get("version", {})},
            "changelog": {**DEFAULT_CHANGELOG, **data.get("changelog", {})}}


def find_repo_root() -> Path | None:
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def bump_semver(version: str) -> str:
    # fullmatch: a pre-release or 4-part version (1.2.3.dev1, 1.2.3.4) is not
    # ours to bump, and a prefix match would silently drop the suffix.
    match = SEMVER.fullmatch(version)
    if not match:
        raise ReleaseError(f"cannot bump version {version!r}: expected exactly MAJOR.MINOR.PATCH; "
                           f"fix the version file")
    major, minor, patch = (int(group) for group in match.groups())
    return f"{major}.{minor}.{patch + 1}"


# The version line in each pyproject.toml layout: PEP 621 first, then Poetry.
PYPROJECT_VERSION = [re.compile(r'(\[project](?:(?!\n\[).)*?\nversion\s*=\s*")([^"]*)(")', re.DOTALL),
                     re.compile(r'(\[tool\.poetry](?:(?!\n\[).)*?\nversion\s*=\s*")([^"]*)(")', re.DOTALL)]


def read_version(version_file: str, repo_root: Path) -> str:
    if version_file == "none":
        return "0.0.0"
    path = repo_root / version_file
    if version_file == "pyproject.toml":
        data = tomllib.loads(path.read_text())
        version = data.get("project", {}).get("version") or data.get("tool", {}).get("poetry", {}).get("version")
        if not version:
            raise ReleaseError("pyproject.toml has no [project] or [tool.poetry] version")
        return version
    if version_file == "package.json":
        return json.loads(path.read_text())["version"]
    return path.read_text().strip()


def write_version(version_file: str, repo_root: Path, version: str) -> None:
    path = repo_root / version_file
    if version_file == "pyproject.toml":
        text = path.read_text()
        for pattern in PYPROJECT_VERSION:
            text, count = pattern.subn(rf"\g<1>{version}\g<3>", text, count=1)
            if count:
                path.write_text(text)
                return
        raise ReleaseError("pyproject.toml has no [project] or [tool.poetry] version line to bump")
    if version_file == "package.json":
        data = json.loads(path.read_text())
        data["version"] = version
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return
    path.write_text(version + "\n")


def run(cmd, cwd, check=True, capture=False):
    """Run a command (a list, or a string for the shell), echoing it first."""
    shown = cmd if isinstance(cmd, str) else shlex.join(cmd)
    print(f"+ {shown}", flush=True)
    result = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), text=True,
                            capture_output=capture, check=False)
    if check and result.returncode != 0:
        detail = (result.stderr or "").strip() if capture else ""
        raise ReleaseError(f"`{shown}` failed with exit code {result.returncode}" + (f": {detail}" if detail else ""))
    return result


def is_fragment_name(name: str) -> bool:
    """A `<name>.<type>[.<n>].<ext>` file name, not towncrier's .gitkeep or a README."""
    return not name.startswith(".") and name.count(".") >= 2


def pending_fragments(repo_root: Path, fragment_dir: str) -> list[Path]:
    """Changelog fragments waiting for a release: files directly in fragment_dir
    with a fragment name."""
    directory = repo_root / fragment_dir
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.iterdir() if path.is_file() and is_fragment_name(path.name))


def normalized_name(name: str) -> str:
    """A package name as uv writes it in uv.lock (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def sync_lock_file(version_file: str, repo_root: Path, version: str) -> None:
    """Set the project's own version in its lock file, which is the only line a
    bump changes there.

    Edited in place rather than re-resolved: `uv lock` or `npm install` in CI
    would need every dependency source reachable (zebratron pins vibegrunt over
    ssh), and could move other pins in a release commit nobody reviews.
    poetry.lock does not record the project's own version, so it is left alone.
    """
    if version_file == "pyproject.toml":
        lock = repo_root / "uv.lock"
        if not lock.exists():
            return
        project = tomllib.loads((repo_root / "pyproject.toml").read_text()).get("project", {})
        if "name" not in project:
            return
        pattern = re.compile(r'(\[\[package]]\nname = "' + re.escape(normalized_name(project["name"]))
                             + r'"\nversion = ")[^"]*(")')
        text, count = pattern.subn(rf"\g<1>{version}\g<2>", lock.read_text(), count=1)
        if count == 0:
            raise ReleaseError(f"uv.lock has no entry for {project['name']}; run `uv lock` and commit it")
        lock.write_text(text)
    elif version_file == "package.json":
        lock = repo_root / "package-lock.json"
        if not lock.exists():
            return
        data = json.loads(lock.read_text())
        data["version"] = version
        if "" in data.get("packages", {}):
            data["packages"][""]["version"] = version
        lock.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def build_changelog(changelog: dict, version: str, repo_root: Path, fragments: list[Path]) -> None:
    """Run the configured changelog build, or drop the fragments when there is none,
    so they are not released a second time."""
    build_command = changelog.get("build_command", "") if changelog.get("enabled") in (True, "true") else ""
    if build_command:
        run(build_command.replace("{version}", version), repo_root)
        post = changelog.get("post_build_command", "")
        if post:
            run(post.replace("{version}", version), repo_root)
    left = [path for path in fragments if path.exists()]
    if left:
        run(["git", "rm", "--quiet", "--"] + [str(path.relative_to(repo_root)) for path in left], repo_root)


def write_outputs(version: str, released: bool) -> None:
    lines = [f"version={version}", f"released={'true' if released else 'false'}"]
    print("\n".join(lines))
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a") as output:
            output.write("\n".join(lines) + "\n")


def semver_key(version: str) -> tuple[int, ...]:
    """MAJOR.MINOR.PATCH as numbers for comparison; anything else sorts lowest."""
    match = SEMVER.fullmatch(version)
    return tuple(int(group) for group in match.groups()) if match else (-1,)


def last_released_version(repo_root: Path) -> str | None:
    """The highest vX.Y.Z tag reachable from HEAD, or None before the first
    release. Only exact MAJOR.MINOR.PATCH tags count: a v2-dev or v1.2.3rc1 is
    not a release this made."""
    result = run(["git", "tag", "--merged", "HEAD", "--list", "v[0-9]*"], repo_root, capture=True)
    versions = [tag.removeprefix("v") for tag in result.stdout.split() if SEMVER.fullmatch(tag.removeprefix("v"))]
    return max(versions, key=semver_key) if versions else None


def unreleased_commits_without_fragments(repo_root: Path, fragment_dir: str, since_tag: str,
                                         skip_pattern: str = "") -> list[tuple[str, str]]:
    """(sha, title) of each change after since_tag, oldest first, that added no
    changelog fragment and is a change of its own: not a release, changelog or
    promote commit, and not matched by skip_pattern."""
    try:
        skip = re.compile(skip_pattern) if skip_pattern else None
    except re.error as e:
        raise ReleaseError(f"[changelog] skip_commit_pattern {skip_pattern!r} is not a valid regex: {e}")
    # One change per commit on the branch's own line (first parent): a merged
    # pull request is its merge commit, judged as a whole, so a PR whose
    # fragment came in its last commit is not also released commit by commit.
    log = run(["git", "log", "--reverse", "--first-parent", "--format=%H%x00%P%x00%s%x00%b%x1e",
               f"{since_tag}..HEAD"], repo_root, capture=True).stdout
    commits = []
    for record in log.split("\x1e"):
        if not record.strip():
            continue
        sha, parents, subject, body = record.strip("\n").split("\x00", 3)
        parents = parents.split()
        subject = subject.strip()
        if not subject or subject.startswith(NOT_A_CHANGE_SUBJECTS):
            continue
        if skip is not None and skip.search(subject):
            continue
        if not adds_fragment(repo_root, fragment_dir, parents[0] if parents else None, sha):
            commits.append((sha, change_title(subject, body, len(parents) > 1)))
    return commits


def adds_fragment(repo_root: Path, fragment_dir: str, parent: str | None, sha: str) -> bool:
    """Whether sha brought a fragment: for a merge, whether any commit of the
    merged branch added one, even if a later commit there removed it again, so
    a PR whose fragment was dropped before the merge is not given a second one.
    A merge inside the branch counts only for a fragment that none of its
    parents had (one written while resolving a conflict); one that brought the
    base branch in must not lend the branch the fragments of other PRs. Only
    what pending_fragments would release counts: adding just a .gitkeep, a
    README or a nested file is not a fragment."""
    if parent is None:
        argv = ["git", "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--diff-filter=A", sha]
    else:
        # --full-history: with a path limit git log otherwise prunes a side
        # branch that leaves the path as the first parent had it, which is
        # exactly a branch whose fragment came and went. --diff-merges=combined
        # lists a merge's file only when it differs from every parent.
        argv = ["git", "log", "--full-history", "--diff-merges=combined", "--format=", "--name-only",
                "--diff-filter=A", f"{parent}..{sha}"]
    added = run(argv + ["--", fragment_dir], repo_root, capture=True).stdout.splitlines()
    return any(Path(path).parent == Path(fragment_dir) and is_fragment_name(Path(path).name) for path in added)


def change_title(subject: str, body: str, is_merge: bool) -> str:
    """The changelog text for a change: its subject, or for a merge whose subject
    is git's or GitHub's boilerplate ("Merge pull request #12 from ..."), the
    first line of its body, which GitHub fills with the pull request's title."""
    if is_merge and subject.startswith("Merge "):
        first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
        if first_line:
            return first_line
    return subject


def write_commit_fragments(repo_root: Path, fragment_dir: str, commits: list[tuple[str, str]]) -> list[Path]:
    """A fragment per commit, named for its short sha, holding its subject. They
    are staged, since the changelog build removes fragments with `git rm`.

    The name starts with towncrier's orphan prefix "+": the sha is not an issue,
    and without it towncrier renders it through issue_format as a ticket link
    (plane.../browse/3dc38532/)."""
    directory = repo_root / fragment_dir
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for sha, subject in commits:
        path = directory / f"{ORPHAN_PREFIX}{sha[:8]}.{COMMIT_FRAGMENT_TYPE}.txt"
        path.write_text(subject + "\n")
        written.append(path)
    if written:
        run(["git", "add", "--"] + [str(path.relative_to(repo_root)) for path in written], repo_root)
    return written


def release(repo_root: Path, config: dict, check_only: bool = False, push: bool = True) -> tuple[str, bool]:
    """Release pending fragments, and the commits since the last release that
    brought none. Returns (version, released)."""
    version_file = config["version"]["file"]
    changelog = config["changelog"]
    fragment_dir = changelog.get("fragment_dir", "docs/changelog.d")
    fragments = pending_fragments(repo_root, fragment_dir)
    current = read_version(version_file, repo_root)
    if version_file == "none":
        if not fragments:
            print(f"No changelog fragments pending; v{current} stands.")
            return current, False
        return "0.0.0", consume_unversioned(repo_root, changelog, fragments, check_only, push)

    released = last_released_version(repo_root)
    bare_commits = (unreleased_commits_without_fragments(repo_root, fragment_dir, f"v{released}",
                                                         changelog.get("skip_commit_pattern", ""))
                    if released is not None else [])
    if not fragments and not bare_commits:
        print(f"Nothing pending; v{current} stands.")
        return current, False
    if bare_commits:
        print(f"{len(bare_commits)} commit(s) without a fragment: "
              + "; ".join(f"{sha[:8]} {subject}" for sha, subject in bare_commits))
    if not check_only:
        fragments = sorted(fragments + write_commit_fragments(repo_root, fragment_dir, bare_commits))

    if released is not None and semver_key(current) > semver_key(released):
        # A PR raised the version by hand since the last release (bumpversion-vg
        # minor/major): ship that version, don't bump past it.
        upcoming = current
    else:
        upcoming = bump_semver(current)
    if fragments:
        print(f"{len(fragments)} fragment(s) pending: {', '.join(path.name for path in fragments)}")
    print(f"release: v{released or current} -> v{upcoming}")
    if check_only:
        return upcoming, False

    tag = f"v{upcoming}"
    if run(["git", "ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/{tag}"], repo_root,
           check=False, capture=True).returncode == 0:
        raise ReleaseError(f"{tag} is already tagged on origin, but {version_file} says {current}; "
                           f"fix the version file or the tag by hand before releasing again")

    version = upcoming
    if version != current:
        write_version(version_file, repo_root, version)
    sync_lock_file(version_file, repo_root, version)
    build_changelog(changelog, version, repo_root, fragments)

    run(["git", "add", "--all", "--", "."], repo_root)
    subject = RELEASE_SUBJECT.format(version=version)
    body = "\n".join(f"- {path.name}" for path in fragments)
    run(["git", "commit", "--quiet", "-m", subject, "-m", body], repo_root)
    run(["git", "tag", "-a", tag, "-m", subject], repo_root)
    if push and not push_release(repo_root, [f"refs/tags/{tag}"]):
        return current, False
    return version, True


def push_release(repo_root: Path, extra_refs: list[str]) -> bool:
    """Push the release commit (and any tag) to the current branch on origin.

    Branch and tag in one atomic push, so a tag never points at a commit the
    branch does not have. Fast-forward only, so another push that reached the
    branch first rejects this one; that push started its own run, which
    releases what is still pending.

    :return: whether the push landed; False when another push got there first
    """
    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_root, capture=True).stdout.strip()
    if branch == "HEAD":
        raise ReleaseError("not on a branch (detached HEAD); check out the base branch to release")
    command = ["git", "push", "--atomic", "origin", f"HEAD:refs/heads/{branch}", *extra_refs]
    result = run(command, repo_root, check=False, capture=True)
    if result.returncode == 0:
        return True
    # git's wording for a branch that moved on: "(fetch first)" when the
    # runner lacks the new commits, "(non-fast-forward)" when it has them.
    if "[rejected]" in result.stderr and ("(fetch first)" in result.stderr or "(non-fast-forward)" in result.stderr):
        print(f"{branch} moved on after this run checked it out; the run queued for that push releases what is "
              f"pending, so this one releases nothing.")
        return False
    raise ReleaseError(f"`{shlex.join(command)}` failed with exit code {result.returncode}: {result.stderr.strip()}")


def consume_unversioned(repo_root: Path, changelog: dict, fragments: list[Path], check_only: bool,
                        push: bool) -> bool:
    """[version] file = "none": nothing to bump or tag, but the fragments still
    have to leave the tree, or they would stay pending forever (and promote
    would wait on them). Build the changelog under today's date and commit.
    Returns whether it did (False for --check, or when another push got there first)."""
    print(f"{len(fragments)} fragment(s) pending; [version] file is \"none\", so no version or tag")
    if check_only:
        return False
    label = time.strftime("%Y-%m-%d")
    build_changelog(changelog, label, repo_root, fragments)
    run(["git", "add", "--all", "--", "."], repo_root)
    body = "\n".join(f"- {path.name}" for path in fragments)
    run(["git", "commit", "--quiet", "-m", f"Changelog {label}", "-m", body], repo_root)
    return push_release(repo_root, []) if push else True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vibegrunt_release.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="print the version a release would produce")
    parser.add_argument("--no-push", action="store_true", help="commit and tag locally only (for testing)")
    args = parser.parse_args(argv)
    repo_root = find_repo_root()
    if repo_root is None:
        print("vibegrunt_release: not in a git repository", file=sys.stderr)
        raise SystemExit(1)
    try:
        version, released = release(repo_root, load_config(repo_root), check_only=args.check,
                                    push=not args.no_push)
    except (ReleaseError, KeyError, ValueError, OSError) as e:
        print(f"vibegrunt_release: {e}", file=sys.stderr)
        raise SystemExit(1)
    write_outputs(version, released)


if __name__ == "__main__":
    main()
