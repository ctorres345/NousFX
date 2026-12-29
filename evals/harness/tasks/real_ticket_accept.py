"""Accept a task replayed from a merged NousFX ticket (NFX-358). Usage: real_ticket_accept.py REPO FOLDER

FOLDER holds accept.json, {"commands": [...]}, and files/, the test files as the merged PR left them. The agent's last commit is
unpacked, those test files are laid over it, so the agent's own copies of them do not count, and each command must pass there.
Only committed work counts: the task asks for a commit."""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

repo, folder = sys.argv[1], sys.argv[2]
with open(os.path.join(folder, "accept.json"), encoding="utf-8") as f:
    commands = json.load(f)["commands"]
tree = tempfile.mkdtemp(prefix="accept-")
with subprocess.Popen(["git", "-C", repo, "archive", "HEAD"], stdout=subprocess.PIPE) as p:
    with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
        tar.extractall(tree, filter="tar")
assert p.returncode == 0, "git archive HEAD failed"
files = os.path.join(folder, "files")
for at, _, names in os.walk(files):
    for name in names:
        src = os.path.join(at, name)
        dest = os.path.join(tree, os.path.relpath(src, files))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
failed = []
for command in commands:
    r = subprocess.run(command, shell=True, cwd=tree, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       errors="replace")
    if r.returncode != 0:
        failed.append(command)
        sys.stderr.write("== %s (exit %d)\n%s\n" % (command, r.returncode, (r.stdout + r.stderr)[-3000:]))
shutil.rmtree(tree, ignore_errors=True)
if failed:
    sys.exit("failed: %s" % "; ".join(failed))
