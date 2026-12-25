import pytest
from mira.config import ROOT
from mira.resolver import Match, NoMatch, Options, contact_items, load_tickers, resolve

T = load_tickers(ROOT / "data" / "tickers.csv")


@pytest.mark.parametrize("q,sym", [
    ("HUL", "HINDUNILVR"), ("Infosys", "INFY"), ("infosis", "INFY"), ("reliance", "RELIANCE"),
    ("tcs", "TCS"), ("TCS.NS", "TCS"), ("hdfc bank", "HDFCBANK"), ("sbi", "SBIN"), ("L&T", "LT"),
    ("tata steel share price", "TATASTEEL"), ("tata stel", "TATASTEEL"), ("itc", "ITC")])
def test_clear(q, sym):
    r = resolve(q, T)
    assert isinstance(r, Match) and r.item.key == sym + ".NS"


@pytest.mark.parametrize("q,must", [
    ("tata", {"TCS.NS", "TATASTEEL.NS"}), ("Tata Motors", {"TMPV.NS", "TMCV.NS"}),
    ("hdfc", {"HDFCBANK.NS", "HDFCLIFE.NS"}), ("bajaj", {"BAJFINANCE.NS", "BAJAJFINSV.NS"}),
    ("adani", {"ADANIENT.NS", "ADANIPORTS.NS"})])
def test_ambiguous(q, must):
    r = resolve(q, T)
    assert isinstance(r, Options) and must <= {i.key for i in r.items}


@pytest.mark.parametrize("q", ["reliance power", "tata chemicals", "zomato", "tsc", "xyz", "", "???",
                               "infosys competitor", "yes bank"])
def test_unknown_company_is_never_silently_matched(q):
    assert not isinstance(resolve(q, T), Match)


def test_learned_choice_and_forget(a):
    o = a.resolve_name("ticker", "Tata", T)
    a.choose(o.token, 0)
    key, label = a.resolve_name("ticker", "tata", T)
    assert label == o.options[0]
    a.aliases.forget("ticker", "TATA")
    assert a.resolve_name("ticker", "tata", T).kind == "choose"


def test_two_priyas(a, db):
    with db.tx() as c:
        c.execute("INSERT INTO contacts (name,email) VALUES ('Priya Rao','p.rao@example.com')")
        c.execute("INSERT INTO contacts (name,email) VALUES ('Priya Shah','p.shah@example.com')")
    assert len(resolve("priya", contact_items(db)).items) == 2
    assert resolve("priya shah", contact_items(db)).item.label == "Priya Shah <p.shah@example.com>"
    assert isinstance(resolve("rahul", contact_items(db)), NoMatch)
