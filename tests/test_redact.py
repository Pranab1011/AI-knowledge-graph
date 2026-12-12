from context_engine.core.redact import AMOUNT_MASK, MASK, clean, env_values, mask_amounts, redact


def test_keys_and_tokens_are_masked():
    text = ("key sk-ant-api03-abcdefghijklmnop1234 and AKIAABCDEFGHIJKLMNOP, gh token ghp_abcdefghijklmnopqrstuvwx12, "
            "slack xoxb-1234567890-abcdef, voyage pa-abcdefghijklmnopqrstuvwxyz, "
            "Authorization: Bearer abcdefghijklmnopqrstu, own ctx_abcdefghijklmnopqrstuvwxyz")
    out = redact(text)
    for secret in ("sk-ant", "AKIA", "ghp_", "xoxb-", "pa-abc", "abcdefghijklmnopqrstu", "ctx_abc"):
        assert secret not in out
    assert out.count(MASK) >= 7


def test_url_passwords_and_assignments():
    out = redact("db postgresql://app:hunter2secret@db.example.com:5432/x and API_KEY=abc123def and \"password\": \"pw-123456\"")
    assert "hunter2secret" not in out and "app:" in out and "@db.example.com" in out
    assert "abc123def" not in out and "pw-123456" not in out


def test_git_hashes_and_ordinary_words_stay():
    text = "commit 3f9a1c2e4b5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f fixed the importer for Harbor Books"
    assert redact(text) == text


def test_known_values_and_env_files():
    known = env_values("A=short\nSECRET_THING=averylongvalue99\n# B=commentedoutvalue\n")
    assert known == {"averylongvalue99"}
    assert redact("it was averylongvalue99 here", known) == f"it was {MASK} here"


def test_amounts_and_percentages_are_masked_dates_and_counts_kept():
    text = "Agreed $2,500/month, €40 extra, 3,000 EUR setup, ₹75,000, 12% off; 14 people on 2026-03-02"
    out = mask_amounts(text)
    for figure in ("2,500", "€40", "3,000 EUR", "75,000", "12%"):
        assert figure not in out
    assert "14 people on 2026-03-02" in out
    assert out.count(AMOUNT_MASK) == 5


def test_clean_walks_structures():
    value = {"summary": "set TOKEN=abcdefgh123 and charged $300", "items": ["ok", "sk-ant-abcdefghijklmnopqrst"], "n": 3}
    out = clean(value, amounts=True)
    assert "abcdefgh123" not in out["summary"] and "$300" not in out["summary"]
    assert out["items"][0] == "ok" and MASK in out["items"][1] and out["n"] == 3
    assert "$300" in clean(value)["summary"]
