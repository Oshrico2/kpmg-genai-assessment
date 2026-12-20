"""Browser E2E for the browser-memory chat component (mock mode, synthetic KB). Run: make e2e"""

from __future__ import annotations

import subprocess

import pytest

from tests.e2e.conftest import ROOT, _wait

pytestmark = pytest.mark.e2e


def open_chat(browser, services):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(f"http://localhost:{services['ports']['ui']}/chat")
    frame = page.wait_for_selector('iframe[title*="chat_component"]', timeout=30_000).content_frame()
    frame.wait_for_selector('[data-testid="chat-input"]')
    return ctx, page, frame


def say(frame, text):
    n = frame.locator('[data-testid="msg-assistant"]:not(.pending)').count()
    frame.fill('[data-testid="chat-input"]', text)
    frame.click('[data-testid="send"]')
    frame.wait_for_function(
        f'document.querySelectorAll("[data-testid=msg-assistant]:not(.pending)").length > {n}', timeout=20_000
    )
    return frame.locator('[data-testid="msg-assistant"]').last.inner_text()


def phase(frame):
    return frame.get_attribute(".step.active", "data-phase")


def test_collect_review_confirm_qa_two_isolated_users_and_restart(browser, services):
    ctx1, page1, f1 = open_chat(browser, services)
    ctx2, _page2, f2 = open_chat(browser, services)

    say(f1, "שלום, קוראים לי דנה רוזנפלד, בת 34, אישה")
    say(f2, "Hi, I'm John Smith, male, 40 years old")
    say(f1, "ת.ז 000000018, מכבי זהב, מספר כרטיס 012345678")
    assert phase(f1) == "review" and phase(f2) == "collect"
    assert f1.is_visible('[data-testid="review-card"]')
    assert f1.inner_text('[data-testid="review-firstName"]') == "דנה"
    assert f1.inner_text('[data-testid="review-cardNumber"]') == "012345678"  # leading zero preserved

    # Nothing chat-related in web storage / cookies / URL
    storage = f1.evaluate(
        "() => JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage}) "
        "+ document.cookie + location.href"
    )
    for secret in ("דנה", "000000018", "012345678"):
        assert secret not in storage
    assert secret not in page1.url

    # A Streamlit rerun (sidebar language switch) must not remount the component / lose memory
    page1.get_by_text("עברית").click()
    page1.wait_for_timeout(1500)
    f1 = page1.wait_for_selector('iframe[title*="chat_component"]').content_frame()
    assert f1.locator('[data-testid="msg-user"]').count() == 2

    # Correction through chat invalidates the review; then confirm via button
    say(f1, "סליחה, אני בת 35")
    assert f1.is_visible('[data-testid="review-card"]')
    assert f1.inner_text('[data-testid="review-age"]') == "35"
    f1.click('[data-testid="confirm"]')
    f1.wait_for_selector('.step.active[data-phase="qa"]', timeout=10_000)

    # Restart the chat backend: browser memory continues on the fresh process
    procs = services["procs"]
    procs["chat"].terminate()
    procs["chat"].wait(timeout=10)
    procs["chat"] = subprocess.Popen(
        services["cmds"]["chat"],
        cwd=ROOT,
        env=services["env"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _wait(f"http://127.0.0.1:{services['ports']['chat']}/health")
    answer = say(f1, "כמה הנחה יש על סתימות?")
    assert phase(f1) == "qa"
    assert f1.locator('[data-testid="source"]').count() >= 1
    assert "dentel_services.html" in f1.locator('[data-testid="source"]').first.inner_text()
    assert "%" in answer

    assert phase(f2) == "collect"  # other user unaffected

    # Reload clears browser memory by design
    page1.reload()
    f1 = page1.wait_for_selector('iframe[title*="chat_component"]', timeout=30_000).content_frame()
    f1.wait_for_selector('[data-testid="chat-input"]')
    assert f1.locator('[data-testid="msg-user"]').count() == 0
    ctx1.close()
    ctx2.close()


def test_reset_and_rendering_is_escaped(browser, services):
    ctx, _page, f = open_chat(browser, services)
    say(f, "<img src=x onerror=alert(1)> my name is Bob <b>Bold</b>")
    assert f.locator("img").count() == 0 and f.locator("b").count() == 0  # text only, never HTML
    f.click('[data-testid="reset"]')
    assert f.locator('[data-testid="msg-user"]').count() == 0 and phase(f) == "collect"
    ctx.close()


def test_each_correction_in_review_updates_the_displayed_card(browser, services):
    """Manual-testing finding: individual corrections must change the read-only review card (one at a time)."""
    ctx, _page, f = open_chat(browser, services)
    say(f, "Hi, my name is Dana Rosenfeld, female, 41 years old")
    say(f, "ID 000000018, Maccabi gold, card number 012345678")
    assert phase(f) == "review"
    corrections = [
        ("Actually I'm 42", "review-age", "42"),
        ("My last name is actually Shalev", "review-lastName", "Shalev"),
        ("My tier is actually silver", "review-tier"),
        ("My card number is actually 111222333", "review-cardNumber", "111222333"),
        ("Sorry, my HMO is Clalit", "review-hmo"),
    ]
    before = {}
    for item in corrections:
        msg, testid = item[0], item[1]
        before[testid] = f.inner_text(f'[data-testid="{testid}"]')
        say(f, msg)
        assert phase(f) == "review" and f.is_visible('[data-testid="review-card"]')
        shown = f.inner_text(f'[data-testid="{testid}"]')
        assert shown != before[testid]
        if len(item) == 3:
            assert shown == item[2]
    # earlier corrections survive later ones
    assert f.inner_text('[data-testid="review-age"]') == "42"
    assert f.inner_text('[data-testid="review-lastName"]') == "Shalev"
    ctx.close()


def test_privacy_notice_follows_the_chat_language(browser, services):
    """Manual finding: the privacy notice stayed in English after the chat was switched to Hebrew (it was rendered
    by the page, which only follows the sidebar language). It now lives in the chat component."""
    ctx, page, frame = open_chat(browser, services)
    notice = frame.locator('[data-testid="privacy-notice"]')
    assert notice.inner_text().startswith("Privacy:")
    frame.click('[data-testid="lang-toggle"]')
    assert notice.inner_text().startswith("פרטיות:")
    assert "Privacy: names and identifiers" not in page.inner_text("body")  # no second, untranslated copy
    ctx.close()
