import pytest

from services.chat.app import profile as pv
from shared.contracts.chat import Profile


@pytest.mark.parametrize(
    "field,value,expected,reason",
    [
        ("idNumber", "000000018", "000000018", None),
        ("idNumber", "000-000-018", "000000018", None),
        ("idNumber", "123456789", "123456789", None),  # default: any 9 digits (assignment wording)
        ("idNumber", "1234567890", None, "not_9_digits"),
        ("idNumber", "12345678a", None, "not_digits"),
        ("idNumber", "12345678", None, "not_9_digits"),
        ("cardNumber", "012345678", "012345678", None),
        ("cardNumber", "12345678", None, "not_9_digits"),
        ("age", "0", 0, None),
        ("age", "120", 120, None),
        ("age", 0, 0, None),
        ("age", "121", None, "out_of_range"),
        ("age", "-1", None, "not_integer"),
        ("age", "34.5", None, "not_integer"),
        ("age", True, None, "not_integer"),
        ("hmo", "מכבי", "maccabi", None),
        ("hmo", "במאוחדת", "meuhedet", None),
        ("hmo", "Clalit", "clalit", None),
        ("hmo", "leumit", None, "unsupported_value"),
        ("tier", "זהב", "gold", None),
        ("tier", "Bronze", "bronze", None),
        ("tier", "platinum", None, "unsupported_value"),
        ("gender", "נקבה", "female", None),
        ("gender", "Male", "male", None),
        ("firstName", "Mary Ann", "Mary Ann", None),
        ("lastName", "בן דוד", "בן דוד", None),
        ("firstName", "R2D2", None, "contains_digits"),
        ("firstName", "", None, "empty"),
    ],
)
def test_field_checks(field, value, expected, reason):
    c = pv.check_field(field, value)
    assert c.reason == reason
    if reason is None:
        assert c.value == expected


@pytest.mark.strict_id
def test_strict_mode_enforces_the_israeli_check_digit():
    assert pv.check_field("idNumber", "123456789").reason == "checksum_failed"
    assert pv.check_field("idNumber", "000000018").reason is None
    assert pv.check_field("cardNumber", "123456789").reason is None  # the card number has no check digit


def test_profile_completeness_distinguishes_zero_age():
    p = Profile(
        firstName="A",
        lastName="B",
        idNumber="000000018",
        gender="male",
        age=0,
        hmo="maccabi",
        cardNumber="000000001",
        tier="gold",
    )
    assert pv.is_complete(p)
    p.age = None
    assert pv.field_status(p)["age"] == "missing"


@pytest.mark.parametrize(
    "msg,ok",
    [
        ("yes", True),
        ("Yes, correct", True),
        ("כן, הכול נכון", True),
        ("מאשרת", True),
        ("no", False),
        ("yes but change my age to 40", False),
        ("כן אבל לתקן את הגיל", False),
        ("", False),
        ("correct, my id is 000000018", False),
    ],
)
def test_explicit_affirmation(msg, ok):
    assert pv.is_explicit_affirmation(msg) is ok
