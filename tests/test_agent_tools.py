"""Unit tests for agent/tools.py. These don't need a browser, an LLM, or a
real GitHub token — they test the deterministic, safety-critical logic:
patch application, DOM extraction, and PR dry-run fallback.
"""
import http.server
import threading
import tempfile
from pathlib import Path

import pytest

from agent.tools import (
    apply_patch,
    PatchError,
    snapshot_dom,
    open_github_pr,
    RunResult,
)


# ---------------------------------------------------------------------------
# apply_patch — the single most important safety property of the agent
# ---------------------------------------------------------------------------

def test_apply_patch_replaces_unique_match(tmp_path):
    f = tmp_path / "test_checkout.py"
    f.write_text('page.click("#submit-btn")\n')

    diff = apply_patch(str(f), '"#submit-btn"', '"#submit-order-btn"')

    assert f.read_text() == 'page.click("#submit-order-btn")\n'
    assert "#submit-btn" in diff
    assert "#submit-order-btn" in diff


def test_apply_patch_refuses_when_old_str_missing(tmp_path):
    f = tmp_path / "test_checkout.py"
    f.write_text('page.click("#submit-btn")\n')

    with pytest.raises(PatchError, match="not found"):
        apply_patch(str(f), '"#does-not-exist"', '"#new"')

    # file must be untouched
    assert f.read_text() == 'page.click("#submit-btn")\n'


def test_apply_patch_refuses_when_old_str_ambiguous(tmp_path):
    f = tmp_path / "test_checkout.py"
    f.write_text('page.click("#btn")\npage.click("#btn")\n')

    with pytest.raises(PatchError, match="ambiguous"):
        apply_patch(str(f), '"#btn"', '"#new-btn"')

    # file must be untouched — this is the critical safety guarantee
    assert f.read_text() == 'page.click("#btn")\npage.click("#btn")\n'


# ---------------------------------------------------------------------------
# snapshot_dom — verified against a real local HTTP server serving the demo
# pages, so this proves the actual extraction logic against actual HTML,
# not a mock.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def demo_server():
    demo_dir = Path(__file__).resolve().parent.parent / "demo_app"

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(demo_dir), **kw)

        def do_GET(self):
            self.path = "/page_v2.html"
            return super().do_GET()

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("localhost", 8901), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://localhost:8901"
    server.shutdown()


def test_snapshot_dom_finds_v2_button(demo_server):
    elements = snapshot_dom(demo_server)
    ids = [e.id for e in elements if e.id]
    testids = [e.data_testid for e in elements if e.data_testid]

    assert "submit-order-btn" in ids
    assert "submit-order" in testids
    # the old id must NOT be present — this is exactly what should tip the
    # LLM off that #submit-btn is stale
    assert "submit-btn" not in ids


# ---------------------------------------------------------------------------
# open_github_pr — dry-run fallback when no token/repo is configured
# ---------------------------------------------------------------------------

def test_open_github_pr_dry_run_without_credentials():
    result = open_github_pr(
        repo=None, token=None, branch="agent/fix", base="main",
        title="t", body="b",
    )
    assert result.created is False
    assert "dry run" in result.reason.lower()


# ---------------------------------------------------------------------------
# RunResult.error_summary — trims huge tracebacks down sensibly
# ---------------------------------------------------------------------------

def test_error_summary_extracts_around_failed_marker():
    stdout = "x" * 500 + "FAILED tests/test_checkout.py::test_x - Timeout" + "y" * 3000
    result = RunResult(passed=False, stdout=stdout, stderr="")
    assert "FAILED" in result.error_summary
    assert len(result.error_summary) < len(stdout)
