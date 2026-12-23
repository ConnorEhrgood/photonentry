"""scripts/deploy.sh, on a stand-in server (audit 2026-12-22, ENT-11): `ssh`, `docker`, `curl` and `node` are fakes in a folder of their own, first on
the PATH, and the repository is a throwaway with a throwaway origin. Nothing leaves the machine: a real alias or name is never looked up."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NAME = "photon-guard-n1-va"

SSH = """#!/bin/bash
# The stand-in server: runs what it is sent, here. The alias asked for is written down.
echo "$1" >> "$FAKE/aliases"
[ "$1" = "$FAKE_ALIAS" ] || { echo "ssh: Could not resolve hostname $1" >&2; exit 255; }
shift
[ "$*" = "hostname -s" ] && { echo "$FAKE_NAME"; exit 0; }
echo "$*" >> "$FAKE/commands"
exec bash -c "$*"
"""
DOCKER = """#!/bin/bash
echo "docker $*" >> "$FAKE/docker"
case "$1 $2" in
  "inspect -f") cat "$FAKE/health" 2>/dev/null || echo healthy ;;
  compose*) case "$*" in *" up -d"*) readlink "$ENTRY_BASE/current" > "$FAKE/current_when_starting" 2>/dev/null; [ ! -e "$FAKE/up_fails" ] ;; esac ;;
esac
"""
CURL = """#!/bin/bash
cat "$FAKE/readyz"
"""


@pytest.fixture()
def server(tmp_path, monkeypatch):
    fake, repo, base = tmp_path / "fake", tmp_path / "work" / "entry", tmp_path / "opt"
    for d in (fake / "bin", repo / "scripts", repo / "web" / "src", repo / "api" / "alembic" / "versions", base / "releases"):
        d.mkdir(parents=True)
    for name, body in (("ssh", SSH), ("docker", DOCKER), ("curl", CURL), ("node", '#!/bin/bash\n[ ! -e "$FAKE/vendored_old" ]\n'), ("sleep", "#!/bin/bash\n")):
        (fake / "bin" / name).write_text(body)
        (fake / "bin" / name).chmod(0o755)
    shutil.copy(ROOT / "scripts" / "deploy.sh", repo / "scripts" / "deploy.sh")
    (repo / "web" / "src" / "x").write_text("x")
    (repo / "docker-compose.yml").write_text("name: photonentry\n")
    (base / ".env").write_text("POSTGRES_PASSWORD=x\n")
    env = {"PATH": f"{fake / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path), "FAKE": str(fake), "FAKE_ALIAS": "prod-entry", "FAKE_NAME": NAME,
           "ENTRY_BASE": str(base), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1"}

    class Server:
        def __init__(self):
            self.fake, self.base, self.env = fake, base, env

        def git(self, *a):
            return subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()

        def commit(self, text_):
            (repo / "web" / "src" / "x").write_text(text_)
            self.git("add", "-A")
            self.git("commit", "-qm", text_)
            self.git("push", "-q", "origin", "HEAD:main")
            sha = self.git("rev-parse", "HEAD")
            (fake / "readyz").write_text(f'{{"ok":true,"version":"{sha}"}}')
            return sha

        def deploy(self, *a, **over):
            return subprocess.run(["bash", "scripts/deploy.sh", *(a or ("prod",))], cwd=repo, env={**env, **over}, capture_output=True, text=True)

        def current(self):
            link = base / "current"
            return os.readlink(link).split("/")[-1] if link.is_symlink() else None

        def read(self, name):
            f = fake / name
            return f.read_text() if f.exists() else ""
    s = Server()
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "origin.git")], env=env, check=True)
    s.git("init", "-q", "-b", "main")
    s.git("remote", "add", "origin", str(tmp_path / "origin.git"))
    return s


def test_a_deploy_goes_to_entrys_own_server_and_current_moves_only_when_it_is_in_service(server):
    first = server.commit("one")
    r = server.deploy()
    assert r.returncode == 0, r.stderr
    assert set(server.read("aliases").split()) == {"prod-entry"}                 # never `prod`, which is the shared server
    assert server.current() == first and server.git("tag").startswith("deploy/prod/")
    second = server.commit("two")
    r = server.deploy()
    assert r.returncode == 0, r.stderr
    assert server.read("current_when_starting").strip() == f"releases/{first}"   # still the old one while the new one starts
    assert server.current() == second
    for n in range(3, 7):
        last = server.commit(str(n))
        assert server.deploy().returncode == 0
    kept = {p.name for p in (server.base / "releases").iterdir()}
    assert server.current() == last and last in kept and len(kept) == 3 and first not in kept


@pytest.mark.parametrize("name", ["photon-infra-a", "somewhere"])
def test_another_server_is_refused_before_anything_is_copied(server, name):
    server.commit("one")
    r = server.deploy(FAKE_NAME=name)
    assert r.returncode == 1 and f"calls itself '{name}'" in r.stderr and "Nothing was copied" in r.stderr
    assert server.read("commands") == "" and list((server.base / "releases").iterdir()) == []


def test_a_server_that_was_not_prepared_or_cannot_be_reached(server):
    server.commit("one")
    (server.base / ".env").unlink()
    r = server.deploy()
    assert r.returncode == 1 and "has no" in r.stderr and list((server.base / "releases").iterdir()) == []
    r = server.deploy(FAKE_ALIAS="none")
    assert r.returncode == 1 and "cannot reach prod-entry" in r.stderr
    assert server.deploy("production").returncode == 2
    r = server.deploy("staging", FAKE_ALIAS="staging-entry")
    assert r.returncode != 0 and "ENTRY_HOST_NAME" in r.stderr
    assert "calls itself" in server.deploy("staging", FAKE_ALIAS="staging-entry", ENTRY_HOST_NAME="photon-staging").stderr


@pytest.mark.parametrize("break_it", ["up_fails", "unhealthy", "not_ready"])
def test_a_deploy_that_fails_leaves_current_and_says_how_to_go_back(server, break_it):
    first = server.commit("one")
    assert server.deploy().returncode == 0
    tag = server.git("tag")
    second = server.commit("two")
    if break_it == "up_fails":
        (server.fake / "up_fails").write_text("")
    elif break_it == "unhealthy":
        (server.fake / "health").write_text("unhealthy\n")
    else:
        (server.fake / "readyz").write_text('{"ok":false}')
    r = server.deploy()
    assert r.returncode == 1 and server.current() == first
    assert f"FAILED: {second} is not in service" in r.stderr and f"it ran {first}" in r.stderr and f"scripts/deploy.sh prod {tag}\n" in r.stderr
    # And that command works, also when photon-ui has moved on since.
    for f in ("up_fails", "health"):
        (server.fake / f).unlink(missing_ok=True)
    (server.fake / "vendored_old").write_text("")
    (server.fake / "readyz").write_text(f'{{"ok":true,"version":"{first}"}}')
    back = server.deploy("prod", tag)
    assert back.returncode == 0, back.stderr
    assert server.current() == first
    assert "out of date with photon-ui" in server.deploy("prod", second).stderr   # a release that never ran here is still checked


def test_the_first_deploy_that_fails_says_how_to_stop_it(server):
    sha = server.commit("one")
    (server.fake / "up_fails").write_text("")
    r = server.deploy()
    assert r.returncode == 1 and server.current() is None
    assert "nothing ran here before" in r.stderr and f"releases/{sha} && BUILD_SHA={sha} docker compose" in r.stderr
