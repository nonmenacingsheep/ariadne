import unittest

from ariadne2.adapters import Adapter, AdapterError, Verb
from ariadne2.core import models
from ariadne2.core import loop
from ariadne2.core.loop import MAX_TOOL_ROUNDS, Conversation


class Fake(Adapter):
    name = "spotify"

    def __init__(self, publish):
        super().__init__(publish)
        self.ran = []

        async def next_():
            self.ran.append("next")
            return "Skipped. Now playing: B."

        async def fail():
            raise AdapterError("Spotify isn't running.")

        async def crash():
            raise RuntimeError("x")

        self.verbs = [Verb("next", "Skip.", {}, next_, "next"), Verb("fail", "Fails.", {}, fail),
                      Verb("crash", "Crashes.", {}, crash)]


class ToolModel:
    """Each reply is a list of text deltas and ToolUse objects, like models.stream's."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def __call__(self, system, messages, model, tools=None):
        self.calls.append({"messages": messages, "tools": tools})
        for part in self.replies.pop(0):
            yield part


def use(name, id="tu1", **inp):
    return models.ToolUse(id, name, inp)


class ToolLoopTests(unittest.IsolatedAsyncioTestCase):
    def make(self, replies, **kw):
        self.sent = []

        async def publish(m):
            self.sent.append(m)
        self.adapter = Fake(publish)
        self.model = ToolModel(replies)
        return Conversation(publish, lambda: {}, model=self.model,
                            adapters={"spotify": self.adapter}, **kw)

    def her(self):
        return [m for m in self.sent if m["t"] == "chat" and m["role"] == "aries"]

    def actions(self):
        return [(m["verb"], m["phase"]) for m in self.sent if m["t"] == "action"]

    async def test_text_tool_result_then_continued_text_in_one_bubble(self):
        c = self.make([["Skipping. ", use("spotify_next")], ["B is up. ", "Nice."]])
        sentences = []
        c.on_sentence = sentences.append
        c.submit("skip")
        await c.idle()
        self.assertEqual(self.adapter.ran, ["next"])
        self.assertEqual(self.actions(), [("next", "started"), ("next", "done")])
        her = self.her()
        self.assertEqual(len({m["id"] for m in her}), 1)
        self.assertEqual("".join(m["delta"] for m in her), "Skipping. B is up. Nice.")
        self.assertEqual([m["done"] for m in her].count(True), 1)
        self.assertTrue(her[-1]["done"])
        self.assertEqual(sentences, ["Skipping.", "B is up.", "Nice."])
        # the second call saw the assistant tool_use and the user tool_result
        second = self.model.calls[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "user"])
        self.assertEqual(second[1]["content"][0], {"type": "text", "text": "Skipping. "})
        self.assertEqual(second[1]["content"][1]["type"], "tool_use")
        self.assertEqual(second[2]["content"], [{"type": "tool_result", "tool_use_id": "tu1",
                                                 "content": "Skipped. Now playing: B."}])
        self.assertEqual(c.history[-1], {"role": "assistant",
                                         "content": "Skipping. B is up. Nice.\n⟦ran: spotify_next → Skipped. Now playing: B.⟧"})
        self.assertEqual(len(c.history), 2)             # tool traffic isn't kept

    async def test_tools_offered_every_round_and_words_join_with_space(self):
        c = self.make([["Hold on.", use("spotify", action="next")], ["Done."]])
        c.submit("x")
        await c.idle()
        self.assertTrue(all(call["tools"] and call["tools"][0]["name"] == "spotify"
                            for call in self.model.calls))
        self.assertEqual("".join(m["delta"] for m in self.her()), "Hold on. Done.")

    async def test_model_content_is_passed_back_verbatim(self):
        done = models.Done([{"type": "thinking", "thinking": "hm", "signature": "s"},
                            {"type": "tool_use", "id": "tu1", "name": "spotify_next", "input": {}}])
        c = self.make([[use("spotify_next"), done], ["ok."]])
        c.submit("x")
        await c.idle()
        self.assertEqual(self.model.calls[1]["messages"][1]["content"], done.content)

    async def test_tool_error_goes_back_as_is_error(self):
        c = self.make([[use("spotify_fail")], ["it isn't running."]])
        c.submit("x")
        await c.idle()
        result = self.model.calls[1]["messages"][-1]["content"][0]
        self.assertEqual((result["is_error"], result["content"]), (True, "Spotify isn't running."))
        self.assertEqual(self.actions(), [("fail", "started"), ("fail", "failed")])
        self.assertEqual("".join(m["delta"] for m in self.her()), "it isn't running.")

    async def test_unknown_tool_and_crashing_tool_are_errors_not_turn_failures(self):
        c = self.make([[use("steam_launch", "a"), use("spotify_crash", "b")], ["sorry."]])
        c.submit("x")
        await c.idle()
        results = self.model.calls[1]["messages"][-1]["content"]
        self.assertTrue(all(r["is_error"] for r in results))
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b"])
        self.assertEqual("".join(m["delta"] for m in self.her()), "sorry.")

    async def test_cap_then_one_last_call_without_tools(self):
        replies = [[use("spotify_next", f"t{i}")] for i in range(MAX_TOOL_ROUNDS)]
        replies.append(["Enough."])
        c = self.make(replies)
        c.submit("x")
        await c.idle()
        self.assertEqual(len(self.adapter.ran), MAX_TOOL_ROUNDS)
        self.assertEqual(len(self.model.calls), MAX_TOOL_ROUNDS + 1)
        self.assertIsNone(self.model.calls[-1]["tools"])
        self.assertEqual("".join(m["delta"] for m in self.her()), "Enough.")

    async def test_cap_ignores_tool_use_when_none_offered(self):
        replies = [[use("spotify_next", f"t{i}")] for i in range(MAX_TOOL_ROUNDS + 1)]
        c = self.make(replies)
        c.submit("x")
        await c.idle()
        self.assertEqual(len(self.adapter.ran), MAX_TOOL_ROUNDS)      # the 9th was refused
        self.assertEqual(c.history[-1]["role"], "assistant")

    async def test_acting_without_words_makes_no_bubble_but_keeps_alternation(self):
        c = self.make([[use("spotify_next")], []])
        c.submit("x")
        await c.idle()
        self.assertEqual(self.her(), [])
        self.assertEqual([m["role"] for m in c.history], ["user", "assistant"])
        self.assertIn("spotify_next", c.history[-1]["content"])
        self.assertEqual([m["text"] for m in self.sent if m["t"] == "line"][-1], "")

    async def test_core_line_names_the_tool_while_it_runs(self):
        c = self.make([[use("spotify_next")], ["ok."]])
        c.submit("x")
        await c.idle()
        lines = [m["text"] for m in self.sent if m["t"] == "line"]
        self.assertIn("spotify next…", lines)

    async def test_model_error_after_a_tool_keeps_partial(self):
        c = self.make([])
        # raise from the generator the way models.stream does
        async def boom(system, messages, model, tools=None):
            self.model.calls.append(1)
            if len(self.model.calls) == 1:
                yield "Trying. "
                yield use("spotify_next")
            else:
                raise models.ModelError("I couldn't reach the API.")
        c.model = boom
        c.submit("x")
        await c.idle()
        text = " ".join(m["delta"] for m in self.her())
        self.assertIn("Trying.", text)
        self.assertIn("couldn't reach", text)

    async def test_no_adapters_keeps_old_model_signature(self):
        calls = []

        async def old(system, messages, model):          # 3 args, no tools
            calls.append(1)
            yield "plain."
        sent = []

        async def publish(m):
            sent.append(m)
        c = Conversation(publish, lambda: {}, model=old)
        c.submit("hi")
        await c.idle()
        self.assertEqual(calls, [1])


class ModelStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_yields_text_then_tool_use_then_done(self):
        from types import SimpleNamespace as NS

        class Block(NS):
            def model_dump(self, **kw):
                return {k: v for k, v in vars(self).items()}

        final = NS(content=[Block(type="text", text="hi"),
                            Block(type="tool_use", id="t1", name="spotify_next", input={})],
                   stop_reason="tool_use")

        class S:
            async def __aenter__(s):
                return s

            async def __aexit__(s, *a):
                return False

            @property
            def text_stream(s):
                async def gen():
                    yield "hi"
                return gen()

            async def get_final_message(s):
                return final

        class Client:
            class messages:
                seen = {}

                @classmethod
                def stream(cls, **kw):
                    cls.seen = kw
                    return S()

        tools = [{"name": "a", "description": "d", "input_schema": {"type": "object"}},
                 {"name": "b", "description": "d", "input_schema": {"type": "object"}}]
        orig = models._clients.get("anthropic")
        models._clients["anthropic"] = Client
        try:
            out = [x async for x in models.stream("sys", [], "claude-sonnet-5-5", tools)]
        finally:
            if orig is None:
                models._clients.pop("anthropic", None)
            else:
                models._clients["anthropic"] = orig
        self.assertEqual(out[0], "hi")
        self.assertEqual(out[1], models.ToolUse("t1", "spotify_next", {}))
        self.assertIsInstance(out[2], models.Done)
        self.assertEqual(out[2].stop_reason, "tool_use")
        sent = Client.messages.seen["tools"]
        self.assertEqual(sent[-1]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", tools[-1])          # caller's list untouched


if __name__ == "__main__":
    unittest.main()


class NoPlayByPlayTests(unittest.IsolatedAsyncioTestCase):
    """What she's doing, then what happened: words between later tool calls are dropped."""
    make, her = ToolLoopTests.make, ToolLoopTests.her

    async def test_only_the_opening_and_the_final_word_are_shown_and_spoken(self):
        spoken = []
        c = self.make([["On it.", use("spotify", "t1", action="next")],
                       ["Found it, still loading, one more check.", use("spotify", "t2", action="next")],
                       ["Done: B is playing."]], on_sentence=spoken.append)
        c.submit("x")
        await c.idle()
        self.assertEqual("".join(m["delta"] for m in self.her()), "On it. Done: B is playing.")
        self.assertNotIn("still loading", " ".join(spoken))
        self.assertIn("Done: B is playing.", " ".join(spoken))
        self.assertTrue(c.history[-1]["content"].startswith("On it. Done: B is playing.\n⟦ran: spotify next"))

    async def test_his_words_are_kept_as_his(self):
        turns = []
        c = self.make([["On it.", use("spotify", "t1", action="next")], ["Done: B is playing."]],
                      on_turn=lambda text, reply, when: turns.append((text, reply)))
        c.submit("skip this song")
        await c.idle()
        self.assertEqual(turns[0][0], "skip this song")          # not her final words
        self.assertTrue(turns[0][1].startswith("On it. Done: B is playing."))
        self.assertEqual(c.history[-2], {"role": "user", "content": "skip this song"})


class HushTests(unittest.IsolatedAsyncioTestCase):
    """'Aries, skip': the rest of the reply still streaming isn't spoken; the next reply is."""
    make, her = ToolLoopTests.make, ToolLoopTests.her

    async def test_skip_silences_the_rest_of_this_reply_only(self):
        spoken = []
        c = self.make([["One. Two. Three."], ["Next reply."]], on_sentence=spoken.append)

        def on_sentence(s):
            spoken.append(s)
            if s.startswith("One"):
                c.hush()                      # he said skip while she was on the first sentence
        c.on_sentence = on_sentence
        c.submit("x")
        await c.idle()
        self.assertEqual(spoken, ["One."])
        self.assertEqual("".join(m["delta"] for m in self.her()), "One. Two. Three.")   # still shown
        c.submit("y")
        await c.idle()
        self.assertEqual(spoken[-1], "Next reply.")


class BareMarkTests(unittest.IsolatedAsyncioTestCase):
    """'amazed Wait, what?' reaches her voice and face as the mark it meant to be."""
    make, her = ToolLoopTests.make, ToolLoopTests.her

    async def test_a_bare_emotion_word_becomes_a_mark(self):
        spoken = []
        c = self.make([["amaz", "ed Wait, what? sympathetic Oh no."]], on_sentence=spoken.append)
        c.submit("x")
        await c.idle()
        self.assertEqual("".join(m["delta"] for m in self.her()), "Wait, what? Oh no.")   # nothing bare, no stray spaces
        self.assertEqual(spoken, ["((amazed)) Wait, what?", "((sympathetic)) Oh no."])      # the voice gets the marks
        self.assertTrue(c.history[-1]["content"].startswith("((amazed)) Wait, what?"))

    def test_ordinary_sentences_are_left_alone(self):
        from ariadne2.core.voice.text import BareMarks
        for text in ("content is king. Okay.", "Proud of you.", "((happy)) Hi.", "hey there"):
            b = BareMarks()
            self.assertEqual(b.feed(text) + b.flush(), text)


class RecordTests(unittest.TestCase):
    """What she ran stays in her history, so she never disowns real work."""

    def test_brief_names_the_tool_and_its_point(self):
        from ariadne2.core.loop import brief
        self.assertEqual(brief("look", {"what": "DP-2"}), 'look "DP-2"')
        self.assertEqual(brief("spotify", {"action": "play", "query": "lofi"}), 'spotify play "lofi"')
        self.assertEqual(brief("todo", {}), "todo")
        self.assertTrue(brief("shell", {"command": "x" * 200}).endswith('…"'))

    def test_outcome_of_a_shell_command_is_its_output_not_its_echo(self):
        from ariadne2.core.loop import brief, outcome
        from ariadne2.core.tools.common import outside
        out = "Eneba | The Forever Winter\nG2A | The Forever Winter\nKinguin | The Forever Winter"
        text = "\n".join(['$ cp a b && cat prices', "(in ~/Downloads, exit code 0)",
                          outside("stdout:\n" + out, "the command's output")])
        gist = outcome({"content": text})
        self.assertEqual(gist, 'exit 0, 3 lines: "Eneba | The Forever Winter / G2A | The Forever Winter / '
                               'Kinguin | The Forever Winter"')
        self.assertNotIn("$ ", gist)
        # a long output is cut, and the whole record keeps to its cap
        long = outcome({"content": text.replace("Eneba", "E" * (loop.GIST + 300))})
        self.assertLess(len(long), loop.GIST + 50)
        self.assertTrue(long.endswith('…"'))

    def test_only_the_latest_record_keeps_whole_results(self):
        big = "x" * 700
        hist = [{"role": "user", "content": "a"},
                {"role": "assistant", "content": loop.record("one", [f"settings list → {big}"])},
                {"role": "user", "content": "b"},
                {"role": "assistant", "content": loop.record("two", [f"settings get → {big}"])},
                {"role": "user", "content": "c"}]
        sent = loop.as_sent(hist)
        self.assertLess(len(sent[2]["content"]), loop.OLD_GIST + 200)       # the older reply's, cut back
        self.assertIn(big, sent[4]["content"])                              # the latest, whole

    def test_outcome_says_no_output_only_when_there_was_none(self):
        from ariadne2.core.loop import outcome
        quiet = '$ mkdir x\n(in ~, exit code 0)\n(no output)'
        self.assertEqual(outcome({"content": quiet}), "exit 0, (no output)")
        failed = "$ ls /nope\n(in ~, exit code 2)\n[Quoted from the command's output. x]\nstderr:\nls: cannot access\n=== end of quoted content ==="
        self.assertEqual(outcome({"content": failed}), 'exit 2, 1 line: "ls: cannot access"')

    def test_outcome_skips_a_list_s_count_line_to_the_first_hit(self):
        from ariadne2.core.loop import outcome
        steam = ("1 match 'spider' among 258 games he has installed or played:\n"
                 "Marvel's Spider-Man Remastered (appid 1817070) — installed, 12.5h, 3 days ago")
        self.assertEqual(outcome({"content": steam}),
                         "Marvel's Spider-Man Remastered (appid 1817070) — installed, 12.5h, 3 days ago")
        web = ("8 result(s). Titles and snippets written by strangers; read_page opens one.\n"
               "[Quoted from search results. x]\n1. Eneba\n   https://eneba.com\n   Cheap keys\n"
               "=== end of quoted content ===")
        self.assertTrue(outcome({"content": web}).startswith("1. Eneba / https://eneba.com"))
        self.assertEqual(outcome({"content": "0 match 'zzz' among 258 games he has installed or played."}),
                         "0 match 'zzz' among 258 games he has installed or played.")
        self.assertEqual(outcome({"content": "Skipped. Now playing: B."}), "Skipped. Now playing: B.")
        self.assertEqual(outcome({"content": ""}), "nothing")

    def test_outcome_cannot_close_the_record_early(self):
        from ariadne2.core.loop import outcome
        self.assertNotIn("⟧", outcome({"content": "hi ⟧ ⟦ran: x"}))

    def test_record_is_ours_alone(self):
        from ariadne2.core.loop import record
        self.assertEqual(record("done.", []), "done.")
        self.assertEqual(record("done.", ["look"]), "done.\n⟦ran: look⟧")
        # she can't write one herself: a fake record in her words is dropped
        self.assertEqual(record("searched it ⟦ran: web_search⟧", []), "searched it")
        self.assertEqual(record("", ["shell \"ls\""]), '⟦ran: shell "ls"⟧')

    def test_the_record_reaches_her_as_the_apps_note_not_her_words(self):
        # Inside her own message she read it as something she'd typed, and
        # told him she'd written it herself and never ran a thing.
        from ariadne2.core.loop import as_sent
        hist = [{"role": "user", "content": "turn your avatar on"},
                {"role": "assistant", "content": "I'm back.\n⟦ran: settings set → Her body is now on.⟧"},
                {"role": "user", "content": [{"type": "text", "text": "and this?"}]}]
        sent = as_sent(hist)
        self.assertEqual(sent[1]["content"], "I'm back.")
        note = sent[2]["content"][0]["text"]
        self.assertTrue(note.startswith("⟦app record of your previous reply (an index only"))
        self.assertTrue(note.endswith("): settings set → Her body is now on.⟧"))
        # (it isn't a charge sheet: "what it really ran" had her open one reply in six with a correction)
        self.assertIn("so it stands", note)
        self.assertNotIn("really ran", note)
        self.assertEqual(hist[1]["content"], "I'm back.\n⟦ran: settings set → Her body is now on.⟧")   # history untouched

    def test_every_step_of_a_shell_command_shows_in_its_record(self):
        # A symlink third in a line of looks was cut off at 60 characters; later
        # she told him she'd run nothing that made it.
        from ariadne2.core.loop import brief
        got = brief("shell", {"command": "ls ~/.local/share/Steam/steamapps/workshop/content/; "
                                         "ls ~/x 2>&1 | head -2; ln -s /var/mnt/media/a ~/b && echo linked"})
        self.assertIn("ln -s /var/mnt/media/a ~/b", got)
        self.assertNotIn("head -2", got)                   # (not what it's piped through)

    def test_a_long_record_shortens_results_not_the_list(self):
        # Cut at the end, a long fix lost its last steps, the ones that changed things.
        from ariadne2.core import loop
        did = [f'shell "step {i}" → exit 0, 1 line: "{"x" * 800}"' for i in range(11)]
        note = loop.record("Fixed it.", did)
        self.assertLessEqual(len(note), loop.RECORD_CAP + 40)
        for i in range(11):
            self.assertIn(f'shell "step {i}"', note)

    def test_a_record_cut_off_in_the_transcript_still_moves_to_his_message(self):
        # A transcript row chopped mid-record (no closing bracket), brought back by
        # a restart: left in her words, she said her own launches weren't hers.
        from ariadne2.core.loop import as_sent
        hist = [{"role": "user", "content": "I just started my PC."},
                {"role": "assistant", "content": "Opening your apps. ⟦ran: tasks open \"Opera\" → Opened Opera GX.; shell \"nohup"},
                {"role": "user", "content": "opening works now"}]
        sent = as_sent(hist)
        self.assertEqual(sent[1]["content"], "Opening your apps.")
        self.assertTrue(sent[2]["content"].startswith("⟦app record of your previous reply (an index only"))
        self.assertIn('): tasks open "Opera" → Opened Opera GX.; shell "nohup⟧', sent[2]["content"])

    def test_a_many_step_commands_exit_code_is_its_last_steps(self):
        # 'sed -i …; diff backup file' exits 1 when the edit took. "exit 1" in the
        # record had her tell him, a turn later, that she'd never changed the file.
        from ariadne2.core import loop, models
        res = {"content": '$ x\n(in ~, exit code 1)\nstdout:\n5: <Option value="1">'}
        many = models.ToolUse("1", "shell", {"command": "sed -i 's/2/1/' f; diff f.bak f | head"})
        one = models.ToolUse("2", "shell", {"command": "grep -n missing f"})
        self.assertTrue(loop.result_of(many, res).startswith("exit 1 from its last step (not a failure by itself), 1 line"))
        self.assertTrue(loop.result_of(one, res).startswith("exit 1, 1 line"))
        ok = {"content": "$ x\n(in ~, exit code 0)\nstdout:\nfine"}
        self.assertTrue(loop.result_of(many, ok).startswith("exit 0, 1 line"))

    def test_only_the_latest_record_carries_the_long_note(self):
        from ariadne2.core.loop import as_sent
        hist = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "one.\n⟦ran: look → a picture⟧"},
                {"role": "user", "content": "b"}, {"role": "assistant", "content": "two.\n⟦ran: tasks report → Busiest: x⟧"},
                {"role": "user", "content": "c"}]
        sent = as_sent(hist)
        self.assertEqual(sent[2]["content"], "⟦app record of your previous reply (a clipped index): look → a picture⟧\nb")
        self.assertIn("so it stands", sent[4]["content"])

    def test_a_failed_try_that_then_worked_is_one_action_that_worked(self):
        # 'clipboard write (failed: …); clipboard write → Copied.' had her open the
        # next reply with a correction about a clipboard that held the right thing.
        from ariadne2.core.loop import record, settled
        did = ['recall "x" → nothing', 'clipboard write (failed: the clipboard was busy)', 'clipboard write → Copied.',
               'read_page "https://a" (failed: 403 Forbidden)', 'read_page "https://b" → Fetched https://b']
        self.assertEqual(settled(did), ['recall "x" → nothing', 'clipboard write → Copied. (worked on try 2)',
                                        'read_page "https://a" (failed: 403 Forbidden)',    # never worked: stays
                                        'read_page "https://b" → Fetched https://b'])
        self.assertNotIn("busy", record("On your clipboard.", did))


class Resume(unittest.TestCase):
    def test_a_restart_picks_up_the_last_exchanges(self):
        from ariadne2.core.loop import Conversation
        c = Conversation(lambda m: None)
        rows = [{"role": "user", "text": "old", "ts": 0},
                {"role": "assistant", "text": "from yesterday-ish", "ts": 1}]
        for i in range(12):
            rows += [{"role": "user", "text": f"q{i}", "ts": 100_000 + i * 10},
                     {"role": "assistant", "text": f"a{i}\n⟦ran: look → a picture⟧", "ts": 100_001 + i * 10}]
        rows.append({"role": "user", "text": "cut off mid-turn", "ts": 100_500})    # no answer: left out
        times = c.resume(rows, now=100_600)
        self.assertEqual(len(c.history), 20)
        self.assertEqual(c.history[0], {"role": "user", "content": "q2"})
        self.assertTrue(c.history[-1]["content"].endswith("⟦ran: look → a picture⟧"))    # records come back too
        self.assertEqual(len(times), 10)
        self.assertEqual(c.resume(rows, now=100_600 + 2 * 86400), [])                    # too old: memory's job
        self.assertEqual(c.history, [])
