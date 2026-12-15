# core/backend/tests/test_llm_grader_gateway.py
from services.grading.llm_grader import LlmGrader


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _FakeChat:
    def __init__(self, store):
        self._store = store

    def create(self, **kwargs):
        self._store.update(kwargs)
        return _Resp(
            '{"points_awarded": 8, "confidence": 0.9, "rationale": "gut",'
            ' "matched_aspects": ["a"], "missing_aspects": []}'
        )


class _FakeOpenAI:
    def __init__(self, store):
        self.chat = type("C", (), {"completions": _FakeChat(store)})()


def test_gateway_grading_sends_cache_control(monkeypatch):
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw:4000")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")  # ensure no legacy demo-stub path
    captured: dict = {}

    import services.llm_gateway as gw

    # Fix 3: patch gateway_enabled before construction so self._gateway is set correctly.
    monkeypatch.setattr(gw, "gateway_enabled", lambda: True)
    monkeypatch.setattr(gw, "make_openai_client", lambda: _FakeOpenAI(captured))

    grader = LlmGrader(model="examcraft/grading")
    outcome = grader.grade(
        question_text="Was ist `x`?",
        correct_answer="x ist ...",
        given_answer="x ist ...",
        points_max=10,
    )

    assert outcome.points_awarded == 8
    assert captured["model"] == "examcraft/grading"
    # System block carries cache_control
    sys_part = captured["messages"][0]["content"][0]
    assert sys_part["cache_control"] == {"type": "ephemeral"}
    # First user (question) block carries cache_control, student block does not
    user_parts = captured["messages"][1]["content"]
    assert user_parts[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in user_parts[1]


def test_gateway_default_model_is_grading_alias(monkeypatch):
    """Fix 1: no model arg -> gateway default is the logical grading alias, not a raw model ID."""
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw:4000")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    captured: dict = {}

    import services.llm_gateway as gw

    monkeypatch.setattr(gw, "gateway_enabled", lambda: True)
    monkeypatch.setattr(gw, "make_openai_client", lambda: _FakeOpenAI(captured))

    # No model= argument — this is the production default (Institution.llm_model_for_grading = NULL)
    grader = LlmGrader()
    outcome = grader.grade(
        question_text="Was ist `y`?",
        correct_answer="y ist ...",
        given_answer="y ist ...",
        points_max=5,
    )

    assert outcome.points_awarded == 5  # Fake returns 8, clamped to points_max=5
    assert captured["model"] == "examcraft/grading"
    # Timeout must be set (Fix 2)
    assert captured.get("timeout") is not None


# --- EXAMCRAFT-330: Fehlerursache sichtbar, Retry bei Abbruch/ungültigem JSON ---

_GOOD = (
    '{"points_awarded": 7, "confidence": 0.8, "rationale": "ok",'
    ' "matched_aspects": [], "missing_aspects": []}'
)


class _SeqChat:
    def __init__(self, replies, calls):
        self._replies = list(replies)
        self._calls = calls

    def create(self, **kwargs):
        self._calls.append(kwargs)
        content, finish = self._replies.pop(0)
        resp = _Resp(content)
        resp.choices[0].finish_reason = finish
        return resp


def _grader(monkeypatch, replies):
    import services.llm_gateway as gw

    calls: list = []
    client = type("O", (), {})()
    client.chat = type("C", (), {"completions": _SeqChat(replies, calls)})()
    monkeypatch.setattr(gw, "gateway_enabled", lambda: True)
    monkeypatch.setattr(gw, "make_openai_client", lambda: client)
    return LlmGrader(), calls


def _grade(grader):
    return grader.grade(
        question_text="Q", correct_answer="A", given_answer="geheim", points_max=10
    )


def test_truncated_json_is_retried_with_higher_limit(monkeypatch):
    grader, calls = _grader(
        monkeypatch, [('{"points_awarded": 7, "confid', "length"), (_GOOD, "stop")]
    )
    outcome = _grade(grader)
    assert outcome.points_awarded == 7 and not outcome.llm_failed
    assert len(calls) == 2
    assert calls[1]["max_tokens"] == 2 * calls[0]["max_tokens"]


def test_empty_answer_retry_success(monkeypatch):
    grader, calls = _grader(monkeypatch, [("", "stop"), (_GOOD, "stop")])
    assert not _grade(grader).llm_failed
    assert len(calls) == 2


def test_persistent_truncation_names_cause_without_raw_text(monkeypatch):
    grader, calls = _grader(
        monkeypatch,
        [('{"points_awarded": 7, geheim', "length")] * 2,
    )
    outcome = _grade(grader)
    assert outcome.llm_failed and outcome.points_awarded == 0
    assert "abgeschnitten" in outcome.rationale
    assert "wiederholen" in outcome.rationale
    assert "geheim" not in outcome.rationale
    assert len(calls) == 2


def test_schema_violation_names_fields_not_values(monkeypatch):
    bad = '{"points_awarded": -1, "confidence": 0.5, "rationale": "geheim"}'
    grader, calls = _grader(monkeypatch, [(bad, "stop")] * 2)
    outcome = _grade(grader)
    assert outcome.llm_failed
    assert "Schema" in outcome.rationale
    assert "geheim" not in outcome.rationale
    assert len(calls) == 1  # not a size problem: no retry


def test_grade_failure_rationale_is_detected_as_failure(monkeypatch):
    """Pins the stored stub text against ``is_llm_failure_rationale``."""
    from services.grading.llm_grader import is_llm_failure_rationale

    grader, _ = _grader(monkeypatch, [("", "stop")] * 2)
    outcome = _grade(grader)
    assert is_llm_failure_rationale(outcome.rationale, outcome.confidence)


def test_transport_error_is_not_retried(monkeypatch):
    import services.llm_gateway as gw

    calls: list = []

    class _Boom:
        def create(self, **kwargs):
            calls.append(kwargs)
            raise TimeoutError("slow")

    client = type("O", (), {})()
    client.chat = type("C", (), {"completions": _Boom()})()
    monkeypatch.setattr(gw, "gateway_enabled", lambda: True)
    monkeypatch.setattr(gw, "make_openai_client", lambda: client)
    outcome = _grade(LlmGrader())
    assert outcome.llm_failed
    assert "TimeoutError" in outcome.rationale
    assert len(calls) == 1


def test_schema_violation_input_not_in_exception_chain(monkeypatch):
    """The pydantic error text embeds the model output; it must not be chained."""
    from services.grading.llm_grader import GradingModelError, LlmGrader as G

    bad = '{"points_awarded": -1, "confidence": 0.5, "rationale": "geheim"}'
    try:
        G._parse_response(bad)
    except GradingModelError as exc:
        assert exc.__cause__ is None
        assert "geheim" not in str(exc)
    else:
        raise AssertionError("expected GradingModelError")
