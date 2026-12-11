#!/usr/bin/env python3
"""
Self-contained tests for kb_sync.py. No network, no GitHub, no AWS:
  * a local bare repo plays the GitHub remote (file path remote => no credentials needed)
  * an in-memory fake implements the S3 calls used (head/put with IfMatch/IfNoneMatch,
    list, delete)

Run:  python3 kb-sync/tests/test_kb_sync.py -v
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "kb_sync.py"
DIRS = "registry playbooks assessments"


def sh(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f"git {args}: {p.stderr}")
    return p.stdout.strip()


def load_module():
    spec = importlib.util.spec_from_file_location("kb_sync", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeErr(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self):
        self.objs, self.n, self.before_put = {}, 0, None

    def head_object(self, Bucket, Key):
        o = self.objs.get((Bucket, Key))
        if not o:
            raise FakeErr("404")
        return {"ETag": o["etag"], "Metadata": dict(o["meta"])}

    def put_object(self, Bucket, Key, Body, Metadata, ContentType=None, IfMatch=None, IfNoneMatch=None):
        if self.before_put:
            hook, self.before_put = self.before_put, None
            hook()
        o = self.objs.get((Bucket, Key))
        if IfNoneMatch == "*" and o:
            raise FakeErr("PreconditionFailed")
        if IfMatch is not None and (not o or o["etag"] != IfMatch):
            raise FakeErr("PreconditionFailed")
        self.n += 1
        self.objs[(Bucket, Key)] = {"etag": f'"{self.n}"', "meta": dict(Metadata), "body": Body}
        return {}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for (b, k) in self.objs if b == Bucket and k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def delete_object(self, Bucket, Key):
        self.objs.pop((Bucket, Key), None)

    def body(self, key):
        return self.objs[("bucket", key)]["body"].decode()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kbsync-"))
        self.remote = self.tmp / "remote.git"
        sh(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = self.tmp / "seed"
        sh(self.tmp, "clone", "-q", str(self.remote), str(seed))
        self._identity(seed)
        (seed / "registry").mkdir()
        (seed / "playbooks").mkdir()
        (seed / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: []\n")
        (seed / "playbooks" / "general.md").write_text("# lessons\n")
        (seed / "SKILL.md").write_text("skill\n")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "seed")
        sh(seed, "push", "-q", "origin", "main")
        self.a = self._clone("a")
        self.b = self._clone("b")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _identity(self, repo):
        sh(repo, "config", "user.name", "Tester")
        sh(repo, "config", "user.email", "tester@example.com")

    def _clone(self, name):
        path = self.tmp / name
        sh(self.tmp, "clone", "-q", str(self.remote), str(path))
        self._identity(path)
        return path

    def env(self, repo, **extra):
        e = os.environ.copy()
        e.update(KB_REPO_DIR=str(repo), KB_STATE_DIR=str(self.tmp / f"state-{repo.name}"),
                 KB_DIRS=DIRS, KB_BRANCH="main", KB_REMOTE="origin", KB_S3_URI="")
        e.update(extra)
        return e

    def run_kb(self, repo, *args, **extra):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                           env=self.env(repo, **extra), stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout + p.stderr

    def remote_log(self):
        return sh(self.tmp, "--git-dir", str(self.remote), "log", "--format=%s", "main").splitlines()

    def status(self, repo):
        code, out = self.run_kb(repo, "status", "--json")
        return json.loads(out)


class GitFlowTests(Base):
    def test_push_without_marker_leaves_changes_uncommitted(self):
        (self.a / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: [wip]\n")
        code, out = self.run_kb(self.a, "push")
        self.assertEqual(code, 0, out)
        self.assertIn("pending", out)
        self.assertEqual(self.remote_log(), ["seed"])

    def test_mark_complete_then_push_lands_and_consumes_marker(self):
        (self.a / "assessments" / "model_a").mkdir(parents=True)
        (self.a / "assessments" / "model_a" / "2026-12-11.yaml").write_text("verdict: GO\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_a", "--note", "GO")
        code, out = self.run_kb(self.a, "push")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote_log()[0], "kb: model_a")
        self.assertFalse((self.tmp / "state-a" / "complete.marker.json").exists())
        self.assertEqual(self.status(self.a)["unpushed_commits"], 0)

    def test_only_kb_dirs_are_committed(self):
        (self.a / "SKILL.md").write_text("local skill edit\n")
        (self.a / "registry" / "model_b.yaml").write_text("name: model_b\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_b", "--push")
        files = sh(self.tmp, "--git-dir", str(self.remote), "show", "--name-only", "--format=", "main")
        self.assertEqual(files.splitlines(), ["registry/model_b.yaml"])
        self.assertIn("SKILL.md", sh(self.a, "status", "--porcelain"))

    def test_two_users_different_files_both_land(self):
        (self.a / "registry" / "model_b.yaml").write_text("name: model_b\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_b", "--push")
        (self.b / "registry" / "model_c.yaml").write_text("name: model_c\n")
        code, out = self.run_kb(self.b, "mark-complete", "--model", "model_c", "--push")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote_log()[:2], ["kb: model_c", "kb: model_b"])

    def test_conflict_keeps_local_commit_and_aborts_rebase(self):
        (self.a / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: [A]\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_a", "--push")
        (self.b / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: [B]\n")
        code, out = self.run_kb(self.b, "mark-complete", "--model", "model_a", "--push")
        self.assertEqual(code, 0, out)
        self.assertIn("conflict", out)
        self.assertEqual(self.remote_log()[0], "kb: model_a")           # A's commit only
        self.assertEqual(sh(self.b, "log", "-1", "--format=%s"), "kb: model_a")  # B's kept
        self.assertEqual(self.status(self.b)["headline"], "STALE")
        self.assertFalse((self.b / ".git" / "rebase-merge").exists())

    def test_leftover_commit_is_pushed_by_next_pull(self):
        (self.a / "registry" / "model_d.yaml").write_text("name: model_d\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_d")    # session ended before push
        code, out = self.run_kb(self.a, "pull")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote_log()[0], "kb: model_d")

    def test_pull_brings_colleague_changes(self):
        (self.a / "playbooks" / "general.md").write_text("# lessons\n- new lesson\n")
        self.run_kb(self.a, "mark-complete", "--model", "model_a", "--push")
        self.run_kb(self.b, "pull")
        self.assertIn("new lesson", (self.b / "playbooks" / "general.md").read_text())
        self.assertEqual(self.status(self.b)["headline"], "OK")

    def test_other_branch_is_left_alone(self):
        sh(self.a, "checkout", "-q", "-b", "dev-skill")
        (self.a / "registry" / "model_e.yaml").write_text("name: model_e\n")
        code, out = self.run_kb(self.a, "mark-complete", "--model", "model_e", "--push")
        self.assertIn("skipped", out)
        self.assertEqual(self.remote_log(), ["seed"])

    def test_push_is_noop_without_work(self):
        code, out = self.run_kb(self.a, "push")
        self.assertEqual((code, out.strip()), (0, ""))

    def test_login_refuses_without_tty(self):
        code, out = self.run_kb(self.a, "login")
        self.assertEqual(code, 2)
        self.assertIn("TTY", out)

    def test_status_never_prints_token(self):
        state = self.tmp / "state-a"
        state.mkdir(parents=True, exist_ok=True)
        (state / "git-credentials").write_text("https://me:ghp_SUPERSECRET@github.com\n")
        status = {"pull": {"state": "auth-failed", "message": "https://me:ghp_SUPERSECRET@github.com/x"}}
        (state / "status.json").write_text(json.dumps(status))
        for args in (["status"], ["status", "--json"]):
            code, out = self.run_kb(self.a, *args)
            self.assertNotIn("SUPERSECRET", out)

    def test_env_file_parsing(self):
        mod = load_module()
        f = self.tmp / "x.env"
        f.write_text('KB_DIRS="reg pb"   # comment\nKB_BRANCH=dev # c\nexport KB_REMOTE=up\n')
        self.assertEqual(mod._read_env_file(f), {"KB_DIRS": "reg pb", "KB_BRANCH": "dev", "KB_REMOTE": "up"})


class S3MirrorTests(Base):
    def cfg(self, mod, repo):
        os.environ.update(self.env(repo, KB_S3_URI="s3://bucket/team/kb"))
        return mod.Config()

    def setUp(self):
        super().setUp()
        self._saved_env = dict(os.environ)
        self.mod = load_module()
        self.s3 = FakeS3()
        self.mod._s3_client = lambda: self.s3

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)
        super().tearDown()

    def test_mirror_uploads_only_kb_dirs_then_is_incremental(self):
        cfg = self.cfg(self.mod, self.a)
        self.mod.mirror_s3(cfg)
        self.assertEqual(sorted(k for _, k in self.s3.objs),
                         ["team/kb/playbooks/general.md", "team/kb/registry/model_a.yaml"])
        puts = self.s3.n
        self.mod.mirror_s3(cfg)                      # nothing changed => no uploads
        self.assertEqual(self.s3.n, puts)

    def test_stale_writer_never_overwrites_newer_content(self):
        cfg_a = self.cfg(self.mod, self.a)
        self.mod.mirror_s3(cfg_a)
        # B publishes a newer version and mirrors it
        (self.b / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: [B]\n")
        self.run_kb(self.b, "mark-complete", "--model", "model_a", "--push")
        cfg_b = self.cfg(self.mod, self.b)
        self.mod.mirror_s3(cfg_b, full=True)
        self.assertIn("[B]", self.s3.body("team/kb/registry/model_a.yaml"))
        # A has not pulled: its full mirror must keep B's newer object
        cfg_a = self.cfg(self.mod, self.a)
        state, msg, _ = self.mod._mirror(cfg_a, full=True)
        self.assertIn("kept-newer 1", msg)
        self.assertIn("[B]", self.s3.body("team/kb/registry/model_a.yaml"))

    def test_race_between_head_and_put_is_detected(self):
        cfg_a = self.cfg(self.mod, self.a)
        self.mod.mirror_s3(cfg_a)
        (self.b / "registry" / "model_a.yaml").write_text("name: model_a\nhistory: [B]\n")
        self.run_kb(self.b, "mark-complete", "--model", "model_a", "--push")
        newer = sh(self.b, "rev-parse", "HEAD")
        sh(self.a, "fetch", "-q")      # A knows B's commit but mirrors its OLD tree
        old = sh(self.a, "rev-parse", "HEAD")
        key = "team/kb/registry/model_a.yaml"

        def b_writes_first():
            o = self.s3.objs[("bucket", key)]
            self.s3.n += 1
            self.s3.objs[("bucket", key)] = {"etag": f'"{self.s3.n}"', "body": b"name: model_a\nhistory: [B]\n",
                                             "meta": {"kb-blob": "x", "kb-commit": newer}}

        # force a stale upload attempt: pretend object is older, then B writes in between
        self.s3.objs[("bucket", key)]["meta"]["kb-blob"] = "stale"
        self.s3.before_put = b_writes_first
        blob = sh(self.a, "rev-parse", f"{old}:registry/model_a.yaml")
        result = self.mod.mirror_one(cfg_a, self.s3, "bucket", key, "registry/model_a.yaml", blob, old)
        self.assertEqual(result, "kept-newer")
        self.assertIn("[B]", self.s3.body(key))

    def test_prune_removes_deleted_files(self):
        cfg_a = self.cfg(self.mod, self.a)
        self.mod.mirror_s3(cfg_a)
        sh(self.a, "rm", "-q", "playbooks/general.md")
        sh(self.a, "commit", "-q", "-m", "drop playbook")
        sh(self.a, "push", "-q", "origin", "main")
        state, msg, _ = self.mod._mirror(cfg_a, full=True, prune=True)
        self.assertIn("deleted 1", msg)
        self.assertNotIn(("bucket", "team/kb/playbooks/general.md"), self.s3.objs)

    def test_s3_errors_never_raise(self):
        def boom():
            raise RuntimeError("no credentials")
        self.mod._s3_client = boom
        cfg_a = self.cfg(self.mod, self.a)
        self.mod.mirror_s3(cfg_a)       # must not raise
        status = json.loads((self.tmp / "state-a" / "status.json").read_text())
        self.assertEqual(status["s3"]["state"], "error")


if __name__ == "__main__":
    unittest.main()
