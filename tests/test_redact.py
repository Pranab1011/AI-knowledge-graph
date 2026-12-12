from ai_knowledge_graph.core.redact import AMOUNT_MASK, MASK, mask_amounts, redact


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


def test_amounts_and_percentages_are_masked_dates_and_counts_kept():
    text = "Agreed $2,500/month, €40 extra, 3,000 EUR setup, ₹75,000, 12% off; 14 people on 2026-03-02"
    out = mask_amounts(text)
    for figure in ("2,500", "€40", "3,000 EUR", "75,000", "12%"):
        assert figure not in out
    assert "14 people on 2026-03-02" in out
    assert out.count(AMOUNT_MASK) == 5
