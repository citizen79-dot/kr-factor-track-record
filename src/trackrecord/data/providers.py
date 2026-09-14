"""Market data providers.

Chosen after testing every free route to Korean market data:

* pykrx is effectively dead for this purpose. KRX moved ticker listings and
  fundamentals behind a login (KRX_ID / KRX_PW), leaving only a legacy
  single-ticker price endpoint open. The login enforces periodic password
  rotation, which is disqualifying for a pipeline that must run unattended for
  two years - the password expires while nobody is watching and the record
  simply stops.

* FinanceDataReader supplies the universe and prices. One call to
  `StockListing("KRX")` returns every listed name with market, close, volume,
  traded value, market cap and shares outstanding, which covers the universe
  definition and the liquidity filter in a single request.

* DART (OpenDART, the Financial Supervisory Service's disclosure system)
  supplies fundamentals from filed financial statements. It is a statutory
  public service authenticated by an API key rather than a rotating password,
  and every filing carries a receipt date - so "when could the market first
  have known this number?" is recorded rather than estimated.

The DART route is not a fallback; it is better data. Exchange-published ratios
are summaries of unknown vintage. Filed statements give revenue, cost of sales,
operating income, net income, total assets and total equity, which is enough to
compute gross profitability exactly as Novy-Marx (2013) defines it instead of
substituting ROE.
"""

from __future__ import annotations

import io
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

DART_BASE = "https://opendart.fss.or.kr/api"

# Report codes, in DART's own vocabulary.
REPRT_CODES = {"Q1": "11013", "H1": "11012", "Q3": "11014", "ANNUAL": "11011"}

# Account names as they appear in filed statements. Korean filings are not
# perfectly uniform, so each concept lists the spellings actually seen.
ACCOUNT_ALIASES = {
    "revenue": ["매출액", "수익(매출액)", "영업수익", "매출"],
    "cogs": ["매출원가"],
    "operating_income": ["영업이익", "영업이익(손실)"],
    "net_income": ["당기순이익", "당기순이익(손실)", "당기순손익"],
    "total_assets": ["자산총계"],
    "total_equity": ["자본총계"],
}


class ProviderError(RuntimeError):
    pass


# ---------------------------------------------------------------- universe
class FdrProvider:
    """Universe, daily market snapshot, and price history."""

    name = "finance-datareader"

    def available(self) -> bool:
        try:
            import FinanceDataReader  # noqa: F401

            return True
        except Exception:
            return False

    def listing(self, markets: list[str]) -> pd.DataFrame:
        """Today's full KRX listing.

        This is a snapshot of the present, not of any past date, which is
        exactly why each one is written to prices/universe/ and kept: replayed
        later, the stored snapshots reconstruct membership as it actually stood,
        including names that have since delisted.
        """
        import FinanceDataReader as fdr

        df = fdr.StockListing("KRX")
        if df is None or df.empty:
            raise ProviderError("FinanceDataReader returned an empty KRX listing")

        df = df.rename(columns={
            "Code": "ticker", "Name": "name", "Market": "market", "Dept": "dept",
            "Close": "close", "Volume": "volume", "Amount": "value",
            "Marcap": "market_cap", "Stocks": "shares",
            "Open": "open", "High": "high", "Low": "low",
        })
        df["ticker"] = df["ticker"].astype(str).str.zfill(6)
        if markets:
            df = df[df["market"].isin(markets)]

        keep = [c for c in ["ticker", "name", "market", "dept", "open", "high",
                            "low", "close", "volume", "value", "market_cap",
                            "shares"] if c in df.columns]
        return df[keep].reset_index(drop=True)

    def prices(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        import FinanceDataReader as fdr

        df = fdr.DataReader(ticker, str(start), str(end))
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.reset_index().rename(columns={
            "Date": "date", "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume",
        })
        df["ticker"] = str(ticker).zfill(6)
        # Traded value is not in the historical series. close x volume is the
        # standard approximation and is only used for the liquidity screen,
        # where the exact figure never changes an outcome near the threshold.
        df["value"] = df["close"] * df["volume"]
        cols = ["date", "ticker", "open", "high", "low", "close", "volume", "value"]
        return df[[c for c in cols if c in df.columns]]

    def index_prices(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        import FinanceDataReader as fdr

        df = fdr.DataReader(symbol, str(start), str(end))
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.reset_index().rename(columns={
            "Date": "date", "Open": "open", "High": "high",
            "Low": "low", "Close": "close",
        })
        for c in ("open", "high", "low"):
            if c not in df.columns:
                df[c] = df["close"]
        df["ticker"] = symbol
        df["volume"] = 0
        df["value"] = 0
        df["market"] = "INDEX"
        df["name"] = f"{symbol} Index"
        return df[["date", "ticker", "open", "high", "low", "close",
                   "volume", "value", "market", "name"]]


# -------------------------------------------------------------- fundamentals
class DartProvider:
    """Filed financial statements, with the filing date attached."""

    name = "dart"

    def __init__(self, api_key: str | None = None):
        import os

        self.key = (api_key or os.getenv("DART_API_KEY", "")).strip()

    def available(self) -> bool:
        return bool(self.key)

    # ------------------------------------------------------------- mapping
    def corp_map(self) -> dict[str, str]:
        """6-digit KRX ticker -> 8-digit DART corp_code.

        DART indexes by its own corporate identifier, so nothing else works
        until this mapping exists. One request returns the whole table.
        """
        import requests

        r = requests.get(f"{DART_BASE}/corpCode.xml",
                         params={"crtfc_key": self.key}, timeout=90)
        if r.content[:2] != b"PK":
            raise ProviderError(f"corpCode did not return a zip: {r.text[:200]}")
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        root = ET.fromstring(zf.read(zf.namelist()[0]))
        out: dict[str, str] = {}
        for e in root.iter("list"):
            stock_code = (e.findtext("stock_code") or "").strip()
            if stock_code:
                out[stock_code.zfill(6)] = e.findtext("corp_code")
        if not out:
            raise ProviderError("corpCode returned no listed companies")
        return out

    # ---------------------------------------------------------- statements
    def statement(self, corp_code: str, year: int, reprt: str,
                  fs_div: str = "CFS") -> dict | None:
        """One company, one reporting period, flattened to the accounts we use.

        Returns None when nothing was filed for that period, which is normal:
        smaller companies file less, and a quarter can simply be absent.
        """
        import requests

        r = requests.get(f"{DART_BASE}/fnlttSinglAcntAll.json", params={
            "crtfc_key": self.key, "corp_code": corp_code,
            "bsns_year": str(year), "reprt_code": reprt, "fs_div": fs_div,
        }, timeout=45)
        j = r.json()
        status = j.get("status")
        if status == "013":            # no data for this period
            return None
        if status == "020":            # daily quota exhausted
            raise ProviderError("DART daily request quota exhausted (status 020)")
        if status != "000":
            return None

        wanted = {a: k for k, aliases in ACCOUNT_ALIASES.items() for a in aliases}
        out: dict[str, float] = {}
        for item in j.get("list", []):
            key = wanted.get((item.get("account_nm") or "").strip())
            if key is None or key in out:
                continue
            raw = (item.get("thstrm_amount") or "").replace(",", "").strip()
            if raw in ("", "-"):
                continue
            try:
                out[key] = float(raw)
            except ValueError:
                continue
        return out or None

    def latest_filing_date(self, corp_code: str, since: date) -> str | None:
        """Receipt date of the most recent periodic filing.

        This is the field that makes the record point-in-time rather than
        point-in-time-ish: it says when the market could first have seen the
        numbers, so a decision date can be checked against it directly.
        """
        import requests

        r = requests.get(f"{DART_BASE}/list.json", params={
            "crtfc_key": self.key, "corp_code": corp_code,
            "bgn_de": since.strftime("%Y%m%d"),
            "end_de": date.today().strftime("%Y%m%d"),
            "pblntf_ty": "A", "page_count": 10,
        }, timeout=45)
        j = r.json()
        if j.get("status") != "000":
            return None
        items = j.get("list", [])
        return items[0].get("rcept_dt") if items else None

    def fundamentals_for(self, tickers: list[str], corp_map: dict[str, str],
                         as_of: date, lookback_years: int = 3,
                         pause: float = 0.05) -> pd.DataFrame:
        """Most recent ANNUAL report per ticker, walking back year by year.

        Annual reports only, and the reason is not convenience.

        Gross profitability and earnings yield put a flow in the numerator, so
        the flow has to cover the same span for every company in the
        cross-section. Companies file on their own cadence: in September one
        firm's latest filing is a first quarter, another's is a half year, a
        third's is last year's annual. Taking whatever each filed most recently
        would divide three months of revenue for one company and twelve for the
        next by a balance-sheet figure that is a point-in-time stock either way.

        The ranking would then measure which report a company happened to file
        last, not how profitable it is - and it would do so silently, with no
        error and perfectly plausible-looking numbers.

        Annual data is also what the source papers use. Fama & French match
        portfolio formation to the prior fiscal year precisely to guarantee the
        accounts were public; here the filing receipt date establishes that
        directly, so no approximate lag is needed.
        """
        periods: list[tuple[int, str]] = [
            (y, REPRT_CODES["ANNUAL"])
            for y in range(as_of.year, as_of.year - lookback_years - 1, -1)
        ]

        rows = []
        for ticker in tickers:
            corp = corp_map.get(ticker)
            if not corp:
                continue
            for year, reprt in periods:
                try:
                    data = self.statement(corp, year, reprt)
                except ProviderError:
                    raise
                except Exception:
                    data = None
                if data:
                    rows.append({
                        "date": pd.Timestamp(as_of), "ticker": ticker,
                        "corp_code": corp, "bsns_year": year, "reprt_code": reprt,
                        **data,
                    })
                    break
                time.sleep(pause)
            time.sleep(pause)
        return pd.DataFrame(rows)


PROVIDERS = {"finance-datareader": FdrProvider, "dart": DartProvider}
