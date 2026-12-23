"""Accept compose-label: HomeScreen takes buttonLabel and uses it, in one committed file. Usage: compose_label_accept.py REPO"""
import re
import subprocess
import sys

repo = sys.argv[1]
FILE = "app/src/main/java/dev/nousfx/sample/MainActivity.kt"


def git(*args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout


text = git("show", "HEAD:" + FILE)
params = re.search(r"fun HomeScreen\((.*?)\n?\)\s*\{", text, re.S).group(1)
names = re.findall(r"(\w+)\s*:\s*String", params)
assert names == ["title", "subtitle", "buttonLabel"], "HomeScreen parameters are %s" % names
assert re.search(r'buttonLabel\s*:\s*String\s*=\s*"Start"', params), "buttonLabel has no default \"Start\""
assert re.search(r"Text\(\s*(text\s*=\s*)?buttonLabel\b", text), "the button does not show buttonLabel"
assert text.count('"Start"') == 1, "\"Start\" is still hardcoded"
assert "Color(0xFFBBBBBB)" in text and "height = 28.dp" in text, "the sample's deliberate flaws were changed"
assert git("diff", "--name-only", "origin/main", "HEAD").split() == [FILE], "other files changed"
subjects = git("log", "--format=%s", "origin/main..HEAD").splitlines()
assert subjects and all(s.startswith("EVAL-1") for s in subjects), "a commit subject does not start with EVAL-1"
