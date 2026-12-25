"""Runs in its own short-lived process: yfinance needs about 90 MB, which is freed when this exits."""
import json
import sys


def last_closes(symbol):
    import yfinance
    close = yfinance.Ticker(symbol).history(period="7d", auto_adjust=False)["Close"].dropna()
    if close.empty:
        return {"empty": True}
    return {"price": float(close.iloc[-1]), "date": close.index[-1].date().isoformat(),
            "previous": float(close.iloc[-2]) if len(close) > 1 else None}


if __name__ == "__main__":
    try:
        out = last_closes(sys.argv[1])
    except Exception as e:
        out = {"error": type(e).__name__}
    print("\n" + json.dumps(out))
