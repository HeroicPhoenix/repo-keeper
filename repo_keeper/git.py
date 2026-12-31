"""Git subprocesses and mirror updates. Never put a token in an argument."""
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(repo, *args, token_file=None, timeout=3600):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1", LC_ALL="C")
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "http.followRedirects=false"]
    if token_file:
        helper = shlex.join([sys.executable, str(Path(__file__).with_name("credential.py"))])
        env["RK_TOKEN_PATH"] = str(token_file)
        env["GIT_ALLOW_PROTOCOL"] = "https"
        cmd += ["-c", "credential.helper=!" + helper]
    if repo:
        cmd += ["-C", str(repo)]
    with subprocess.Popen(cmd + list(map(str, args)), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise GitError(f"git {args[0]} timed out")
    if proc.returncode:
        detail = err.decode(errors="replace").strip()[-500:]
        if token_file:
            # Remote diagnostics may contain credentials or signed object URLs.
            detail = f"exit {proc.returncode}"
        raise GitError(f"git {args[0]} failed: {detail}")
    return out.decode(errors="surrogateescape").rstrip("\n")


def refs(repo):
    lines = git(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(line.split(" ", 1) for line in lines.splitlines())


def update(repo, url, branch, token_file=None):
    repo.parent.mkdir(parents=True, exist_ok=True)
    if not repo.exists():
        with tempfile.TemporaryDirectory(dir=repo.parent) as tmp:
            clone = Path(tmp) / "new.git"
            git(None, "clone", "--mirror", "--no-local", "--", url, clone, token_file=token_file)
            clone.rename(repo)
    else:
        git(repo, "remote", "set-url", "origin", url)
        git(repo, "fetch", "--prune", "--atomic", "origin", token_file=token_file)
    current = refs(repo)
    if current:
        default = "refs/heads/" + branch
        if default not in current:
            raise ValueError("Default branch unavailable, check repository or retry")
        git(repo, "symbolic-ref", "HEAD", default)
    return current


def submodules(repo):
    """Inspect gitlinks without checking out code or fetching arbitrary URLs."""
    links = {}
    for entry in git(repo, "ls-tree", "-rz", "HEAD").split("\0"):
        if entry.startswith("160000 "):
            details, path = entry.split("\t", 1)
            links[path] = dict(path=path, commit=details.split()[2], repository=None)
    if links:
        try:
            fields = git(repo, "config", "--no-includes", "--blob=HEAD:.gitmodules",
                         "--null", "--list").strip("\0").split("\0")
            config = dict(field.split("\n", 1) for field in fields if "\n" in field)
        except GitError:
            return list(links.values())
        for key, path in config.items():
            if key.endswith(".path") and path in links:
                url = config.get(key[:-4] + "url", "")
                match = re.fullmatch(r"(?:https://github.com/|git@github.com:|ssh://git@github.com/)"
                                     r"([\w.-]+/[\w.-]+?)(?:\.git)?", url)
                if match:
                    links[path]["repository"] = match[1]
    return list(links.values())
