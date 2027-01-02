import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import run


def config():
    return tomllib.loads((run.ROOT / "pilot.toml").read_text(encoding="utf-8-sig"))


class Contracts(unittest.TestCase):
    def test_no_labels_cross_provider_boundary(self):
        question = SimpleNamespace(qid="q1", text="what?", gold="secret", qtype="temporal")
        unit = SimpleNamespace(key="u1", docs=[SimpleNamespace(content="hello", date="today")])
        raw = run.inputs(SimpleNamespace(search_query=lambda q: q.text), unit, [question])
        self.assertEqual(
            raw,
            {
                "key": "u1",
                "docs": [{"text": "hello", "date": "today"}],
                "queries": [{"id": "q1", "query": "what?"}],
            },
        )

    def test_temporal_guidance(self):
        hit = dict(type="claim", occurredAt=None, content="former plan")
        self.assertEqual(run.prompt([hit]), "claim |  | former plan")
        chunk_hit = dict(
            type="chunk",
            occurredAt=None,
            content="raw dialogue",
            metadata=dict(sessionDateISO="2024-03-15T00:00:00Z"),
        )
        self.assertEqual(
            run.prompt([chunk_hit]), "chunk | sessionDate=2024-03-15T00:00:00Z | raw dialogue"
        )
        hit["temporal"] = dict(status="expired", forgetAfter=None)
        self.assertIn("Do not assume", run.prompt([hit]))

    def test_reader_retry(self):
        from unittest.mock import Mock

        q = SimpleNamespace(qid="q", text="?")
        bench = SimpleNamespace(
            search_query=lambda q: q.text, answer_request=lambda *_: dict(messages=[], params={})
        )
        with tempfile.TemporaryDirectory() as d, patch("run.requests.post") as post:
            root = Path(d)
            run.save(root / "hits/0.json", dict(id="q", query="?", results=[]))
            responses = []
            for reason in ("length", "stop"):
                resp = Mock()
                resp.json.return_value = dict(
                    choices=[dict(message={"content": "answer"}, finish_reason=reason)]
                )
                responses.append(resp)
            post.side_effect = responses
            run.evaluate("answer", root, config(), bench, [q], "test")
            self.assertEqual(
                [r.kwargs["json"]["max_tokens"] for r in post.call_args_list], [16384, 32768]
            )
            self.assertEqual(len(run.read(root / "answers/0.json")["truncated"]), 1)
            run.evaluate("answer", root, config(), bench, [q], "test")
            self.assertEqual(post.call_count, 2)
            with self.assertRaises(run.ReaderLimit):
                self.raise_limit(root, post)

    def raise_limit(self, root, post):
        post.side_effect = None
        post.return_value.json.return_value = dict(
            choices=[dict(message={"content": "partial"}, finish_reason="length")]
        )
        run.chat(root, "reader", "other", [], {"max_tokens": 32768}, "test")

    def test_beam_views(self):
        detail = dict(
            nuggets=[dict(score=1), dict(score=0.5)],
            official_result=dict(llm_judge_score=0.75, precision=0, recall=0, f1=0),
        )
        rows = [
            dict(qid="100K-02-abstention-1", qtype="abstention", score=1),
            dict(qid="event", qtype="event_ordering", score=0.2, detail=detail),
        ]
        view = run.rel.adjusted(
            SimpleNamespace(
                aggregate=lambda rows: dict(
                    by_ability=dict(event_ordering=dict(score=rows[0]["score"]))
                )
            ),
            rows,
        )
        self.assertEqual(view["summary"]["by_ability"]["event_ordering"]["score"], 0.75)
        self.assertEqual(
            view["summary"]["by_ability"]["event_ordering"]["metric"], "mean_saved_rubric_coverage"
        )
        self.assertEqual(rows[1]["score"], 0.2)
        self.assertEqual(view["questions"], 1)
        self.assertEqual(view["excluded"], ["100K-02-abstention-1"])
        detail["nuggets"] = []
        with self.assertRaises(RuntimeError):
            run.rel.adjusted(SimpleNamespace(), rows)

    def test_auto_excludes_faulty_beam_rubrics(self):
        fake_beam = object.__new__(run.Beam)
        fake_locomo = object.__new__(run.LoCoMo)
        sample = [
            SimpleNamespace(qid="100K-02-abstention-1"),
            SimpleNamespace(qid="100K-02-abstention-2"),
            SimpleNamespace(qid="100K-17-temporal_reasoning-2"),
        ]
        self.assertEqual(
            [q.qid for q in run.filter_beam_questions(fake_beam, sample)],
            ["100K-02-abstention-2"],
        )
        self.assertEqual(
            [q.qid for q in run.filter_beam_questions(fake_locomo, sample)],
            [q.qid for q in sample],
        )

    def test_invalid_config(self):
        cfg = config()
        run.validate(cfg)
        cfg["reader"]["max_tokens"] = 0
        with self.assertRaises(RuntimeError):
            run.validate(cfg)
        cfg = config()
        cfg["retrieval"]["include_expired"] = "false"
        with self.assertRaises(RuntimeError):
            run.validate(cfg)

    def test_request_cache_and_limits(self):
        with tempfile.TemporaryDirectory() as d, patch("run.requests.post") as post:
            raw = dict(
                model="actual", choices=[dict(message={"content": "hi"}, finish_reason="stop")]
            )
            post.return_value.json.return_value = raw

            def request(limit):
                return run.chat(Path(d), "reader", "asked", [], {"max_tokens": limit}, "test-only")

            self.assertEqual(request(10).served_model, "actual")
            request(10)
            self.assertEqual(post.call_count, 1)
            raw["choices"][0]["finish_reason"] = "length"
            with self.assertRaises(RuntimeError):
                request(11)
            with self.assertRaises(RuntimeError):
                request(11)
            self.assertEqual(post.call_count, 2)
            for p in Path(d).rglob("*.json"):
                self.assertNotIn("test-only", p.read_text())

    def test_replay_rejects_wrong_input_and_changed_reader(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = dict(inputs="a", evaluation="b", endpoint=run.API, config=config())
            run.save(root / "manifest.json", manifest)
            manifest["config"]["reader"]["model"] = "new"
            with self.assertRaisesRegex(RuntimeError, "Reader changed"):
                run.inherit(root / "new", root, manifest, "answers", [])
            manifest["inputs"] = "changed"
            with self.assertRaisesRegex(RuntimeError, "Replay mismatch"):
                run.inherit(root / "new", root, manifest, "hits", [])


if __name__ == "__main__":
    unittest.main()
