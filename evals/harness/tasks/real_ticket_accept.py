"""Accept a task replayed from a merged ticket of an app (NFX-358). Usage: real_ticket_accept.py REPO FOLDER

FOLDER holds accept.json, {"commands": [...], "link": [...]}, and files/, the test files as the merged PR left them. The agent's last commit is
unpacked, those test files are laid over it, so the agent's own copies of them do not count, and each command must pass there.
Only committed work counts: the task asks for a commit. "link" names folders the setup installed in the copy (node_modules),
which the unpacked commit lacks; they are linked in, never copied."""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

repo, folder = sys.argv[1], sys.argv[2]
with open(os.path.join(folder, "accept.json"), encoding="utf-8") as f:
    spec = json.load(f)
commands = spec["commands"]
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
for name in spec.get("link", []):
    if os.path.exists(os.path.join(repo, name)) and not os.path.lexists(os.path.join(tree, name)):
        os.symlink(os.path.join(repo, name), os.path.join(tree, name))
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
