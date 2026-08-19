# Self-Healing Test Agent

An agent that watches a Playwright test fail, reads the *actual live page*
to see what changed, diagnoses the real root cause, patches the test,
verifies the fix by rerunning it for real, and opens a GitHub PR — all
without a human touching an editor.

This is built for the scenario every QA/frontend team knows: a harmless
refactor renames a button id, and a brittle selector-based test breaks for
reasons that have nothing to do with the feature actually working. A human
fixing this is 100% mechanical, repetitive work — exactly what an agent
should be doing instead.

## Why this, and not just another dashboard chatbot

A rule-based system cannot read a DOM diff and infer developer intent the
way an LLM can. There's no lookup table for "the button was renamed from
`submit-btn` to `submit-order-btn` and wrapped in a new div as part of a
design-system rollout" — that requires actually reasoning about the
evidence. This agent never touches application code, only the test — the
LLM's job is diagnosis and a minimal, verifiable patch, not free rein.

## Architecture

```
run_test ──(passes)──> done
   │ (fails)
   ▼
snapshot_dom  (fetch the live page, extract real ids/data-testid/text)
   │
   ▼
diagnose_and_fix  (LLM: test source + real error + real DOM evidence
   │                → minimal JSON patch proposal)
   ▼
apply_patch  (safe: old_str must match EXACTLY ONCE in the file, or the
   │          agent refuses to guess — never a full-file rewrite)
   ▼
verify_fix  (rerun the actual test)
   │
   ├─ passes ──────────────────────────────────> open_pr (real GitHub PR)
   └─ fails, attempts < 3 ──> back to diagnose_and_fix (with feedback)
      fails, attempts = 3 ──> give_up (reports honestly, no PR)
```

Built with LangGraph as an explicit state machine — every step, retry, and
exit condition is visible and independently testable, not baked into one
giant prompt.

## Project layout

```
demo_app/          A tiny checkout page in two versions: v1 (original) and
                    v2 (a realistic refactor that breaks the submit button
                    selector). serve.py flips between them.
tests/
  test_checkout.py   The Playwright test the agent heals.
  test_agent_tools.py  Unit tests for the safety-critical tool functions
                        (patch application, DOM extraction, PR fallback) —
                        no browser or LLM needed to run these.
  test_graph.py        Full agent control-flow tests (happy path, retry
                        exhaustion, correctly declining to guess) against a
                        faked LLM — proves the routing logic independent of
                        any real model.
agent/
  graph.py     The LangGraph state machine (the orchestration logic above).
  tools.py     run_test, snapshot_dom, apply_patch, git ops, GitHub PR.
  models.py    Real OpenRouter model + a labeled --simulate-llm fallback.
  prompts.py   The diagnosis prompt.
cli.py         Entrypoint with a live, readable step-by-step trace.
```

## Setup

```bash
pip install -r requirements.txt
playwright install chromium

cp .env.example .env
# edit .env: set OPENROUTER_API_KEY
# optionally set GITHUB_TOKEN + GITHUB_REPO for a real PR
```

## Running the demo

**1. Start the app "before" the breaking change, confirm the test passes:**

```bash
DEMO_APP_VERSION=v1 python demo_app/serve.py &
pytest tests/test_checkout.py -v
# PASSED
```

**2. Simulate the deploy that breaks it — flip to v2:**

```bash
kill %1   # stop the v1 server
DEMO_APP_VERSION=v2 python demo_app/serve.py &
pytest tests/test_checkout.py -v
# FAILED — playwright._impl._errors.TimeoutError: waiting for locator("#submit-btn")
```

This is a *real* failure — the button really was renamed to
`#submit-order-btn` in `page_v2.html`, wrapped in a new `.cta-wrapper` div,
with a `data-testid` added, exactly the kind of realistic refactor that
breaks brittle selectors in the real world.

**3. Set the agent loose on it:**

```bash
git init && git add -A && git commit -m "initial commit" && git branch -M main

python cli.py --test tests/test_checkout.py \
  --url http://localhost:8000 \
  --repo-dir . \
  --github-repo yourname/your-real-repo
```

Watch it: run the failing test → fetch the live page → diagnose the real
cause → patch → **rerun the test for real and confirm it now passes** →
commit → open an actual GitHub PR with the diff and root cause in the
description.

**No wifi / no API key at the venue?** Add `--simulate-llm` — it swaps in a
scripted stand-in that still inspects the real DOM evidence and proposes a
real patch, loudly labeled as simulated in the output, so the rest of the
pipeline (real browser, real DOM fetch, real patch, real git, real PR) can
still be demoed live without depending on conference wifi or a burnable API
key mid-pitch.

## Safety properties (worth mentioning to judges)

- **The agent can never touch application code** — only the test file it
  was pointed at.
- **`apply_patch` refuses to guess.** The proposed `old_str` must match the
  file exactly once — zero or multiple matches, and it refuses rather than
  making an ambiguous edit. Tested directly in `test_agent_tools.py`.
- **Nothing ships unverified.** A PR is only opened after the patched test
  is rerun and genuinely passes — not because the LLM said so.
- **It knows what it doesn't know.** If the failure isn't a selector/DOM
  mismatch (a real app bug, a network error), the LLM is instructed to say
  `fixable: false` and explain why, rather than inventing a fix. Tested in
  `test_graph.py::test_declines_to_fix_when_not_a_selector_issue`.
- **Bounded retries.** Gives up after 3 attempts and reports honestly
  rather than looping forever or silently failing.

## What's real vs. what needs your own credentials to fully prove

Everything except the two lines below has been run and verified end-to-end
in development (real Chromium, real failing/passing test, real DOM fetch,
real file patch, real git branch/commit):

- The real OpenRouter diagnosis call — verified via `--simulate-llm`'s
  DOM-comparison logic standing in for it; needs your own
  `OPENROUTER_API_KEY` to prove the actual model call.
- The real GitHub PR creation call — the dry-run fallback path is tested;
  the success path needs your own repo + `GITHUB_TOKEN`.

## Extending beyond the demo

- Point `snapshot_dom` at a Playwright-rendered fetch instead of a raw
  `requests.get` for JS-heavy apps (the current implementation works
  because the demo pages are static HTML).
- Trigger `cli.py` from a CI failure webhook instead of running manually.
- Feed `diagnose_and_fix` a real stack trace / console log in addition to
  the DOM snapshot for failures beyond selector drift.
