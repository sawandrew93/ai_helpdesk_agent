"""Check that customer-safe guidance never leaks the internal guardrail sentence twice.

Run: python3 test_guidance.py

No model and no Odoo connection needed: it only tests the text sanitising in make_kb.py.
"""
import make_kb

GUARDRAIL = make_kb.CUSTOMER_GUARDRAIL


def check(value, label, absent=()):
    out = make_kb.safe_reply_guidance(value, "test")
    count = out.count(GUARDRAIL)
    status = "OK " if count == 1 else "BAD"
    print(f"{status} {label}: guardrail x{count}")
    print(f"    {out}")
    assert count == 1, f"{label}: guardrail appears {count} times:\n{out}"
    # The guardrail must not be the only content (that means nothing useful was kept)
    body = out.replace(GUARDRAIL, "").strip()
    assert body, f"{label}: guidance is only the guardrail:\n{out}"
    for phrase in absent:
        assert phrase.lower() not in out.lower(), f"{label}: internal text survived: {phrase!r}\n{out}"


if __name__ == "__main__":
    # Model echoes the guardrail after a good sentence
    check("We understand you are having trouble uploading a bank statement. "
          "We'll look into the issue and get back to you. "
          "Do not promise a timeline or mention internal steps.", "echoed guardrail after a sentence")
    # Model returns only the guardrail
    check("Do not promise a timeline or mention internal steps.", "only the guardrail")
    # Model returns a clean sentence
    check("We will check the upload settings and get back to you.", "clean guidance")
    # Model writes its own timeline promise, which must be stripped
    check("We will fix this within 2 hours and resolve it for you.", "timeline promise")
    # Internal steps must never reach customer guidance (these fall back to a generic sentence)
    check("Run the bank statement reconciliation post and check the house bank.",
          "house bank leak", absent=["house bank"])
    check("Please check the configuration in SPRO.", "configuration leak", absent=["spro", "configuration"])
    check("The batch job runs every night.", "batch job leak", absent=["batch job"])
    check("We will post the entry and adjust the number range.", "number range leak",
          absent=["number range", "post the entry"])
    print("\nAll guidance checks passed.")
