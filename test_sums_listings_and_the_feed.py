"""Four misreads of 1 Dec 2026, found against another source: «€750,000» read as 750 (Reversa); a stock-market listing read
as a $2 round (Anthropic); a task force taken for a company («Invest in Women»); and an article cap that could starve a feed."""
import importlib.util, sys, pathlib, types

_sdk = types.ModuleType("tommos_module")
for _n in ["ContractError", "a_date", "a_domain", "a_prospect", "fetch", "log", "the_cursor"]:
    setattr(_sdk, _n, Exception if _n == "ContractError" else (lambda *a, **k: None))
sys.modules.setdefault("tommos_module", _sdk)
spec = importlib.util.spec_from_file_location("find", pathlib.Path(__file__).with_name("find.py"))
find = importlib.util.module_from_spec(spec)
spec.loader.exec_module(find)


def test_a_grouped_number_and_a_decimal_comma_are_read_whole():
    assert find.amount("Reversa raises €750,000 to scale AI regulatory agents")[0] == 750_000
    assert find.amount("Acme raises $1,250,000")[0] == 1_250_000
    assert find.amount("Acme raises €2,5M seed")[0] == 2_500_000
    assert find.amount("Acme raises $6.5M")[0] == 6_500_000
    assert find.amount("Payhawk raises €255.14 million at €1.82 billion valuation")[0] == 255_140_000
    assert find.amount("Acme raises $20m at a $100m valuation")[0] == 20_000_000


def test_a_listing_is_no_round():
    h = "Anthropic jumps 17% in Nasdaq debut and closes at a $1.75 trillion valuation after $81.3B IPO"
    assert find.exclude_reason(h, "Anthropic") == "a listing on a stock market, not a funding round"
    assert find.exclude_reason("Acme nets $300 million in IPO", "Acme")
    for keep in ["Acme raises $50M ahead of IPO", "Acme closes $40M pre-IPO round", "Acme raises $5M ahead of US market debut"]:
        assert find.exclude_reason(keep, "Acme") is None, keep


def test_a_task_force_is_no_company():
    assert find.exclude_reason("Invest in Women Taskforce raises £140m in new funding", "Women")
    assert find.exclude_reason("Taskrabbit raises £140m Series C", "Taskrabbit") is None


def test_the_feed_that_lives_a_day_is_read_first():
    assert find.FEEDS[0][0] == "thesaasnews" and find.MAX_SECONDS < 150


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
