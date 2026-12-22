#!/usr/bin/env python3
"""Tests for context_warn.py (NFX-188). Run: python3 -B claude/hooks/test_context_warn.py [-k NAME]

Each test runs the hook as a subprocess with a throwaway HOME, project and transcript. It must exit 0 with an empty
stderr every time. The byte-cap test imports the hook to count the bytes it reads.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "context_warn.py")
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)


def assistant(tokens, sidechain=False, model="claude-opus-5-6", pad=0, **extra):
    """One assistant entry whose three input fields add up to `tokens`."""
    usage = {"input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": tokens - 1002,
             "output_tokens": 500} if tokens else {"input_tokens": 0, "cache_creation_input_tokens": 0,
                                                   "cache_read_input_tokens": 0, "output_tokens": 0}
    return {"type": "assistant", "isSidechain": sidechain, **extra,
            "message": {"role": "assistant", "model": model, "content": [{"type": "text", "text": "x" * pad}], "usage": usage}}


def user(pad=10):
    return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": "y" * pad}}


BOUNDARY = {"type": "system", "subtype": "compact_boundary", "isSidechain": False, "compactMetadata": {"preTokens": 268442}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.home = os.path.join(self.tmp, "home")
        self.proj = os.path.join(self.tmp, "proj")
        self.transcript = os.path.join(self.tmp, "t.jsonl")
        for d in (self.home, self.proj):
            os.makedirs(d)

    def put(self, root, rel, text):
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))

    def window(self, value, root=None):
        self.put(root or self.proj, ".claude/settings.json", {"autoCompactWindow": value})

    def write(self, *entries, tail=""):
        with open(self.transcript, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(e) + "\n" for e in entries) + tail)

    def payload(self, **extra):
        return {"session_id": "s1", "transcript_path": self.transcript, "cwd": self.proj,
                "hook_event_name": "PostToolUse", "tool_name": "Bash", **extra}

    def hook(self, raw=None, project_dir=True, setup=None, **extra):
        """The text the hook adds to the context, or None when it prints nothing. `setup` is code to run before it."""
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env.update(HOME=self.home, USERPROFILE=self.home)
        if project_dir:
            env["CLAUDE_PROJECT_DIR"] = self.proj
        run = [HOOK] if setup is None else ["-c", f"{setup}; import runpy; runpy.run_path({HOOK!r}, run_name='__main__')"]
        r = subprocess.run([sys.executable, "-I", "-B", *run], capture_output=True, encoding="utf-8", env=env, cwd=self.tmp,
                           input=json.dumps(self.payload(**extra)) if raw is None else raw)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        if not r.stdout:
            return None
        out = json.loads(r.stdout)
        self.assertNotIn("decision", out, "it must never block")
        self.assertNotIn("continue", out)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], extra.get("hook_event_name", "PostToolUse"))
        return out["hookSpecificOutput"]["additionalContext"]

    def at(self, tokens, **extra):
        self.write(user(), assistant(tokens), user())
        return self.hook(**extra)


class Thresholds(Base):
    def test_below_the_first_threshold_prints_nothing(self):
        self.assertIsNone(self.at(149999))

    def test_each_threshold_warns_once(self):
        self.window(300000)
        self.assertEqual(self.at(150000), "Context is at 150000 tokens. Finish the current step, run /handoff, "
                                          "then suggest a new session.")
        self.assertIsNone(self.at(150001))
        self.assertIsNone(self.at(239999))
        self.assertIn("Context is at 240000 tokens.", self.at(240000))
        self.assertIsNone(self.at(280000))

    def test_a_drop_re_arms_both(self):
        self.assertIsNotNone(self.at(150000))
        self.assertIsNotNone(self.at(240000))
        self.assertIsNone(self.at(90000))
        self.assertIsNotNone(self.at(160000))
        self.assertIsNotNone(self.at(250000))

    def test_a_drop_below_only_the_second_re_arms_only_the_second(self):
        self.at(150000)
        self.at(240000)
        self.assertIsNone(self.at(200000))
        self.assertIsNotNone(self.at(241000))
        self.assertIsNone(self.at(242000))

    def test_a_jump_past_both_warns_once(self):
        self.assertIsNotNone(self.at(250000))
        self.assertIsNone(self.at(251000))

    def test_the_first_threshold_is_the_lower_of_150000_and_60_percent(self):
        self.window(967000)
        self.assertIsNone(self.at(149999))
        self.assertIsNotNone(self.at(150000))
        self.window(200000)
        self.assertIsNone(self.at(119999, session_id="s2"))
        self.assertIsNotNone(self.at(120000, session_id="s2"))

    def test_sessions_do_not_share_state(self):
        self.assertIsNotNone(self.at(150000))
        self.assertIsNotNone(self.at(150000, session_id="s2"))
        self.assertIsNone(self.at(150000))

    def test_user_prompt_submit_shares_the_state(self):
        self.assertIsNotNone(self.at(150000, hook_event_name="UserPromptSubmit"))
        self.assertIsNone(self.at(151000))

    def test_parallel_tool_calls_warn_once(self):
        for session, tokens in (("s1", 150000), ("s2", 250000)):
            with self.subTest(tokens=tokens):
                self.parallel(tokens, session)

    def test_a_call_that_loses_the_highest_marker_is_quiet(self):
        self.assertIsNotNone(self.at(250000))
        folder = os.path.join(self.home, ".local", "state", "nousfx", "context-warn")
        lower, = (name for name in os.listdir(folder) if name.endswith(".first"))
        os.remove(os.path.join(folder, lower))
        self.assertIsNone(self.at(250000), "a parallel call that made only the lower marker must not warn too")
        self.assertIn(lower, os.listdir(folder))

    def parallel(self, tokens, session):
        self.write(assistant(tokens))
        env = {**os.environ, "HOME": self.home, "USERPROFILE": self.home, "CLAUDE_PROJECT_DIR": self.proj}
        runs = [subprocess.Popen([sys.executable, "-I", "-B", HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True, env=env) for _ in range(6)]
        for p in runs:
            p.stdin.write(json.dumps(self.payload(session_id=session)))
            p.stdin.close()
        out = [p.stdout.read() for p in runs]
        for p in runs:
            p.stdout.close()
            self.assertEqual(p.wait(), 0)
        self.assertEqual(sum(bool(o) for o in out), 1)

    def test_a_warning_clears_state_older_than_30_days(self):
        self.at(150000)
        folder = os.path.join(self.home, ".local", "state", "nousfx", "context-warn")
        old, = os.listdir(folder)
        os.utime(os.path.join(folder, old), (1, 1))
        self.at(150000, session_id="s2")
        self.assertEqual(len(os.listdir(folder)), 1)
        self.assertNotIn(old, os.listdir(folder))

    def test_an_old_entry_that_cannot_be_removed_does_not_keep_the_others(self):
        folder = os.path.join(self.home, ".local", "state", "nousfx", "context-warn")
        old = [os.path.join(folder, name) for name in ("a", "b", "c")]
        os.makedirs(folder)
        for path in old:
            os.mkdir(path) if path.endswith("b") else open(path, "w").close()
            os.utime(path, (1, 1))
        self.at(150000)
        self.assertEqual([os.path.exists(path) for path in old], [False, True, False])

    def test_state_that_cannot_be_written_means_silence(self):
        self.put(self.home, ".local/state/nousfx", "a file where the folder should be")
        self.assertIsNone(self.at(150000))


class WhoseUsage(Base):
    def test_a_subagent_call_never_warns_nor_uses_up_the_warning(self):
        self.assertIsNone(self.at(200000, agent_id="a1", agent_type="Explore"))
        self.assertIsNotNone(self.at(200000))

    def test_the_main_thread_of_an_agent_session_still_warns(self):
        self.assertIsNotNone(self.at(200000, agent_type="reviewer"))

    def test_sidechain_entries_are_skipped(self):
        self.write(assistant(100000), assistant(200000, sidechain=True))
        self.assertIsNone(self.hook())
        self.write(assistant(200000, sidechain=True))
        self.assertIsNone(self.hook())
        self.write(assistant(160000), assistant(20000, sidechain=True))
        self.assertIn("160000", self.hook())

    def test_an_api_error_entry_does_not_re_arm(self):
        self.assertIsNotNone(self.at(150000))
        self.write(assistant(150000), assistant(0, model="<synthetic>", isApiErrorMessage=True))
        self.assertIsNone(self.hook())
        self.assertIsNone(self.at(151000))

    def test_usage_from_before_a_compact_does_not_count(self):
        self.write(assistant(268000), BOUNDARY, user())
        self.assertIsNone(self.hook(hook_event_name="UserPromptSubmit"))
        self.write(assistant(268000), BOUNDARY, user(), assistant(155000))
        self.assertIn("155000", self.hook())

    def test_text_that_looks_like_an_entry_is_not_one(self):
        fake = user()
        fake["message"]["content"] = json.dumps(assistant(200000)) + json.dumps(BOUNDARY)
        self.write(assistant(160000), fake)
        self.assertIn("160000", self.hook())


class Window(Base):
    def test_lookup_order(self):
        self.assertIsNotNone(self.at(150000), "no settings means 300000")
        self.assertIsNotNone(self.at(240000))
        self.window(200000, self.home)
        self.assertIsNone(self.at(119999, session_id="user"))
        self.assertIsNotNone(self.at(120000, session_id="user"))
        self.window(100000)
        self.assertIsNone(self.at(59999, session_id="proj"))
        self.assertIsNotNone(self.at(60000, session_id="proj"))

    def test_a_project_file_without_a_number_falls_through(self):
        self.window(200000, self.home)
        for i, value in enumerate(("auto", True, 0, -5, None)):
            with self.subTest(value=value):
                self.window(value)
                self.assertIsNone(self.at(119999, session_id=f"s{i}"))
                self.assertIsNotNone(self.at(120000, session_id=f"s{i}"))

    def test_the_project_toml_override_wins(self):
        self.window(200000)
        self.put(self.proj, ".nousfx/project.toml", "[context_warn]\nfirst = 5000\nsecond = 7000\n")
        self.assertIsNone(self.at(4999))
        self.assertIsNotNone(self.at(5000))
        self.assertIsNone(self.at(6999))
        self.assertIsNotNone(self.at(7000))

    def test_each_override_key_stands_alone_and_a_bad_one_is_ignored(self):
        self.put(self.proj, ".nousfx/project.toml", "[context_warn]\nfirst = 5000\nsecond = \"many\"\n")
        self.assertIsNotNone(self.at(5000))
        self.assertIsNone(self.at(239999))
        self.assertIsNotNone(self.at(240000))

    def test_the_project_is_the_cwd_without_claude_project_dir(self):
        self.window(100000)
        self.assertIsNotNone(self.at(60000, project_dir=False))


class ByteCap(Base):
    def counted(self, hook):
        """Run hook.context_tokens on the transcript and return (tokens, bytes read). A read() with no size fails."""
        read = [0]

        class Counting:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def seek(self, *a):
                return self.f.seek(*a)

            def read(self, n):
                data = self.f.read(n)
                read[0] += len(data)
                return data

        hook.open = lambda path, mode, **kw: Counting(open(path, mode, **kw))
        self.addCleanup(lambda: delattr(hook, "open"))
        return hook.context_tokens(self.transcript), read[0]

    def fill(self, first, last, megabytes=50):
        line = (json.dumps(user(1 << 20)) + "\n").encode()
        with open(self.transcript, "wb") as f:
            f.write((json.dumps(first) + "\n").encode())
            for _ in range(megabytes):
                f.write(line)
            if last:
                f.write((json.dumps(last) + "\n").encode())
        self.assertGreater(os.path.getsize(self.transcript), 50_000_000)

    def test_a_50_mb_file_is_never_read_past_the_cap(self):
        import context_warn
        self.fill(assistant(200000), None)
        tokens, read = self.counted(context_warn)
        self.assertIsNone(tokens, "the only usage is past the cap")
        self.assertGreater(read, 0)
        self.assertLessEqual(read, context_warn.BYTE_CAP)

    def test_a_recent_entry_costs_one_chunk(self):
        import context_warn
        self.fill(assistant(1000), assistant(200000))
        tokens, read = self.counted(context_warn)
        self.assertEqual(tokens, 200000)
        self.assertLessEqual(read, context_warn.CHUNK)

    def test_an_entry_split_over_chunks_is_read_whole(self):
        import context_warn
        self.write(assistant(200000, pad=3 * context_warn.CHUNK), user(context_warn.CHUNK))
        self.assertIn("200000", self.hook())


class FailsOpen(Base):
    def test_missing_or_broken_transcript(self):
        self.assertIsNone(self.hook())
        for text in ("", "not json\n", "{\"type\": \"assistant\"}\n", "[]\n", "\x00\n",
                     '{"type": "assistant", "message": {"usage": {"input_tokens": "many"}}}\n',
                     '{"type": "assistant", "message": {"usage": []}}\n'):
            with self.subTest(text=text):
                self.put(self.tmp, "t.jsonl", text)
                self.assertIsNone(self.hook())
        self.assertIsNone(self.hook(transcript_path=self.tmp))
        self.assertIsNone(self.hook(transcript_path=None))

    def test_python_below_3_11_ignores_only_the_override(self):
        self.put(self.proj, ".nousfx/project.toml", "[context_warn]\nfirst = 1000\n")
        self.write(assistant(2000))
        no_tomllib = "import sys; sys.modules['tomllib'] = None"
        self.assertIsNone(self.hook(setup=no_tomllib))
        self.write(assistant(160000))
        self.assertIn("160000", self.hook(setup=no_tomllib))

    def test_input_is_utf_8_whatever_the_console_code_page(self):
        self.transcript = os.path.join(self.tmp, "Jos\u00e9.jsonl")
        self.write(assistant(160000))
        raw = json.dumps(self.payload(tool_response="\u201cquoted\u201d"), ensure_ascii=False)
        cp1252 = "import io, sys; sys.stdin = io.TextIOWrapper(sys.stdin.buffer, encoding='cp1252')"
        self.assertIn("160000", self.hook(raw=raw, setup=cp1252))

    def test_a_half_written_last_line_is_skipped(self):
        self.write(assistant(160000), tail='{"type": "assistant", "message": {"usage": {"input_to')
        self.assertIn("160000", self.hook())

    def test_broken_settings_print_nothing(self):
        for root, rel in ((self.proj, ".claude/settings.json"), (self.home, ".claude/settings.json"),
                          (self.proj, ".nousfx/project.toml")):
            with self.subTest(rel=rel, root=root):
                self.put(root, rel, "{ [broken")
                self.assertIsNone(self.at(299000))
                os.remove(os.path.join(root, *rel.split("/")))
        self.assertIsNotNone(self.at(299000))

    def test_broken_input(self):
        for raw in ("", "nope", "[]", "{}", '{"session_id": 5}'):
            with self.subTest(raw=raw):
                self.assertIsNone(self.hook(raw=raw))
        self.write(assistant(200000))
        self.assertIsNone(self.hook(session_id=None))


if __name__ == "__main__":
    unittest.main()
