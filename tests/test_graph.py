"""End-to-end test of the healing graph's control flow, with the LLM,
test-runner, and DOM fetch faked out. This proves the routing logic itself
(fail -> diagnose -> patch -> verify -> PR / retry / give up) is correct,
independent of whether a real browser or LLM is available.

Patches are applied directly to `graph_mod` (the single module-level import
below) via monkeypatch, rather than swapping out agent.models and
re-importing agent.graph per test - the latter turned out to be fragile
across test runs with this LangGraph version and isn't necessary: patching
at the point of use is the standard, robust approach, and monkeypatch
already guarantees clean per-test isolation on its own.
"""
import json
from pathlib import Path

from agent import graph as graph_mod
from agent.tools import RunResult, DomElement, PrResult


class _FakeResponse:
    def __init__(self, content):
        self.content = content


class _FakeModel:
    """Replays a queue of canned JSON responses, one per .invoke() call."""
    def __init__(self, responses):
        self.responses = list(responses)

    def invoke(self, messages):
        if not self.responses:
            raise AssertionError("FakeModel invoked more times than responses were queued")
        return _FakeResponse(self.responses.pop(0))


def _patch_llm(monkeypatch, responses):
    fake_model = _FakeModel(responses)
    monkeypatch.setattr(graph_mod, "diagnosis_model", lambda: fake_model)


def test_happy_path_fixes_selector_and_opens_pr(tmp_path, monkeypatch):
    repo_dir = tmp_path
    test_file = repo_dir / "test_checkout.py"
    test_file.write_text('page.click("#submit-btn")\n')

    _patch_llm(monkeypatch, [json.dumps({
        "root_cause": "Button id changed from #submit-btn to #submit-order-btn.",
        "fixable": True,
        "old_str": '"#submit-btn"',
        "new_str": '"#submit-order-btn"',
        "confidence": "high",
    })])

    def fake_run_test(test_path, env=None):
        content = Path(test_path).read_text()
        passed = "#submit-order-btn" in content
        return RunResult(passed=passed, stdout="FAILED" if not passed else "1 passed", stderr="")
    monkeypatch.setattr(graph_mod, "run_test", fake_run_test)

    monkeypatch.setattr(graph_mod, "snapshot_dom", lambda url: [
        DomElement(tag="button", id="submit-order-btn", data_testid="submit-order",
                   classes=[], text="Submit Order")
    ])
    monkeypatch.setattr(graph_mod, "create_fix_branch", lambda *a, **kw: None)
    monkeypatch.setattr(graph_mod, "commit_fix", lambda *a, **kw: None)
    monkeypatch.setattr(graph_mod, "push_branch", lambda *a, **kw: None)
    monkeypatch.setattr(graph_mod, "open_github_pr",
                         lambda **kw: PrResult(created=True, url="https://github.com/x/y/pull/1"))

    app = graph_mod.build_graph()
    final = None
    for event in app.stream({
        "test_path": str(test_file),
        "target_url": "http://fake",
        "repo_dir": str(repo_dir),
        "github_repo": "x/y",
        "github_token": "fake-token",
        "base_branch": "main",
        "attempt": 0,
    }, config={"configurable": {"thread_id": "test-happy-path"}}):
        for _, state in event.items():
            final = state

    assert test_file.read_text() == 'page.click("#submit-order-btn")\n'
    assert final["passed"] is True
    assert final["pr_url"] == "https://github.com/x/y/pull/1"


def test_gives_up_after_max_retries(tmp_path, monkeypatch):
    repo_dir = tmp_path
    test_file = repo_dir / "test_checkout.py"
    test_file.write_text('page.click("#submit-btn")\n')

    # Every attempt proposes a DIFFERENT wrong fix (old_str must be present
    # and unique each time, so vary it) that never makes the test pass.
    _patch_llm(monkeypatch, [
        json.dumps({"root_cause": "guess 1", "fixable": True,
                     "old_str": '"#submit-btn"', "new_str": '"#wrong-1"', "confidence": "low"}),
        json.dumps({"root_cause": "guess 2", "fixable": True,
                     "old_str": '"#wrong-1"', "new_str": '"#wrong-2"', "confidence": "low"}),
        json.dumps({"root_cause": "guess 3", "fixable": True,
                     "old_str": '"#wrong-2"', "new_str": '"#wrong-3"', "confidence": "low"}),
    ])

    monkeypatch.setattr(graph_mod, "run_test", lambda test_path, env=None:
                         RunResult(passed=False, stdout="FAILED", stderr=""))
    monkeypatch.setattr(graph_mod, "snapshot_dom", lambda url: [])
    monkeypatch.setattr(graph_mod, "create_fix_branch", lambda *a, **kw: None)

    app = graph_mod.build_graph()
    final = None
    for event in app.stream({
        "test_path": str(test_file),
        "target_url": "http://fake",
        "repo_dir": str(repo_dir),
        "github_repo": None,
        "github_token": None,
        "base_branch": "main",
        "attempt": 0,
    }, config={"configurable": {"thread_id": "test-gives-up"}}):
        for _, state in event.items():
            final = state

    assert final["passed"] is False
    assert "could not auto-heal" in final["status"]
    assert final["attempt"] == graph_mod.MAX_ATTEMPTS


def test_declines_to_fix_when_not_a_selector_issue(tmp_path, monkeypatch):
    repo_dir = tmp_path
    test_file = repo_dir / "test_checkout.py"
    test_file.write_text('page.click("#submit-btn")\n')

    _patch_llm(monkeypatch, [json.dumps({
        "root_cause": "The app returned a 500 error unrelated to any selector.",
        "fixable": False,
        "old_str": "",
        "new_str": "",
        "confidence": "high",
    })])

    monkeypatch.setattr(graph_mod, "run_test", lambda test_path, env=None:
                         RunResult(passed=False, stdout="FAILED", stderr=""))
    monkeypatch.setattr(graph_mod, "snapshot_dom", lambda url: [])

    app = graph_mod.build_graph()
    final = None
    for event in app.stream({
        "test_path": str(test_file),
        "target_url": "http://fake",
        "repo_dir": str(repo_dir),
        "github_repo": None,
        "github_token": None,
        "base_branch": "main",
        "attempt": 0,
    }, config={"configurable": {"thread_id": "test-declines"}}):
        for _, state in event.items():
            final = state

    # file must be untouched -- agent should never guess when it said fixable=False
    assert test_file.read_text() == 'page.click("#submit-btn")\n'
    assert "500 error" in final["status"]
