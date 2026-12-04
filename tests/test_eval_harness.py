"""
Offline tests for the evaluation harness. A fake model stands in for every API call,
and the whole pipeline runs end to end on the fixture library: build a question set,
retrieve, judge relevance, answer, grade, seal the held-out split, report.

    python -m pytest tests/test_eval_harness.py -q
"""
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "library"
os.environ.setdefault("ANTHROPIC_API_KEY", "offline-test-placeholder")
os.environ.setdefault("CHROMA_PATH", tempfile.mkdtemp(prefix="ra-eval-test-"))
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import chat  # noqa: E402
import config  # noqa: E402
import embedder  # noqa: E402
import pipeline  # noqa: E402
import query_rewriter  # noqa: E402
from eval.harness import __main__ as cli  # noqa: E402
from eval.harness import baseline_v1, build, llm, prompts, score, stats  # noqa: E402
from eval.harness import suite as suite_mod  # noqa: E402

SUITE_CFG = {
    "seed": 7,
    "audience": {"library": "notes about brewing coffee", "user": "a home barista"},
    "models": {"generator": "claude-opus-5-5", "auditor": "claude-opus-5-5", "judge": "claude-opus-5-5",
               "qrels": "claude-haiku-5-5"},
    "strata": {"notes": {"n": 6}},
    "unanswerable": {"absent_detail": {"n": 1}, "false_premise": {"n": 1}},
    "oversample": 1,  # 12 fixture documents: leave some for the unanswerable strata
    "test_fraction": 0.5,
    "reps": {"dev": 2, "test": 2},
    "pool_depth": 5,
    "prereg": {"reps": 2, "confirmatory": [{"name": "H1", "claim": "shipped beats vector on support_full"}]},
}


class FakeModel:
    """Deterministic stand-in for the Messages API. It routes on the output schema, and it
    'answers' by repeating the excerpts it was given, so an answer is correct exactly when
    retrieval found the passage."""

    def __init__(self):
        self.calls = []
        self.messages = self
        self.serve_as = None

    def create(self, **kw):
        self.calls.append(kw)
        user = kw["messages"][-1]["content"]
        schema = (kw.get("output_config") or {}).get("format", {}).get("schema")
        text = json.dumps(self._structured(schema, user)) if schema else self._free(kw["system"], user)
        return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""),
                                        SimpleNamespace(type="text", text=text)],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                                                     cache_read_input_tokens=0, cache_creation_input_tokens=0),
                               model=self.serve_as or kw["model"], stop_reason="end_turn")

    def _free(self, system, user):
        if system == baseline_v1.SYSTEM:
            q = user.rsplit("Current question: ", 1)[-1]
            return json.dumps({"standalone": q, "variations": [q + " explained"]})
        if system == prompts.CLOSED_BOOK_SYSTEM:
            return "I don't have anything on that."
        m = re.match(r"Context excerpts:\n\n(.*)\n\n---\n\nQuestion: ", user, re.S)
        return (m.group(1) + " [1]") if m else "ok"

    def _structured(self, schema, user):
        req = set(schema["required"])
        if "reference_answer" in req:
            focus = re.search(r'<passage id="([^"]+)"[^>]*focus="true">\n(.*?)\n</passage>', user, re.S)
            title = re.search(r'title="([^"]*)"', user).group(1)
            fact = focus.group(2).strip().splitlines()[-1][:90]
            return {"skip": False, "skip_reason": "", "question": f"What should I know about {title.lower()}?",
                    "reference_answer": fact, "key_facts": [fact],
                    "evidence": [{"chunk_id": focus.group(1), "quote": fact}],
                    "question_type": "lookup", "difficulty": "plain", "why_hard": "Paraphrased title only."}
        if "translations" in req:
            q = user.rsplit("Current question: ", 1)[-1]
            return {"standalone": q, "variations": [q + " explained"],
                    "translations": [{"language": "Russian", "query": "кофе " + q}]}
        if "invented_terms" in req:
            return {"skip": False, "skip_reason": "", "question": "What did Zorblatt Quexley conclude about tamping?",
                    "invented_terms": ["Zorblatt Quexley"], "absent_fact": "No such person appears.", "note": "Invented name."}
        if "absent_fact" in req:
            return {"skip": False, "skip_reason": "", "question": "What altitude were the beans grown at?",
                    "absent_fact": "No altitude is given.", "note": "Plausible but absent detail."}
        if "action" in req:
            return {"action": "keep", "what_changed": "", "question": "", "reference_answer": "", "key_facts": [],
                    "evidence": []}
        if "flags" in req:
            flags = schema["properties"]["flags"]["required"]
            return {"flags": {f: {"flagged": False, "reason": ""} for f in flags}, "overall": "ok"}
        if "supported" in req:
            facts = re.search(r"<facts>\n(.*?)\n</facts>", user, re.S).group(1).splitlines()
            passage = re.search(r"<passage[^>]*>\n(.*)\n</passage>", user, re.S).group(1)
            return {"supported": [i for i, f in enumerate(facts, 1) if f.split(". ", 1)[1] in passage]}
        if "answers" in req:
            return {"answers": False, "quote": ""}
        if "facts" in req:
            facts = re.search(r"<key_facts>\n(.*?)\n</key_facts>", user, re.S).group(1).splitlines()
            answer = re.search(r"<answer>\n(.*)\n</answer>", user, re.S).group(1)
            return {"facts": [{"fact": i, "verdict": "present" if f.split(". ", 1)[1] in answer else "absent",
                               "quote": ""} for i, f in enumerate(facts, 1)]}
        if "response" in req:
            return {"response": "declined" if "I don't have" in user else "answered", "quote": ""}
        if "claims" in req:
            return {"claims": [{"claim": "one claim", "cited": [1], "support": "cited"}]}
        raise AssertionError(f"fake model has no route for schema {sorted(req)}")


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    pipeline.run_all(FIXTURES)
    embedder.build_keyword_index()
    root = tmp_path_factory.mktemp("suites")
    (root / "t").mkdir()
    (root / "t" / "suite.json").write_text(json.dumps(SUITE_CFG))
    old, suite_mod.SUITES = suite_mod.SUITES, root
    fake = FakeModel()
    client = llm.MeteredClient(fake, llm.Ledger(root / "t" / "spend.jsonl", 50.0))
    saved = query_rewriter._client
    yield SimpleNamespace(root=root / "t", fake=fake, client=client,
                          run=lambda *argv: cli.main(["t", *argv], client=client))
    suite_mod.SUITES, query_rewriter._client = old, saved


def test_end_to_end(env, capsys):
    run = env.run
    run("snapshot")
    run("sample")
    run("generate")
    run("audit")
    run("finalize")
    run("repair")
    run("stats")
    s = suite_mod.Suite("t")
    cases = s.cases()
    assert len(cases) == 8
    assert sum(c["split"] == "test" for c in cases) == 3
    assert sum(c["kind"] == "unanswerable" for c in cases) == 2
    assert all(c["gold_passage_ids"] for c in cases if c["kind"] == "answerable")

    # the held-out split is locked until sealed
    with pytest.raises(SystemExit, match="sealed until"):
        run("retrieve", "shipped", "--split", "test")

    run("retrieve", "shipped", "baseline_v1", "top8", "vector", "bm25", "no_translation", "shipped_no_rewrite",
        "--split", "dev")
    rows = suite_mod.read_jsonl(env.root / "runs" / "shipped" / "dev" / "retrieval.jsonl")
    assert rows[0]["queries"]["translations"] and rows[0]["queries"]["translations"][0] in rows[0]["queries"]["keyword"]
    old = suite_mod.read_jsonl(env.root / "runs" / "baseline_v1" / "dev" / "retrieval.jsonl")
    assert isinstance(old[0]["queries"], list) and len(old[0]["passages"]) <= 8
    run("pool")
    run("qrels", "--split", "dev")
    run("qrels-validate")
    run("confirm-unanswerable")
    run("answer", "shipped", "oracle", "closed_book", "--split", "dev")
    for v in ("shipped", "oracle", "closed_book"):
        run("judge", v, "--split", "dev", "--judges", "facts,abstain,grounded")
    run("selftest", "--n", "3")
    run("consistency", "shipped", "--split", "dev")
    run("calib-export", "shipped")
    items = json.loads((env.root / "work" / "calibration_items.json").read_text())
    assert items and "judge" not in json.dumps(items)  # the person labelling never sees the judge's verdict
    labels = [{"item": i["item"], "facts": ["present"] * len(i["key_facts"]), "response": "answered"} for i in items]
    (env.root / "labels.json").write_text(json.dumps(labels))
    run("calib-score", str(env.root / "labels.json"))

    run("seal")
    with pytest.raises(SystemExit, match="already sealed"):
        run("seal")
    with pytest.raises(SystemExit, match="sealed"):
        run("finalize")
    run("retrieve", "shipped", "vector", "--split", "test")
    run("qrels", "--split", "test")
    run("answer", "shipped", "--split", "test")
    run("judge", "shipped", "--split", "test")
    capsys.readouterr()
    run("report", "--split", "dev")
    run("report", "--split", "test")
    out = capsys.readouterr().out
    for needle in ("## Retrieval", "## Answers", "## Pre-registration", "Confirmatory comparisons",
                   "Closed book", "What happened on each answerable question", "API spend recorded"):
        assert needle in out, needle
    assert len(suite_mod.read_jsonl(env.root / "test_runs.jsonl")) >= 4

    # oracle passages always hold the fact, closed book never does (the fake declines)
    dev_ans = [c["id"] for c in s.cases("dev") if c["kind"] == "answerable"]
    assert score.per_case(score.answer_scores(s, "oracle", "dev"), "correct", dev_ans)[1] == [1.0] * len(dev_ans)
    assert set(score.per_case(score.answer_scores(s, "closed_book", "dev"), "correct", dev_ans)[1]) == {0.0}
    # two runs per question, both on disk, no errors
    assert len(suite_mod.read_jsonl(env.root / "runs" / "shipped" / "dev" / "answers.jsonl")) == 2 * len(s.cases("dev"))
    assert not (env.root / "runs" / "shipped" / "dev" / "errors.jsonl").exists()


def test_retrieval_lab_replays_the_shipped_pipeline(env, capsys):
    from eval.harness import lab
    s = suite_mod.Suite("t")
    lab.deep(s, depth=30)
    lab.diagnose(s)
    lab.sim(s)
    out = capsys.readouterr().out
    done, total = out.split("replay check: ")[1].split(" shipped")[0].split(" of ")
    assert int(total) > 0 and done == total  # the offline replay is the app's fusion, exactly


class _FakeEncoder:
    """Hashed bag of words: enough for the lab's plumbing to be exercised without a model download."""

    def encode(self, texts, **kw):
        import numpy as np
        out = np.zeros((len(texts), 64), dtype="float32")
        for i, t in enumerate(texts):
            for w in re.findall(r"\w+", t.lower()):
                out[i, hash(w) % 64] += 1.0
            out[i] /= max(np.linalg.norm(out[i]), 1e-9)
        return out

    def predict(self, pairs, **kw):
        return [len(set(q.lower().split()) & set(t.lower().split())) for q, t in pairs]


def test_multilingual_lab_runs_end_to_end(env, capsys, monkeypatch):
    from eval.harness import lab_ml
    monkeypatch.setattr(lab_ml, "_encoder", lambda: (_FakeEncoder(), "cpu"))
    monkeypatch.setattr(lab_ml, "_reranker", lambda: _FakeEncoder())
    s = suite_mod.Suite("t")
    # the lab predates the app's plan cache: give it the old shipped runs' file names
    lab_ml.dump(s)
    lab_ml.census(s)
    lab_ml.kw_build(s)
    lab_ml.embed(s, chunk=8)
    lab_ml.embed(s, chunk=8)  # a second call resumes and has nothing to do
    lab_ml.rewrite2(s, env.client)
    lab_ml.deep2(s, depth=10)
    lab_ml.rerank(s)
    lab_ml.sim2(s)
    out = capsys.readouterr().out
    assert "embeddings complete" in out and "top settings at n=8" in out and "reranker over the top" in out
    lab = lab_ml.Lab2(s)
    key = next(iter(lab.rw))
    assert lab.rw[key]["t"] and lab.rank(key, n=5) and lab.rank(key, n=5, rerank=True)
    # the keyword index matches Cyrillic and Chinese, which the app's tokenizer drops
    assert lab_ml.kw_tokens("курс евро 中标金额 the rate") == ["курс", "евро", "中标", "标金", "金额", "rate"]

    # adopt: the lab's vectors become the app's index for that model, beside the built-in one
    monkeypatch.setattr(config, "EMBED_MODEL", lab_ml.EMBED_MODEL)
    monkeypatch.setattr(embedder, "_model", _FakeEncoder())
    monkeypatch.setattr(embedder, "KEYWORD_INDEX_PATH", env.root / "kw_new_model.sqlite")
    monkeypatch.setattr(embedder, "_get_collection", getattr(embedder._get_collection, "__wrapped__", embedder._get_collection))
    assert embedder.collection_name().endswith("__bge-m3")
    lab_ml.adopt(s)
    assert embedder._get_collection().count() == lab_ml._db(s).execute("select count(*) from p").fetchone()[0]
    hits = embedder.search_multi(["grind size"], keyword_queries=["grind size"], n_results=5)
    assert hits and all(h["text"] for h in hits)
    assert baseline_v1._collection().count() == embedder._get_collection().count()  # the old index is untouched
    lab_ml.verify(s, env.client, n_answers=3)
    out = capsys.readouterr().out
    assert "all passages shown" in out and "answers correct:" in out


def test_text_repair():
    import textfix
    ru, zh = "Центральный банк России установил курс евро.", "中标金额为人民币 1,234,500 元"
    assert textfix.repair_info(ru.encode("utf-8").decode("latin-1")) == (ru, "utf8")
    assert textfix.repair_info(zh.encode("utf-8").decode("latin-1")) == (zh, "utf8")
    assert textfix.repair_info(ru.encode("cp1251").decode("latin-1")) == (ru, "cp1251")
    for clean in (ru, zh, "L'été dernier à Orléans, le café était déjà très cher.", "plain", ""):
        assert textfix.repair_info(clean) == (clean, "")
    assert [textfix.script_of(t) for t in (ru, zh, "plain text")] == ["cyrillic", "cjk", "latin"]


def test_changing_a_sealed_question_blocks_the_test_split(env):
    path = env.root / "cases.jsonl"
    original = path.read_text()
    try:
        rows = suite_mod.read_jsonl(path)
        next(r for r in rows if r["split"] == "test")["question"] += " (edited)"
        suite_mod.write_jsonl(path, rows)
        with pytest.raises(SystemExit, match="differ from the sealed set"):
            env.run("report", "--split", "test")
    finally:
        path.write_text(original)


def test_eval_sends_the_same_request_as_the_app(env, monkeypatch):
    """The answer the eval grades must come from the request `chat.ask` would send."""
    s = suite_mod.Suite("t")
    case = next(c for c in s.cases("dev") if c["kind"] == "answerable")
    row = next(r for r in suite_mod.read_jsonl(env.root / "runs" / "shipped" / "dev" / "retrieval.jsonl")
               if r["id"] == case["id"] and r["rep"] == 0)
    trace = json.loads((env.root / "runs" / "shipped" / "dev" / "traces" / f"{case['id']}_rep0.json").read_text())

    app_fake = FakeModel()
    monkeypatch.setattr(chat.anthropic, "Anthropic", lambda **kw: app_fake)
    monkeypatch.setattr(chat.query_rewriter, "plan", lambda q, history=None: row["queries"])
    chat.ask(case["question"])
    sent = app_fake.calls[-1]
    assert sent["system"] == trace[0]["content"] == chat._SYSTEM
    # chat.ask appends the reply to the same list afterwards, so read the user turn by role
    assert [m for m in sent["messages"] if m["role"] == "user"][-1]["content"] == trace[1]["content"]
    eval_call = next(k for k in env.fake.calls if k.get("system") == chat._SYSTEM
                     and k["messages"][-1]["content"] == trace[1]["content"])
    for key in ("model", "max_tokens", "system", "output_config"):
        assert eval_call.get(key) == sent.get(key), key
    assert set(eval_call) == set(sent)


def test_spend_cap_stops_before_the_call(tmp_path):
    fake = FakeModel()
    client = llm.MeteredClient(fake, llm.Ledger(tmp_path / "spend.jsonl", 0.01))
    kw = dict(model="claude-opus-5-5", max_tokens=10, system="s", messages=[{"role": "user", "content": "u"}])
    client.stage("x").messages.create(**kw)       # $0.006: under the cap, goes through
    client.stage("x").messages.create(**kw)       # now over
    with pytest.raises(llm.BudgetExceeded):
        client.stage("x").messages.create(**kw)
    assert len(fake.calls) == 2
    assert math.isclose(llm.Ledger(tmp_path / "spend.jsonl", 1).total(), 0.012)


def test_a_substituted_model_is_an_error_not_a_score(tmp_path):
    fake = FakeModel()
    fake.serve_as = "claude-opus-5"
    client = llm.MeteredClient(fake, llm.Ledger(tmp_path / "spend.jsonl", 1.0))
    with pytest.raises(llm.HarnessError) as e:
        client.stage("x").messages.create(model="claude-opus-5-5", max_tokens=10, system="s",
                                          messages=[{"role": "user", "content": "u"}])
    assert e.value.failure_class == "served_model_mismatch"
    assert llm.served_model_ok("claude-opus-5-5", "claude-opus-5-5-20260901")


def test_statistics():
    assert stats.mcnemar_exact(4, 0) == 0.125          # the original eval's 9 -> 13 of 13
    lo, hi = stats.wilson(13, 13)
    assert 0.76 < lo < 0.78 and hi > 0.999
    assert stats.pass_all_k([[1, 1, 1], [1, 0, 1]]) == 0.5
    d = stats.paired_diff([1, 1, 1, 1, 0, 0, 0, 0] * 5, [0] * 40)
    assert d["diff"] == 0.5 and d["p"] < 0.001 and d["better"] == 20
    same = stats.paired_diff([1, 0] * 20, [0, 1] * 20)
    assert same["diff"] == 0 and same["p"] > 0.9
    assert stats.cohen_kappa([(True, True), (False, False)] * 5) == 1.0
    assert abs(stats.noise_floor(72) - 0.1155) < 0.001


def test_outcome_buckets():
    assert score.outcome({"support_full": 1.0}, {"correct": 1.0, "response": "answered"}) == "found_and_answered"
    assert score.outcome({"support_full": 0.0}, {"correct": 0.0, "response": "gap_flagged"}) == "missed_and_said_so"
    assert score.outcome({"support_full": 0.0}, {"correct": 0.0, "response": "answered"}) == "missed_and_answered_anyway"
    assert score.outcome({"support_full": 1.0}, {"correct": 0.0, "response": "answered"}) == "found_not_answered"
