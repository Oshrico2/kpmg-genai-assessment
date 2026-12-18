"""Public, non-personal numbers that legitimately appear in Gateway payloads (HMO call-centre numbers published in
the supplied knowledge base). The egress guard ignores exactly these digit strings."""

PUBLIC_DIGIT_STRINGS: frozenset[str] = frozenset(
    {
        "1700505353",  # Maccabi 1-700-50-53-53
        "12223833",  # Meuhedet 1-222-3833
        "039766111",  # Clalit 03-9766111
        "3555",
        "3833",
        "2700",
    }
)
