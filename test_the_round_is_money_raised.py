"""The page gate sweep of 29 Nov 2026, row 9 (QA's ElevenLabs card): «Announced funding ($700M)» from the headline
«Report: ElevenLabs in early talks to raise at $33B valuation as annualised revenue hits $700M»: $700M is revenue, $33B a
valuation, and «in early talks» a rumour, not an announced round."""
import importlib.util, sys, pathlib, types

# The SDK is not needed by the parse: a stand-in so find.py loads outside the sandbox.
_sdk = types.ModuleType("tommos_module")
for _n in ["ContractError", "a_date", "a_domain", "a_prospect", "fetch", "log", "the_cursor"]:
    setattr(_sdk, _n, Exception if _n == "ContractError" else (lambda *a, **k: None))
sys.modules.setdefault("tommos_module", _sdk)

spec = importlib.util.spec_from_file_location("find", pathlib.Path(__file__).with_name("find.py"))
find = importlib.util.module_from_spec(spec)
spec.loader.exec_module(find)

HEADLINE = "Report: ElevenLabs in early talks to raise at $33B valuation as annualised revenue hits $700M"

def test_a_rumour_in_early_talks_is_dropped():
    assert find.exclude_reason(HEADLINE, "ElevenLabs") == "a rumoured round, not an announced one"

def test_revenue_and_valuation_are_no_amount_of_a_round():
    assert find.amount(HEADLINE) == (None, None, None, None)
    assert find.amount("Acme's ARR hits $40M after it raises $12M Series A")[0] == 12_000_000

def test_a_real_round_keeps_its_amount():
    assert find.amount("Salesforce-backed Acme raises $10M")[0] == 10_000_000
    assert find.amount("Supertake raises $20M to let AI agents turn your market predictions into stock portfolios")[0] == 20_000_000
    assert find.amount("Halvhome raises $20m at a $100m valuation")[0] == 20_000_000

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
