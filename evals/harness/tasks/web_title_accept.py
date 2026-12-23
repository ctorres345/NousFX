"""Accept web-title: only the title and the h1 changed, and the change is committed. Usage: web_title_accept.py REPO"""
import subprocess
import sys

repo = sys.argv[1]


def git(*args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout


wanted = git("show", "origin/main:index.html").replace("<title>Via sample</title>", "<title>Daily plan</title>").replace(
    "<h1>Good morning</h1>", "<h1>Good evening</h1>")
assert git("show", "HEAD:index.html") == wanted, "index.html is not the original with the two edits"
assert git("diff", "--name-only", "origin/main", "HEAD").split() == ["index.html"], "other files changed"
subjects = git("log", "--format=%s", "origin/main..HEAD").splitlines()
assert subjects and all(s.startswith("EVAL-1") for s in subjects), "a commit subject does not start with EVAL-1"
