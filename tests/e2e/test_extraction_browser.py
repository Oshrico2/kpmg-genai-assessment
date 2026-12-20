"""Browser E2E: upload PDF and JPG through the Streamlit page and see the exact JSON + validation report."""

from __future__ import annotations

import json

import pytest

from tests.e2e.conftest import ROOT

pytestmark = pytest.mark.e2e
FORMS = ROOT / "evals" / "fixtures" / "forms"


@pytest.mark.parametrize("name", ["syn_he_full.pdf", "syn_en_full.jpg"])
def test_upload_and_display_json(browser, services, name):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(f"http://localhost:{services['ports']['ui']}/extraction")
    page.locator('input[type="file"]').set_input_files(str(FORMS / name))
    page.get_by_role("button", name="Extract fields").click()  # the UI opens in English
    code = page.locator('[data-testid="stCode"]').first
    code.wait_for(timeout=30_000)
    data = json.loads(code.inner_text())
    expected = json.loads((ROOT / "evals/fixtures/ground_truth" / f"{name.split('.')[0]}.json").read_text())
    assert list(data) == list(expected["expected"])
    assert data["idNumber"] == expected["expected"]["idNumber"]
    assert page.get_by_text("Validation report").is_visible()
    ctx.close()


def test_ui_opens_in_english_and_switches_to_hebrew(browser, services):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(f"http://localhost:{services['ports']['ui']}/extraction")
    page.get_by_text("Form 283 field extraction").wait_for(timeout=30_000)
    page.get_by_text("עברית").click()
    page.get_by_text("חילוץ שדות מטופס 283").wait_for(timeout=20_000)
    assert page.locator(".stMainBlockContainer").evaluate("e => getComputedStyle(e).direction") == "rtl"
    ctx.close()


def test_rejects_unsupported_file_type_in_ui(browser, services, tmp_path):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(f"http://localhost:{services['ports']['ui']}/extraction")
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"this is not a pdf")
    page.locator('input[type="file"]').set_input_files(str(fake))
    page.get_by_role("button", name="Extract fields").click()
    page.get_by_text("Unsupported file type").wait_for(timeout=20_000)
    ctx.close()
