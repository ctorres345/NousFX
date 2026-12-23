#!/usr/bin/env python3
"""Tests for jira_ticket.py and the --jira option of prove.py and failure_modes.py (NFX-284).
Run: python3 -B claude/skills/review-loop/scripts/test_jira_ticket.py

Never the live Jira or the real keychain: every test replaces jira_ticket.run, the one place the helper starts a
program (`security` and `curl`), and a call the test did not expect fails it.
"""
import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)

import failure_modes  # noqa: E402
import jira_ticket  # noqa: E402
import prove  # noqa: E402

EMAIL = "someone@example.com"
TOKEN = "STUB-token-value"
BASIC = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()


def text(value, *marks):
    return {"type": "text", "text": value, **({"marks": [{"type": m} for m in marks]} if marks else {})}


def para(*nodes):
    return {"type": "paragraph", "content": list(nodes)}


def heading(value, level=2):
    return {"type": "heading", "attrs": {"level": level}, "content": [text(value)]}


def bullets(*items):
    """A bulletList; an item is a list of inline nodes, or a dict used as it is."""
    return {"type": "bulletList", "content": [
        i if isinstance(i, dict) else {"type": "listItem", "content": [para(*i)]} for i in items]}


def doc(*blocks):
    return {"type": "doc", "version": 1, "content": list(blocks)}


def reply(description, status=200):
    return json.dumps({"key": "PAP-77", "fields": {"description": description}}) + f"\n{status}"


class Stub:
    """Stands in for jira_ticket.run. `curl` is (exit code, stdout); `keychain` is the exit code of `security`."""

    def __init__(self, curl=(0, ""), keychain=0, raises=None):
        self.curl, self.keychain, self.raises, self.calls = curl, keychain, raises, []

    def __call__(self, argv, stdin=""):
        self.calls.append((argv, stdin))
        if argv[0] == "/usr/bin/security":
            out = "" if self.keychain else TOKEN + "\n" if "-w" in argv else f'    "acct"<blob>="{EMAIL}"\n'
            return subprocess.CompletedProcess(argv, self.keychain, out, "")
        if argv[0] == "/usr/bin/curl":
            if self.raises:
                raise self.raises
            return subprocess.CompletedProcess(argv, self.curl[0], self.curl[1], f"curl: stderr {BASIC}")
        raise AssertionError(f"unexpected program {argv[0]}")


class Base(unittest.TestCase):
    def cli(self, module, *argv, stub, platform="darwin"):
        """(exit code, stdout, stderr) of module.main(argv) with the stub in place."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(jira_ticket, "run", stub), mock.patch.object(jira_ticket.sys, "platform", platform), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = module.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()


# PAP-77's nine criteria, shortened. Its retro (finding F2) names the three proofs prove.py refused as filed: AC1 with
# trailing prose, AC6 "a test in `flutter test`" and AC7 a prose Python test, on lines 3, 8 and 9 of the section.
CHECK = "~/.local/share/nousfx/via/venv/bin/python3 tool/art_to_puzzle.py --check"
PAP_77 = doc(
    heading("Goal"), para(text("The game builds pictures from bundled PNGs.")),
    heading("Acceptance criteria"),
    bullets(
        [text("[ ] The 20 approved sources pass. Proof: "), text(CHECK, "code"), text(" reports 20 pictures, 0 failed")],
        [text("[ ] Every picture comes from its PNG. Proof: "), text("flutter test test/game_test.dart", "code")],
        [text("[ ] No PNG is orphaned. Proof: "), text("flutter test test/art_assets_test.dart", "code")],
        [text("[ ] Other courses still build. Proof: "), text("flutter test test/store_flavor_test.dart", "code")],
        [text("[ ] The per-picture tests pass. Proof: "), text("flutter analyze && flutter test", "code")],
        [text("[ ] An early read fails loudly. Proof: a test in "), text("flutter test", "code")],
        [text("[ ] The converter check fails on each bad fixture. Proof: a Python test, one fixture per failure")],
        [text("[ ] Startup has no extra delay. Proof: manual: cold start on the emulator")],
        [text("[ ] Before and after screenshots. Proof: manual: emulator screenshots")]),
    heading("Failure modes"),
    bullets([text("A PNG is missing: the loader fails loudly | never silently.")],
            [text("A screen reads "), text("allCourses", "code"), text(" too early [see PAP-76].")]),
    heading("Environment"), para(text("env-emulator")))


class Pap77(Base):
    def test_lint_reports_the_three_refused_lines_and_exits_2(self):
        code, out, err = self.cli(prove, "lint", "--jira", "PAP-77", stub=Stub((0, reply(PAP_77))))
        self.assertEqual(code, 2, out + err)
        self.assertEqual([ln.split(":")[0] for ln in out.splitlines()], ["line 3", "line 8", "line 9"])

    def test_criteria_that_parse_pass(self):
        good = doc(heading("Acceptance criteria"), bullets([text("[ ] Works. Proof: "), text("true", "code")]))
        code, out, err = self.cli(prove, "lint", "--jira", "PAP-77", stub=Stub((0, reply(good))))
        self.assertEqual((code, out), (0, "  command: true\n1 Proof: line(s) OK\n"
                                       f"--expect {prove.proofs_sha([('command', 'true')])}\n"), err)


class SameTable(Base):
    def test_list_prints_the_same_table_as_the_file_form(self):
        connector = ("## Goal\n\nThe game.\n\n## Failure modes\n\n"
                     "* A PNG is missing: the loader fails loudly | never silently.\n"
                     "* A screen reads `allCourses` too early \\[see PAP-76\\].\n\n## Environment\n\nenv-emulator\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ticket.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write(connector)
            by_file = self.cli(failure_modes, "list", path, stub=Stub())
        stub = Stub((0, reply(PAP_77)))
        by_key = self.cli(failure_modes, "list", "--jira", "PAP-77", stub=stub)
        self.assertEqual(by_key, by_file)
        self.assertEqual(by_key[0], 0)
        self.assertEqual(by_key[1].count("| FM"), 2)

    def test_check_takes_the_table_file_after_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "table.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write("| FM1 x | `test_a` |\n")
            code, out, _ = self.cli(failure_modes, "check", "--jira", "PAP-77", path, stub=Stub((0, reply(PAP_77))))
        self.assertEqual(code, 1)
        self.assertIn("FM2 | med", out)
        self.assertIn("Failure-Modes: 2 listed, 1 tested, 0 waived, 1 missing", out)


class FetchFailure(Base):
    def refused(self, stub, cause, key="PAP-77", platform="darwin"):
        for module, cmd in ((prove, "lint"), (failure_modes, "list")):
            with self.subTest(cause=cause, module=module.__name__):
                code, out, err = self.cli(module, cmd, "--jira", key, stub=stub, platform=platform)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(cause, err)
                self.assertIn("pass that file instead", err)
                for secret in (TOKEN, BASIC, EMAIL):
                    self.assertNotIn(secret, err)

    def test_no_network(self):
        self.refused(Stub((6, "\n000")), "cannot reach Jira")
        self.refused(Stub((28, "\n000")), "timed out")
        self.refused(Stub(raises=subprocess.TimeoutExpired(["curl", BASIC], 30)), "cannot run /usr/bin/curl")

    def test_a_connection_that_is_not_trusted(self):
        self.refused(Stub((60, "\n000")), "certificate")

    def test_no_credential(self):
        stub = Stub(keychain=44)
        self.refused(stub, "no Jira token in the keychain")
        self.assertNotIn("/usr/bin/curl", [argv[0] for argv, _ in stub.calls])

    def test_a_locked_or_refused_keychain(self):
        self.refused(Stub(keychain=51), "exit 51")

    def test_not_macos(self):
        stub = Stub()
        self.refused(stub, "macOS", platform="win32")
        self.assertEqual(stub.calls, [])

    def test_http_errors_name_the_cause_and_never_the_body(self):
        for status, cause in ((401, "token"), (403, "token"), (404, "PAP-77"), (302, "HTTP 302"), (500, "HTTP 500")):
            self.refused(Stub((0, f"body {TOKEN}\n{status}")), cause)

    def test_a_reply_that_is_not_a_ticket(self):
        for body in ("<html>", "[]", "{}", '{"fields": null}', '{"fields": {"description": "text"}}'):
            self.refused(Stub((0, body + "\n200")), "not a ticket")

    def test_an_empty_description_is_not_an_empty_pass(self):
        self.refused(Stub((0, reply(None))), "no description")
        self.refused(Stub((0, reply(doc(para())))), "no description")

    def test_a_key_that_is_not_one_starts_nothing(self):
        for key in ("PAP-77/../../myself", "pap-77", "PAP-0", "", "PAP-77?x=1", "PAP-77\n"):
            stub = Stub()
            self.refused(stub, "not a Jira key", key=key)
            self.assertEqual(stub.calls, [])

    def test_no_acceptance_criteria(self):
        for blocks in ([para(text("x"))], [heading("Acceptance criteria"), heading("Review"), para(text("x"))],
                       [heading("Acceptance criteria"), para(text("x"))] * 2):
            code, out, err = self.cli(prove, "lint", "--jira", "PAP-77", stub=Stub((0, reply(doc(*blocks)))))
            self.assertEqual((code, out), (2, ""))
            self.assertIn("Acceptance criteria", err)

    def test_a_malformed_node_is_refused(self):
        for bad in ({"type": "paragraph", "content": [{"marks": [{"type": "code"}], "type": "text"}]}, {"content": []}):
            self.refused(Stub((0, reply(doc(bad)))), "a shape this script cannot read")

    def test_the_key_and_a_file_together_are_refused(self):
        stub = Stub()
        self.assertEqual(self.cli(prove, "lint", "x.md", "--jir", "PAP-77", stub=stub)[0], 2)
        self.assertEqual(self.cli(failure_modes, "list", "x.md", "--jir", "PAP-77", stub=stub)[0], 2)
        self.assertEqual(self.cli(prove, "lint", "x.md", "--jira", "PAP-77", stub=stub)[0], 2)
        self.assertEqual(self.cli(prove, "lint", stub=stub)[0], 2)
        self.assertEqual(self.cli(failure_modes, "check", "--jira", "PAP-77", "t.md", "x.md", stub=stub)[0], 2)
        self.assertEqual(stub.calls, [])


class Expect(Base):
    """`run` and `base-check` start only the proofs that `lint` listed: the ticket can change in between."""

    def ticket(self, command):
        return Stub((0, reply(doc(heading("Acceptance criteria"), bullets([text("a. Proof: "), text(command, "code")])))))

    def test_a_proof_edited_after_lint_never_starts(self):
        _, out, _ = self.cli(prove, "lint", "--jira", "PAP-77", stub=self.ticket("true"))
        expect = out.splitlines()[-1].split()
        for cmd in (["run"], ["base-check", "--base", "HEAD"]):
            for more, stub in ((expect, self.ticket("false")), ([], self.ticket("true"))):
                with self.subTest(cmd=cmd, more=more), mock.patch.object(prove, "load_gate"), \
                        mock.patch.object(prove, "prepare", side_effect=AssertionError("went on")), \
                        mock.patch.object(prove, "base_commit", side_effect=AssertionError("went on")):
                    code, out, err = self.cli(prove, *cmd, "--jira", "PAP-77", *more, stub=stub)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("lint --jira PAP-77", err)

    def test_the_proofs_lint_listed_go_on(self):
        _, out, _ = self.cli(prove, "lint", "--jira", "PAP-77", stub=self.ticket("true"))
        with mock.patch.object(prove, "load_gate"), \
                mock.patch.object(prove, "prepare", side_effect=prove.Refused("reached prepare")):
            _, _, err = self.cli(prove, "run", "--jira", "PAP-77", *out.splitlines()[-1].split(),
                                 stub=self.ticket("true"))
        self.assertIn("reached prepare", err)


class Request(Base):
    """The token goes to one host, as a header read from stdin."""

    def test_the_token_is_only_in_curls_stdin(self):
        stub = Stub((0, reply(PAP_77)))
        self.cli(failure_modes, "list", "--jira", "PAP-77", stub=stub)
        (argv, stdin), = [c for c in stub.calls if c[0][0] == "/usr/bin/curl"]
        self.assertEqual(argv[1], "-q", "curl reads ~/.curlrc unless -q comes first")
        self.assertTrue(argv[-1].startswith("https://api.atlassian.com/ex/jira/"))
        self.assertTrue(argv[-1].endswith("/rest/api/3/issue/PAP-77?fields=description"))
        self.assertIn(BASIC, stdin)
        for secret in (TOKEN, BASIC, EMAIL):
            self.assertNotIn(secret, " ".join(argv))
        self.assertNotIn("-L", argv)
        self.assertNotIn("--location", argv)

    def test_a_proxy_or_ca_bundle_set_by_the_repo_reaches_neither_program(self):
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://evil", "CURL_CA_BUNDLE": "/x"}), \
                mock.patch.object(jira_ticket.subprocess, "run") as started:
            jira_ticket.run(["/usr/bin/curl"], "x")
        env = started.call_args.kwargs["env"]
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertNotIn("CURL_CA_BUNDLE", env)


class Markdown(unittest.TestCase):
    """The text matches what the Atlassian connector returns."""

    def md(self, *blocks):
        return jira_ticket.markdown(doc(*blocks))

    def test_blocks(self):
        for blocks, want in (
                ([heading("Scope", 3), para(text("a"))], "### Scope\n\na\n"),
                ([bullets([text("[ ] a")])], "* \\[ \\] a\n"),
                ([bullets({"type": "listItem", "content": [para(text("a")), bullets([text("b")])]}, [text("c")])],
                 "* a\n  * b\n* c\n"),
                ([{"type": "orderedList", "content": [{"type": "listItem", "content": [para(text("a"))]},
                                                      {"type": "listItem", "content": [para(text("b"))]}]}],
                 "1. a\n2. b\n"),
                ([{"type": "taskList", "content": [
                    {"type": "taskItem", "attrs": {"state": "DONE"}, "content": [text("a")]},
                    {"type": "taskItem", "attrs": {"state": "TODO"}, "content": [text("b")]}]}], "* [x] a\n* [ ] b\n"),
                ([{"type": "codeBlock", "attrs": {"language": "sh"}, "content": [text("# [x]\ny")]}],
                 "```sh\n# [x]\ny\n```\n"),
                ([{"type": "blockquote", "content": [para(text("a"))]}], "> a\n"),
                ([para(text("a")), {"type": "rule"}, para(text("b"))], "a\n\n---\n\nb\n"),
                ([{"type": "panel", "content": [bullets([text("a")])]}], "* a\n"),
                ([para(text("a"), {"type": "hardBreak"}, text("b"))], "a  \nb\n")):
            with self.subTest(want=want):
                self.assertEqual(self.md(*blocks), want)

    def test_a_table(self):
        def row(kind, *cells):
            return {"type": "tableRow", "content": [{"type": kind, "content": [para(text(c))]} for c in cells]}
        self.assertEqual(self.md({"type": "table", "content": [row("tableHeader", "a", "b"), row("tableCell", "1|", "2")]}),
                         "| a | b |\n| --- | --- |\n| 1\\| | 2 |\n")

    def test_inline(self):
        link = {"type": "text", "text": "a", "marks": [{"type": "link", "attrs": {"href": "https://x.test"}}]}
        for nodes, want in (
                ([text("a[0]", "code")], "`a[0]`\n"),
                ([text("a", "code"), text("b", "code", "strong")], "`ab`\n"),
                ([text("Proof: ", "strong"), text("x")], "**Proof:** x\n"),
                ([text("a", "em")], "*a*\n"), ([link], "[a](https://x.test)\n"),
                ([{"type": "mention", "attrs": {"text": "@A"}}], "@A\n"),
                ([{"type": "status", "attrs": {"text": "OK"}}], "OK\n"),
                ([{"type": "inlineCard", "attrs": {"url": "https://x.test"}}], "https://x.test\n")):
            with self.subTest(want=want):
                self.assertEqual(self.md(para(*nodes)), want)

    def test_plain_text_never_becomes_a_heading_or_a_bullet(self):
        for typed, want in (("## Failure modes", "\\## Failure modes\n"), ("* x", "\\* x\n"), ("1. x", "1\\. x\n"),
                            ("```", "\\```\n")):
            with self.subTest(typed=typed):
                self.assertEqual(self.md(para(text(typed))), want)

    def test_a_line_break_character_inside_text_starts_no_line(self):
        for sep in ("\r\n", "\r", "\u2028", "\x0b", "\x85"):
            with self.subTest(sep=sep):
                self.assertEqual(self.md(para(text(f"a{sep}## Next"))), "a ## Next\n")
                self.assertEqual(self.md(para(text(f"a{sep}-k b", "code"))), "`a -k b`\n")
                self.assertEqual(self.md({"type": "codeBlock", "content": [text(f"a{sep}b")]}), "```\na\nb\n```\n")
                self.assertEqual(self.md(para({"type": "status", "attrs": {"text": f"a{sep}b"}})), "a b\n")

    def test_a_task_that_holds_blocks_keeps_its_text(self):
        self.assertEqual(self.md({"type": "taskList", "content": [
            {"type": "blockTaskItem", "attrs": {"state": "TODO"}, "content": [para(text("a"))]}]}), "* [ ] a\n")

    def test_a_node_with_no_rule_beside_text_drops_none_of_it(self):
        def task(*nodes):
            return self.md({"type": "taskList", "content": [
                {"type": "taskItem", "attrs": {"state": "TODO"}, "content": list(nodes)}]})
        self.assertEqual(task(text("a. Proof: "), text("false", "code"), {"type": "mediaInline", "attrs": {}}),
                         "* [ ] a. Proof: `false`[mediaInline]\n")
        self.assertEqual(task(text("a"), para(text("b"))), "* [ ] a\n  b\n")

    def test_a_line_break_in_a_task_starts_no_heading(self):
        self.assertEqual(self.md({"type": "taskList", "content": [
            {"type": "taskItem", "content": [text("a"), {"type": "hardBreak"}, text("## x")]}]}),
            "* [ ] a  \n  \\## x\n")

    def test_a_line_break_in_a_heading_starts_no_heading(self):
        self.assertEqual(self.md({"type": "heading", "attrs": {"level": 3}, "content": [
            text("s"), {"type": "hardBreak"}, text("## Next")]}), "### s ## Next\n")

    def test_an_unknown_block_keeps_its_text(self):
        self.assertEqual(self.md({"type": "newThing", "content": [para(text("a"))]}), "a\n")
        self.assertEqual(self.md({"type": "newThing", "attrs": {}}, para(text("b"))), "[newThing]\n\nb\n")


class Criteria(unittest.TestCase):
    def test_the_section_ends_at_the_next_heading_and_a_fence_hides_one(self):
        ticket = "## Acceptance criteria:\n\n* a\n### Sub\n```\n## Not a heading\n```\n* b\n\n## Next\n* c\n"
        self.assertEqual(jira_ticket.acceptance_criteria(ticket),
                         "## Acceptance criteria:\n\n* a\n### Sub\n```\n## Not a heading\n```\n* b\n")

    def test_a_proof_outside_the_section_is_named_not_dropped(self):
        ticket = "## Acceptance criteria\n\n* a. Proof: `true`\n\n## More\n\n* b. Proof: `false`\n"
        with mock.patch.object(jira_ticket, "description", return_value=ticket), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(prove.main(["lint", "--jira", "PAP-77"]), 0)
        self.assertIn("1 Proof: line(s) outside", err.getvalue())


if __name__ == "__main__":
    unittest.main()
