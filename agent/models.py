import json
import os

from dotenv import load_dotenv
from langchain_openrouter import ChatOpenRouter

load_dotenv()

DEFAULT_MODEL = os.getenv("HEALING_AGENT_MODEL", "openrouter/free")


def diagnosis_model():
    """Model used to diagnose the failure and propose a patch.

    Temperature 0: we want a deterministic, minimal, reproducible patch
    proposal, not a creative one — this is a code-editing tool call, not a
    conversational answer.
    """
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured. Set it in your .env file."
        )
    return ChatOpenRouter(model=DEFAULT_MODEL, api_key=api_key, temperature=0)


class SimulatedModel:
    """A scripted stand-in for the real LLM, used only when --simulate-llm
    is passed to the CLI. This exists purely as a demo/testing safety net —
    e.g. no wifi at the venue, or an exhausted API key right before you go
    on stage — so the REST of the pipeline (real browser, real DOM fetch,
    real file patch, real git, real PR) can still be proven end-to-end.

    It is NOT a substitute for the real diagnosis step and should never be
    used to claim the agent "diagnosed" anything — cli.py labels its output
    loudly as simulated whenever this is active.
    """
    def invoke(self, messages):
        human = messages[1][1] if len(messages) > 1 else ""

        class _R:
            pass
        r = _R()
        # Very naive scripted "reasoning": find a selector in the test file
        # that no longer appears among the live page's element ids, and if
        # the live page has exactly one plausible replacement, propose it.
        # This only exists to make the safety-net demo path feel honest
        # (it inspects real evidence) rather than a hardcoded fixture.
        r.content = json.dumps(_naive_selector_diff(human))
        return r


def _naive_selector_diff(human_prompt: str) -> dict:
    import re
    old_selectors = re.findall(r'#([\w-]+)', human_prompt.split("LIVE PAGE ELEMENTS:")[0])
    live_section = human_prompt.split("LIVE PAGE ELEMENTS:")[-1]
    live_ids = re.findall(r'id="([\w-]+)"', live_section)

    for old_id in old_selectors:
        if old_id not in live_ids and live_ids:
            # naive heuristic: pick the live id that shares the most
            # characters with the missing one (closest rename)
            best = max(live_ids, key=lambda cand: len(os.path.commonprefix([old_id, cand])))
            return {
                "root_cause": f"[SIMULATED] #{old_id} no longer exists on the live page; "
                               f"closest live element is #{best}.",
                "fixable": True,
                "old_str": f'"#{old_id}"',
                "new_str": f'"#{best}"',
                "confidence": "low",
            }
    return {
        "root_cause": "[SIMULATED] Could not find an obvious selector replacement.",
        "fixable": False,
        "old_str": "",
        "new_str": "",
        "confidence": "low",
    }
