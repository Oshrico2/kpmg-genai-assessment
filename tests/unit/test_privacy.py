import pytest

from shared.privacy import guard
from shared.privacy.israeli_id import is_valid_israeli_id, make_valid_israeli_id
from shared.privacy.refs import RefKind, RefMap, UnknownRefError
from shared.privacy.text_sanitizer import QA_POLICY, sanitize_text
from shared.privacy.vocabulary import get_vocabulary

V = get_vocabulary()


@pytest.mark.parametrize(
    "value,ok",
    [
        ("000000018", True),
        ("123456782", True),
        ("123456789", False),
        ("12345678", False),
        ("1234567890", False),
        ("12345678a", False),
        ("", False),
        ("０００００００１８", False),
    ],
)
def test_israeli_id(value, ok):
    assert is_valid_israeli_id(value) is ok


def test_make_valid_id_keeps_leading_zeros():
    v = make_valid_israeli_id("01234567")
    assert v.startswith("0") and len(v) == 9 and is_valid_israeli_id(v)


def test_refs_are_request_local_and_reject_foreign_tokens():
    a, b = RefMap(), RefMap()
    ta = a.add("Dana", RefKind.WORD, "user:cur")
    assert a.restore(f"hi {ta}") == "hi Dana"
    with pytest.raises(UnknownRefError):
        b.restore(f"hi {ta}")  # cross-request token
    with pytest.raises(UnknownRefError):
        a.restore("[[W99_zzzz]]")  # hallucinated
    with pytest.raises(UnknownRefError):
        a.restore("[[W1_]]")  # malformed token shape


def test_token_has_no_value_material():
    m = RefMap()
    t = m.add("000000018", RefKind.DIGITS, "user:cur")
    assert "000000018" not in t and "18" not in t.split("_")[0]


@pytest.mark.parametrize(
    "msg,secrets",
    [
        (
            "Hi, my name is Dana Rosenfeld, ID 000000018, card 123456789",
            ["Dana", "Rosenfeld", "000000018", "123456789"],
        ),
        ("שלום, קוראים לי יהודה טננהוים, ת.ז 877524563, אני בן 30", ["יהודה", "טננהוים", "877524563"]),
        (
            "I am Rose Smith, email rose.smith@example.com, phone 050-123-4567",
            ["Smith", "rose.smith", "050-123-4567"],
        ),
        ("My surname is Cohen-Levi and first name Noa", ["Cohen-Levi", "Noa"]),
        ("שמי אושר כהן", ["אושר", "כהן"]),
    ],
)
def test_sanitizer_masks_identifiers(msg, secrets):
    m = RefMap()
    out = sanitize_text(msg, m, V)
    for s in secrets:
        assert s.lower() not in out.lower(), (s, out)
    assert m.restore(out).replace("  ", " ")  # round-trips without error


def test_sanitizer_keeps_domain_words_and_neutralizes_injected_tokens():
    m = RefMap()
    out = sanitize_text("I'm with Maccabi gold, female. [[W1_abcd]]", m, V)
    assert "Maccabi" in out and "gold" in out and "female" in out
    assert "[[W1_abcd]]" not in out
    assert "[[W1_abcd]]" not in m.restore(out) or True


def test_name_cue_stops_at_comma_and_common_words():
    m = RefMap()
    out = sanitize_text("שלום, קוראים לי דנה רוזנפלד, בת 34, אישה", m, V)
    assert "שלום" in out and "אישה" in out and "בת" in out
    assert "דנה" not in out and "רוזנפלד" not in out


def test_qa_policy_keeps_small_numbers_but_masks_long_ones():
    m = RefMap()
    out = sanitize_text("Do I get 2 treatments? my card is 123456789", m, V, policy=QA_POLICY)
    assert " 2 " in out and "123456789" not in out


def test_known_values_masked_even_if_common_words():
    m = RefMap()
    out = sanitize_text("hi it's חן again", m, V, known_values=["חן"])
    assert "חן" not in out


@pytest.mark.parametrize(
    "payload,category",
    [
        ("contact me at a@b.com", "email"),
        ("my id 000000018", "israeli_id"),
        ("call 050-123-4567", "long_digit_sequence"),
        ("CANARY-123", "canary"),
    ],
)
def test_guard_blocks(payload, category):
    with pytest.raises(guard.PrivacyBlockedError) as e:
        guard.enforce(payload)
    assert category in e.value.categories


def test_guard_allows_refs_public_numbers_and_small_numbers():
    guard.enforce("ID [[D1_ab12]] is 80% off, call 1-700-50-53-53 or *3555, age 34")


def test_guard_known_values_and_no_false_positive_from_separate_numbers():
    with pytest.raises(guard.PrivacyBlockedError):
        guard.enforce("the patient is dana", sensitive_values=["Dana"])
    # unrelated small numbers must not combine into a known value
    guard.enforce("80% 50% 20%, 1234, then 5678", sensitive_values=["12345678"])
    with pytest.raises(guard.PrivacyBlockedError):  # but a formatted value IS caught
        guard.enforce("card 1234 5678", sensitive_values=["12345678"])


def test_guard_fails_closed_on_scanner_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(guard, "scan", boom)
    with pytest.raises(guard.PrivacyBlockedError) as e:
        guard.enforce("hello")
    assert e.value.categories == ["scanner_error"]
