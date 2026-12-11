#!/usr/bin/env python3
"""
kb_sync.py - keeps the skill's shared knowledge base (model registry, playbooks,
assessment history) in sync WITHOUT the GitHub CLI (`gh`).

Interim design (until the MCP server is approved):
  * git is the source of truth: plain `git` over HTTPS, authenticated by a
    repo-scoped `store` credential helper that `kb_sync.py login` writes ONCE,
    interactively, in the user's own terminal (never through the agent).
  * S3 is an optional, best-effort MIRROR of the knowledge directories, written
    with per-file conditional writes so that a stale writer can never overwrite
    newer content. The future MCP server can read from it.

Commands
  login          (human only, needs a TTY) save + verify GitHub username/token
  logout         remove the saved token and the repo's credential-helper config
  pull           start-of-session hook: commit/push leftovers, pull --rebase, mirror to S3
  push           end-of-session hook: commit knowledge changes (if marked complete),
                 pull --rebase, push, mirror to S3. Cheap no-op when nothing to do.
  mark-complete  called by the skill at the end of an analysis; allows the next push
                 to commit (use --push to push immediately)
  status         one-line (or --json) sync status. Safe to show to the agent:
                 never prints secrets.
  mirror         reconcile the S3 mirror (--full, --prune, --force)

Configuration (later sources override earlier ones):
  1. defaults below
  2. <kit>/kb-sync.env                 (team-wide, committed to the repo)
  3. <KB_STATE_DIR>/kb-sync.env        (per user, never committed)
  4. environment variables
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import mimetypes
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

KIT_DIR = Path(__file__).resolve().parent
TAG = "[kb-sync]"
LOGIN_HINT = (
    "No valid GitHub credentials. In a SageMaker terminal (not through the agent) run:  "
    "python3 {kit}/kb_sync.py login"
)

DEFAULTS = {
    "KB_REPO_DIR": "",                       # empty = the git repo that contains this kit
    "KB_REMOTE": "origin",
    "KB_BRANCH": "main",
    "KB_DIRS": "registry playbooks assessments",   # knowledge dirs, relative to the repo root
    "KB_STATE_DIR": "~/.config/mv-skill",    # token, status, marker, lock (outside the repo)
    "KB_S3_URI": "",                         # s3://bucket/prefix  (empty = mirror disabled)
    "KB_REQUIRE_COMPLETE_MARKER": "1",       # 1 = only commit after `mark-complete`
    "KB_COMMIT_PREFIX": "kb",
    "KB_STALE_HOURS": "24",
    "KB_S3_WORKERS": "8",
}


# --------------------------------------------------------------------------- config
def _expand(value: str) -> str:
    return os.path.expanduser(os.path.expandvars(value))


def _read_env_file(path: Path) -> dict:
    out = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
            value = value[1:value.find(value[0], 1)]          # quoted; ignore anything after
        else:
            value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
        out[key] = value
    return out


class ConfigError(Exception):
    pass


class Config:
    def __init__(self) -> None:
        merged = dict(DEFAULTS)
        merged.update(_read_env_file(KIT_DIR / "kb-sync.env"))
        state_guess = Path(_expand(os.environ.get("KB_STATE_DIR") or merged["KB_STATE_DIR"]))
        merged.update(_read_env_file(state_guess / "kb-sync.env"))
        for key in DEFAULTS:
            if key in os.environ:
                merged[key] = os.environ[key]

        self.state_dir = Path(_expand(merged["KB_STATE_DIR"]))
        if merged["KB_REPO_DIR"]:
            self.repo = Path(_expand(merged["KB_REPO_DIR"]))
        else:
            p = subprocess.run(["git", "-C", str(KIT_DIR), "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True)
            if p.returncode != 0:
                raise ConfigError("KB_REPO_DIR is not set and the kit is not inside a git repo")
            self.repo = Path(p.stdout.strip())
        if not (self.repo / ".git").exists():
            raise ConfigError(f"KB_REPO_DIR={self.repo} is not a git checkout")

        self.remote = merged["KB_REMOTE"]
        self.branch = merged["KB_BRANCH"]
        self.dirs = merged["KB_DIRS"].split()
        self.s3_uri = merged["KB_S3_URI"].strip()
        self.require_marker = merged["KB_REQUIRE_COMPLETE_MARKER"].strip() not in ("0", "false", "no", "")
        self.commit_prefix = merged["KB_COMMIT_PREFIX"]
        self.stale_hours = float(merged["KB_STALE_HOURS"])
        self.s3_workers = int(merged["KB_S3_WORKERS"])

        self.cred_file = self.state_dir / "git-credentials"
        self.status_file = self.state_dir / "status.json"
        self.marker_file = self.state_dir / "complete.marker.json"
        self.lock_file = self.state_dir / "kb-sync.lock"


def ensure_state_dir(cfg: Config) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cfg.state_dir, 0o700)
    except OSError:
        pass


# --------------------------------------------------------------------------- helpers
_SECRET_RE = re.compile(r"(https?://)[^/\s@]+@")


def scrub(text: str) -> str:
    """Remove anything that looks like credentials embedded in a URL."""
    return _SECRET_RE.sub(r"\1***@", text or "")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def write_private(path: Path, text: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def record(cfg: Config, section: str, state: str, message: str = "", **extra) -> None:
    ensure_state_dir(cfg)
    status = load_json(cfg.status_file, {})
    status[section] = {"state": state, "message": scrub(message), "at": now_iso(), **extra}
    save_json(cfg.status_file, status)
    print(f"{TAG} {section}: {state}" + (f" - {scrub(message)}" if message else ""))


class Busy(Exception):
    pass


@contextmanager
def locked(cfg: Config, timeout: float = 90):
    """Serialise kb_sync runs in this space (two OpenCode sessions, hook + manual run)."""
    ensure_state_dir(cfg)
    fh = open(cfg.lock_file, "a+")
    try:
        try:
            import fcntl  # Linux / macOS (SageMaker). Not available on Windows.
        except ImportError:
            fcntl = None
        if fcntl is not None:
            deadline = time.time() + timeout
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() > deadline:
                        raise Busy()
                    time.sleep(1)
        yield
    finally:
        fh.close()


# --------------------------------------------------------------------------- git
class GitError(Exception):
    def __init__(self, args, rc, out, err):
        self.rc, self.out, self.err = rc, scrub(out), scrub(err)
        super().__init__(f"git {' '.join(args)} failed ({rc}): {self.err.strip()[-500:]}")


def _git_env() -> dict:
    env = os.environ.copy()
    env.update({
        "GIT_TERMINAL_PROMPT": "0",   # fail instead of hanging on a hidden prompt
        "GCM_INTERACTIVE": "never",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "LC_ALL": "C",                # stable messages for error classification
    })
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return env


def git(cfg: Config, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", str(cfg.repo), *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=_git_env())
    if check and p.returncode != 0:
        raise GitError(args, p.returncode, p.stdout, p.stderr)
    return p


def git_bytes(cfg: Config, *args: str) -> bytes:
    p = subprocess.run(["git", "-C", str(cfg.repo), *args], capture_output=True, env=_git_env())
    if p.returncode != 0:
        raise GitError(args, p.returncode, "", p.stderr.decode("utf-8", "replace"))
    return p.stdout


def remote_url(cfg: Config) -> str:
    return git(cfg, "remote", "get-url", cfg.remote).stdout.strip()


def needs_credentials(cfg: Config) -> bool:
    return remote_url(cfg).startswith(("https://", "http://"))


def has_credentials(cfg: Config) -> bool:
    return cfg.cred_file.is_file() and cfg.cred_file.stat().st_size > 0


def rev(cfg: Config, ref: str):
    p = git(cfg, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
    return p.stdout.strip() or None


def short(sha) -> str:
    return (sha or "")[:8]


def current_branch(cfg: Config) -> str:
    return git(cfg, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def rebase_in_progress(cfg: Config) -> bool:
    for name in ("rebase-merge", "rebase-apply"):
        p = git(cfg, "rev-parse", "--git-path", name, check=False)
        path = Path(p.stdout.strip())
        if not path.is_absolute():
            path = cfg.repo / path
        if path.exists():
            return True
    return False


def kb_pathspec(cfg: Config) -> list:
    """Knowledge dirs that exist on disk or still have tracked files."""
    out = []
    for d in cfg.dirs:
        if (cfg.repo / d).exists() or git(cfg, "ls-files", "--", d).stdout.strip():
            out.append(d)
    return out


def kb_changes(cfg: Config) -> list:
    spec = kb_pathspec(cfg)
    if not spec:
        return []
    out = git(cfg, "status", "--porcelain", "--untracked-files=all", "--", *spec).stdout
    paths = []
    for line in out.splitlines():
        if len(line) > 3:
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            paths.append(path.strip('"'))
    return paths


def ahead_count(cfg: Config) -> int:
    p = git(cfg, "rev-list", "--count", f"refs/remotes/{cfg.remote}/{cfg.branch}..HEAD", check=False)
    if p.returncode != 0:          # no remote-tracking ref yet: treat everything as unpushed
        return 1 if rev(cfg, "HEAD") else 0
    return int(p.stdout.strip() or 0)


def classify(err: str) -> str:
    e = err.lower()
    if any(s in e for s in ("authentication failed", "could not read username", "invalid username",
                            "terminal prompts disabled", "returned error: 401", "returned error: 403",
                            "permission to", "403 forbidden", "write access to repository not granted")):
        return "auth-failed"
    if any(s in e for s in ("[rejected]", "non-fast-forward", "fetch first", "failed to push some refs")):
        return "rejected"
    if any(s in e for s in ("could not resolve host", "failed to connect", "connection timed out",
                            "operation timed out", "network is unreachable", "connection refused",
                            "proxy")):
        return "network-error"
    return "error"


def last_line(text: str) -> str:
    lines = [l.strip() for l in scrub(text).splitlines() if l.strip()]
    return lines[-1][:300] if lines else ""


def guard_branch(cfg: Config, section: str) -> bool:
    branch = current_branch(cfg)
    if branch != cfg.branch:
        record(cfg, section, "skipped",
               f"checkout is on '{branch}', not '{cfg.branch}' (skill development?) - not syncing")
        return False
    if rebase_in_progress(cfg):
        record(cfg, section, "skipped", "a rebase is in progress in the repo - resolve it first")
        return False
    return True


# --------------------------------------------------------------------------- core git flows
def commit_if_ready(cfg: Config):
    changes = kb_changes(cfg)
    if not changes:
        return "clean", ""
    marker = load_json(cfg.marker_file, None)
    if cfg.require_marker and not marker:
        return "pending", (f"{len(changes)} knowledge-base change(s) not marked complete yet; "
                           "left uncommitted")
    if not git(cfg, "config", "user.email", check=False).stdout.strip():
        return "error", "git identity not set; run `kb_sync.py login` (it sets user.name/user.email)"
    git(cfg, "add", "-A", "--", *kb_pathspec(cfg))
    if git(cfg, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return "clean", ""
    git(cfg, "commit", "-q", "-m", build_message(cfg, changes, marker or []))
    try:
        cfg.marker_file.unlink()
    except FileNotFoundError:
        pass
    return "committed", short(rev(cfg, "HEAD"))


def build_message(cfg: Config, changes: list, marker: list) -> str:
    models = sorted({Path(Path(p).parts[1]).stem for p in changes if len(Path(p).parts) > 1})
    marked = [m.get("model") for m in marker if m.get("model")]
    subject_models = list(dict.fromkeys(marked + models))
    subject = f"{cfg.commit_prefix}: " + (", ".join(subject_models[:6]) or "knowledge base update")
    if len(subject_models) > 6:
        subject += f" (+{len(subject_models) - 6})"
    body = [f"- {m.get('model')}: {m.get('note') or 'analysis complete'} ({m.get('at')})" for m in marker]
    body.append(f"\nsynced-by: kb_sync.py ({getpass.getuser()}@{socket.gethostname()})")
    return subject + "\n\n" + "\n".join(body)


def pull_rebase(cfg: Config):
    p = git(cfg, "pull", "--rebase", "--autostash", "-q", cfg.remote, cfg.branch, check=False)
    if p.returncode == 0:
        return "ok", ""
    err = p.stderr + p.stdout
    if rebase_in_progress(cfg):
        git(cfg, "rebase", "--abort", check=False)
        return "conflict", ("local knowledge-base commit conflicts with a newer remote change; "
                            f"kept locally (rebase aborted). Resolve by hand: git -C {cfg.repo} pull --rebase")
    return classify(err), last_line(err)


def sync(cfg: Config):
    """pull --rebase, then push local commits if any. Retries when the remote moved."""
    for attempt in range(1, 4):
        state, msg = pull_rebase(cfg)
        if state != "ok":
            return state, msg
        if ahead_count(cfg) == 0:
            return "ok", f"up to date @ {short(rev(cfg, 'HEAD'))}"
        p = git(cfg, "push", "-q", cfg.remote, f"HEAD:{cfg.branch}", check=False)
        if p.returncode == 0:
            git(cfg, "fetch", "-q", cfg.remote, cfg.branch, check=False)
            return "ok", f"pushed {short(rev(cfg, 'HEAD'))}"
        err = p.stderr + p.stdout
        kind = classify(err)
        if kind != "rejected":
            return kind, last_line(err)
        time.sleep(2 * attempt)
    return "rejected", "remote kept moving; commit kept locally, will retry next session"


# --------------------------------------------------------------------------- S3 mirror
def _s3_client():  # replaced in tests
    import boto3
    return boto3.client("s3")


def _err_code(exc: Exception) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))


_ancestor_cache: dict = {}


def is_ancestor(cfg: Config, maybe_old: str, new: str) -> bool:
    if maybe_old == new:
        return True
    key = (maybe_old, new)
    if key not in _ancestor_cache:
        if not rev(cfg, maybe_old):      # unknown commit => someone newer wrote it
            _ancestor_cache[key] = False
        else:
            p = git(cfg, "merge-base", "--is-ancestor", maybe_old, new, check=False)
            _ancestor_cache[key] = p.returncode == 0
    return _ancestor_cache[key]


def s3_location(cfg: Config):
    u = urlparse(cfg.s3_uri)
    if u.scheme != "s3" or not u.netloc:
        raise ConfigError(f"KB_S3_URI must look like s3://bucket/prefix, got {cfg.s3_uri!r}")
    return u.netloc, u.path.strip("/")


def s3_key(prefix: str, path: str) -> str:
    return f"{prefix}/{path}" if prefix else path


def ls_tree(cfg: Config, commit: str) -> dict:
    spec = [d for d in cfg.dirs]
    out = git_bytes(cfg, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *spec)
    tree = {}
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        _mode, kind, sha = meta.decode().split()
        if kind == "blob":
            tree[path.decode("utf-8", "replace")] = sha
    return tree


def mirror_one(cfg, client, bucket, key, path, blob, commit, force=False) -> str:
    body = None
    for _ in range(4):
        try:
            head = client.head_object(Bucket=bucket, Key=key)
        except Exception as exc:
            if _err_code(exc) in ("404", "NoSuchKey", "NotFound"):
                head = None
            else:
                raise
        cond = {}
        if head is not None:
            meta = head.get("Metadata", {}) or {}
            if meta.get("kb-blob") == blob:
                return "unchanged"
            theirs = meta.get("kb-commit", "")
            if theirs and not force and not is_ancestor(cfg, theirs, commit):
                return "kept-newer"       # S3 already holds a newer version: never overwrite it
            cond["IfMatch"] = head["ETag"]
        else:
            cond["IfNoneMatch"] = "*"
        if body is None:
            body = git_bytes(cfg, "cat-file", "blob", blob)
        try:
            client.put_object(
                Bucket=bucket, Key=key, Body=body,
                ContentType=mimetypes.guess_type(path)[0] or "text/plain",
                Metadata={"kb-blob": blob, "kb-commit": commit, "kb-path": quote(path)},
                **cond,
            )
            return "uploaded"
        except Exception as exc:
            if _err_code(exc) in ("PreconditionFailed", "412", "ConditionalRequestConflict", "409"):
                continue                  # someone wrote in between: re-read and re-decide
            raise
    return "contended"


def _mirror(cfg: Config, full=False, prune=False, force=False):
    target = rev(cfg, f"refs/remotes/{cfg.remote}/{cfg.branch}")   # only mirror PUBLISHED commits
    if not target:
        return "skipped", "no remote-tracking branch yet", None
    bucket, prefix = s3_location(cfg)
    tree = ls_tree(cfg, target)
    last = load_json(cfg.status_file, {}).get("s3", {}).get("commit_full")
    if full or not last or not rev(cfg, last):
        paths = list(tree)
    else:
        diff = git(cfg, "diff", "--name-only", "-z", last, target, "--", *cfg.dirs).stdout
        paths = [p for p in diff.split("\0") if p]
    to_upload = [p for p in paths if p in tree]

    client = _s3_client()
    counts = Counter()
    with ThreadPoolExecutor(max_workers=max(1, cfg.s3_workers)) as pool:
        for result in pool.map(
                lambda p: mirror_one(cfg, client, bucket, s3_key(prefix, p), p, tree[p], target, force),
                to_upload):
            counts[result] += 1

    if prune:
        counts.update(_prune(cfg, client, bucket, prefix, tree, target, force))

    state = "ok" if not counts.get("contended") else "partial"
    msg = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing to mirror"
    return state, msg, target


def _prune(cfg, client, bucket, prefix, tree, target, force) -> Counter:
    counts = Counter()
    base = f"{prefix}/" if prefix else ""
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": base}
        if token:
            kwargs["ContinuationToken"] = token
        page = client.list_objects_v2(**kwargs)
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(base):]
            if rel.split("/", 1)[0] not in cfg.dirs or rel in tree:
                continue
            head = client.head_object(Bucket=bucket, Key=obj["Key"])
            theirs = (head.get("Metadata") or {}).get("kb-commit", "")
            if force or (theirs and is_ancestor(cfg, theirs, target)):
                client.delete_object(Bucket=bucket, Key=obj["Key"])
                counts["deleted"] += 1
            else:
                counts["kept-unknown"] += 1
        if not page.get("IsTruncated"):
            return counts
        token = page.get("NextContinuationToken")


def mirror_s3(cfg: Config, full=False, prune=False, force=False) -> None:
    if not cfg.s3_uri:
        return
    try:
        state, msg, target = _mirror(cfg, full, prune, force)
        extra = {"commit": short(target)}
        if state == "ok" and target:
            extra["commit_full"] = target
        else:
            prev = load_json(cfg.status_file, {}).get("s3", {}).get("commit_full")
            if prev:
                extra["commit_full"] = prev
        record(cfg, "s3", state, msg, **extra)
    except Exception as exc:  # the mirror must never break a session
        prev = load_json(cfg.status_file, {}).get("s3", {}).get("commit_full")
        record(cfg, "s3", "error", f"{type(exc).__name__}: {exc}"[:300],
               **({"commit_full": prev} if prev else {}))


# --------------------------------------------------------------------------- commands
def cmd_pull(cfg: Config, args) -> int:
    if not guard_branch(cfg, "pull"):
        return 0
    if needs_credentials(cfg) and not has_credentials(cfg):
        record(cfg, "pull", "no-credentials", LOGIN_HINT.format(kit=KIT_DIR))
        return 0
    state, msg = commit_if_ready(cfg)          # leftovers of a session that never reached `push`
    if state == "committed":
        print(f"{TAG} committed leftover analysis {msg}")
    state, msg = sync(cfg)
    record(cfg, "pull", state, msg, commit=short(rev(cfg, "HEAD")))
    if state == "auth-failed" and not has_credentials(cfg):
        record(cfg, "credentials", "missing", "token rejected (expired?) - " + LOGIN_HINT.format(kit=KIT_DIR))
    mirror_s3(cfg)
    return 0


def cmd_push(cfg: Config, args) -> int:
    if not guard_branch(cfg, "push"):
        return 0
    state, msg = commit_if_ready(cfg)
    if state == "error":
        record(cfg, "push", "error", msg)
        return 0
    if ahead_count(cfg) == 0:
        # Nothing to publish: no network call. Keeps a per-turn `session.idle` hook cheap.
        if state == "pending":
            record(cfg, "push", "pending", msg)
        return 0
    if needs_credentials(cfg) and not has_credentials(cfg):
        record(cfg, "push", "no-credentials",
               "committed locally, will be pushed after login. " + LOGIN_HINT.format(kit=KIT_DIR))
        return 0
    state, msg = sync(cfg)
    record(cfg, "push", state, msg, commit=short(rev(cfg, "HEAD")))
    if state == "auth-failed" and not has_credentials(cfg):
        record(cfg, "credentials", "missing", "token rejected (expired?) - " + LOGIN_HINT.format(kit=KIT_DIR))
    mirror_s3(cfg)
    return 0


def cmd_mark_complete(cfg: Config, args) -> int:
    ensure_state_dir(cfg)
    entries = load_json(cfg.marker_file, [])
    entries.append({"model": args.model, "note": args.note, "at": now_iso()})
    save_json(cfg.marker_file, entries)
    print(f"{TAG} marked complete: {args.model}")
    if args.push:
        return cmd_push(cfg, args)
    print(f"{TAG} the end-of-session hook will commit and push it")
    return 0


def cmd_mirror(cfg: Config, args) -> int:
    if not cfg.s3_uri:
        print(f"{TAG} KB_S3_URI is not set - nothing to do")
        return 0
    git(cfg, "fetch", "-q", cfg.remote, cfg.branch, check=False)
    mirror_s3(cfg, full=args.full, prune=args.prune, force=args.force)
    return 0


def _age_hours(iso) -> float:
    try:
        return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(iso)).total_seconds() / 3600
    except (TypeError, ValueError):
        return float("inf")


def cmd_status(cfg: Config, args) -> int:
    status = load_json(cfg.status_file, {})
    try:
        https = needs_credentials(cfg)
    except GitError:
        https = True
    creds = ("present" if has_credentials(cfg) else "MISSING") if https else "n/a (non-HTTPS remote)"
    pull = status.get("pull", {})
    fresh = pull.get("state") == "ok" and _age_hours(pull.get("at")) <= cfg.stale_hours
    pending = load_json(cfg.marker_file, [])
    uncommitted = len(kb_changes(cfg))
    unpushed = ahead_count(cfg)
    if creds == "MISSING":
        headline = "NO-CREDENTIALS"
    elif not fresh:
        headline = "STALE"
    elif unpushed or status.get("push", {}).get("state") not in (None, "ok", "pending"):
        headline = "UNPUSHED"
    else:
        headline = "OK"
    summary = {
        "headline": headline,
        "credentials": creds,
        "last_pull": pull,
        "last_push": status.get("push", {}),
        "s3_mirror": status.get("s3", {"state": "disabled" if not cfg.s3_uri else "never-run"}),
        "uncommitted_kb_changes": uncommitted,
        "unpushed_commits": unpushed,
        "marked_complete_pending": [m.get("model") for m in pending],
        "repo_commit": short(rev(cfg, "HEAD")),
    }
    if args.json:
        print(scrub(json.dumps(summary, indent=2)))
        return 0
    s3 = summary["s3_mirror"]
    line = (f"KB sync: {headline} | knowledge base @ {summary['repo_commit']} | "
            f"last pull: {pull.get('state', 'never')} {pull.get('at', '')} | "
            f"last push: {summary['last_push'].get('state', 'never')} | credentials: {creds} | "
            f"unpushed commits: {unpushed} | uncommitted kb changes: {uncommitted} | "
            f"s3 mirror: {s3.get('state')} {s3.get('commit', '')}")
    print(scrub(line))
    if headline == "NO-CREDENTIALS":
        print(LOGIN_HINT.format(kit=KIT_DIR))
    return 0


def cmd_login(cfg: Config, args) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"{TAG} login must be run by a person in a terminal; it refuses to run without a TTY "
              "(e.g. from the agent or a hook).", file=sys.stderr)
        return 2
    url = remote_url(cfg)
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        print(f"{TAG} remote '{cfg.remote}' is not HTTPS; git uses your SSH setup, no token needed.")
        return 0
    if parsed.password or parsed.username:
        clean = scrub(url).replace("***@", "")
        print(f"{TAG} the remote URL has credentials embedded in it. Remove them first:\n"
              f"  git -C {cfg.repo} remote set-url {cfg.remote} {clean}", file=sys.stderr)
        return 1
    host = parsed.hostname + (f":{parsed.port}" if parsed.port else "")

    print(f"Saving credentials for {parsed.scheme}://{host} (used by this repo only).")
    print("Use a FINE-GRAINED token limited to this repository, Contents: read & write, with an expiry.")
    user = input("GitHub username: ").strip()
    token = getpass.getpass("Token (input hidden): ").strip()
    if not user or not token:
        print(f"{TAG} username and token are required; nothing saved.", file=sys.stderr)
        return 1

    ensure_state_dir(cfg)
    previous = cfg.cred_file.read_text(encoding="utf-8") if cfg.cred_file.exists() else None
    write_private(cfg.cred_file, f"{parsed.scheme}://{quote(user, safe='')}:{quote(token, safe='')}@{host}\n")
    del token
    # Repo-local helper list: "" resets helpers inherited from global config, then our store.
    git(cfg, "config", "--local", "--replace-all", "credential.helper", "")
    git(cfg, "config", "--local", "--add", "credential.helper",
        f"store --file={shlex.quote(cfg.cred_file.as_posix())}")

    ok = git(cfg, "ls-remote", "-q", cfg.remote, "HEAD", check=False)
    push_ok = git(cfg, "push", "--dry-run", "-q", cfg.remote,
                  f"HEAD:refs/heads/{cfg.branch}", check=False) if ok.returncode == 0 else ok
    if ok.returncode != 0 or (push_ok.returncode != 0 and classify(push_ok.stderr) == "auth-failed"):
        if previous:
            write_private(cfg.cred_file, previous)
        else:
            cfg.cred_file.unlink(missing_ok=True)
        failed = ok if ok.returncode != 0 else push_ok
        print(f"{TAG} GitHub rejected the credentials ({last_line(failed.stderr)}). Nothing saved.",
              file=sys.stderr)
        return 1
    if push_ok.returncode != 0:
        print(f"{TAG} read access OK; push dry-run said: {last_line(push_ok.stderr)} "
              "(fine if it is only 'non-fast-forward').")

    if not git(cfg, "config", "user.email", check=False).stdout.strip():
        name = input("Name for knowledge-base commits: ").strip() or user
        email = input("Email for commits (e.g. your corporate email): ").strip() \
            or f"{user}@users.noreply.github.com"
        git(cfg, "config", "--local", "user.name", name)
        git(cfg, "config", "--local", "user.email", email)

    record(cfg, "credentials", "present", f"saved for {host} at {now_iso()}")
    print(f"{TAG} credentials saved and verified. Running a first pull...")
    return cmd_pull(cfg, args)


def cmd_logout(cfg: Config, args) -> int:
    cfg.cred_file.unlink(missing_ok=True)
    git(cfg, "config", "--local", "--unset-all", "credential.helper", check=False)
    record(cfg, "credentials", "missing", "removed by logout")
    return 0


# --------------------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kb_sync.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("login", "logout", "pull", "push"):
        sub.add_parser(name)
    m = sub.add_parser("mark-complete")
    m.add_argument("--model", required=True, help="model id (as in the registry)")
    m.add_argument("--note", default="", help="e.g. 'GO' / 'NO GO: score shift in band 3'")
    m.add_argument("--push", action="store_true", help="push immediately instead of waiting for the hook")
    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    mi = sub.add_parser("mirror")
    mi.add_argument("--full", action="store_true", help="compare every file, not only changed ones")
    mi.add_argument("--prune", action="store_true", help="delete S3 objects whose files were deleted")
    mi.add_argument("--force", action="store_true", help="ignore commit ancestry (after history rewrites)")
    args = ap.parse_args(argv)

    try:
        cfg = Config()
    except ConfigError as exc:
        print(f"{TAG} config error: {exc}", file=sys.stderr)
        return 1

    handlers = {
        "login": cmd_login, "logout": cmd_logout, "pull": cmd_pull, "push": cmd_push,
        "mark-complete": cmd_mark_complete, "status": cmd_status, "mirror": cmd_mirror,
    }
    try:
        if args.cmd == "status":
            return cmd_status(cfg, args)
        with locked(cfg):
            return handlers[args.cmd](cfg, args)
    except Busy:
        print(f"{TAG} another kb_sync run holds the lock; skipping this {args.cmd}")
        return 0
    except (GitError, ConfigError) as exc:
        section = args.cmd if args.cmd in ("pull", "push") else "error"
        record(cfg, section, "error", str(exc))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
