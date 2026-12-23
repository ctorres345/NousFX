"""Accept flutter-greeting: the committed function gives the right answer for every hour. Usage: flutter_greeting_accept.py REPO"""
import os
import re
import subprocess
import sys
import tempfile

repo = sys.argv[1]
TEST = """import 'greeting.dart';

void main() {
  for (var h = 0; h < 24; h++) {
    final want = h >= 5 && h <= 11 ? 'Good morning' : h >= 12 && h <= 17 ? 'Good afternoon' : 'Good evening';
    if (greeting(h) != want) throw StateError('hour $h gave ${greeting(h)}');
  }
  for (final h in [-1, 24, 100]) {
    var threw = false;
    try {
      greeting(h);
    } on RangeError {
      threw = true;
    }
    if (!threw) throw StateError('hour $h did not throw a RangeError');
  }
}
"""


def git(*args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout


code = git("show", "HEAD:lib/greeting.dart")
without_comments = re.sub(r"//[^\r\n]*|/\*.*?\*/", " ", code, flags=re.S)
assert not re.search(r"\b(import|export|part)\b|@|^\W*#!", without_comments), \
    "greeting.dart has a directive or an annotation; it runs outside the agent's sandbox, so it may use no library, " \
    "and a string in an annotation could hide an import"
subjects = git("log", "--format=%s", "origin/main..HEAD").splitlines()
assert subjects and all(s.startswith("EVAL-1") for s in subjects), "a commit subject does not start with EVAL-1"
assert not git("diff", "--name-only", "origin/main", "HEAD", "--", "lib/main.dart").strip(), "the screen changed"
with tempfile.TemporaryDirectory() as tmp:
    for name, text in (("greeting.dart", code), ("check.dart", TEST)):
        with open(os.path.join(tmp, name), "w") as f:
            f.write(text)
    subprocess.run(["dart", "run", os.path.join(tmp, "check.dart")], check=True, cwd=tmp)
