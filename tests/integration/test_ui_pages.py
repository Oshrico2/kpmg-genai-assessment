"""Every Streamlit page renders without an exception (headless AppTest; services may be unreachable).

Regression: the Evaluation page raised KeyError on the context / manual / follow-up chat reports, which have no
"collection" block - it was only ever opened with the two original report shapes.
"""

from __future__ import annotations

import json

import pytest
from streamlit.testing.v1 import AppTest

from tests.conftest import ROOT

VIEWS = ["overview", "extraction", "chat", "observability", "evaluation"]


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("language", ["en", "he"])
def test_page_renders_in_both_languages(view, language):
    at = AppTest.from_file(str(ROOT / "frontend" / "views" / f"{view}.py"), default_timeout=60)
    at.session_state["ui_lang"] = language
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert at.title and at.title[0].value


def test_ui_opens_in_english_by_default():
    at = AppTest.from_file(str(ROOT / "frontend" / "views" / "extraction.py"), default_timeout=60).run()
    assert at.title[0].value == "Form 283 field extraction"


def test_evaluation_page_shows_the_final_live_figures_from_the_summary():
    summary = json.loads((ROOT / "evals" / "reports" / "live_summary.json").read_text(encoding="utf-8"))
    exact = summary["final"]["extraction_15"]["all"]["exact_match_on_answerable"]
    at = AppTest.from_file(str(ROOT / "frontend" / "views" / "evaluation.py"), default_timeout=60).run()
    assert not at.exception
    assert at.metric[0].value == f"{exact:.3f}"
