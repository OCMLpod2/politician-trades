# Politician trades pipeline (Oaklane global sleeve)

This pipeline crawls every House and Senate stock-trade filing (Periodic Transaction Reports
under the STOCK Act) from the official sources. It turns each filing into one row per trade,
matches every filer to a member of Congress, and flags late filings. It then tests whether
copying the trades would have made money.

## Where to run it

The Claude workspace cannot reach the House, Senate or Yahoo sites until an admin allows
them. Your own PC has no such limit when you run Python yourself, so the quickest start is
to run it there.

1. Install Python 3.11 or later. Then, in this folder, run:
   `pip install -r requirements.txt`
2. Run `python run.py probe`. Every source should show OK.
3. Do a small test year first:
   `python run.py crawl-house --years 2026`
   `python run.py build`
   Open `data/out/politician_trades.xlsx`, sheet `Parse_Report`. Check that most filings
   have trades, and that the `no_amount` and `no_ticker` counts are low. Send me
   10 to 20 PDFs that look wrong (they are cached in `data/cache/house/pdf/`), and I will
   tune the parser before the full run.
4. Run the full history:
   `python run.py crawl-house --years 2013-2026`
   `python run.py crawl-senate --since 01/01/2012`
   `python run.py build`
   `python run.py prices`
   `python run.py backtest`

The crawler waits 1 second between requests, so the full House history takes several
hours. This is a rough estimate, because the number of filings per year is not known until
the index is read. Every stage keeps a cache and continues from where it stopped, so you
can stop it and start it again at any time.

## What you get (in `data/out/`)

| File | Contents |
|---|---|
| `politician_trades.xlsx`, sheet Trades | One row per trade: filer, bioguide ID, party, state, district, owner (self, spouse, joint, dependent), asset as filed, ticker, transaction type, transaction date, notification date, disclosure date, dollar range, deadline, days late, late and severely-late flags, and a link to the source filing |
| sheet Official_Profiles | For each official: total trades, distinct tickers, most-traded tickers, disclosed volume at the top of each range, on-time rate |
| sheet Quarterly_Activity | Purchases and sales for each official, by quarter |
| sheet Parse_Report | Results for each filing: trades found, scanned or not, rows with no amount or no ticker, errors |
| `backtest_results.xlsx` | Event study and calendar-time results, by group, against the pass bar |
| `trades.parquet`, `events_*.parquet` | The same data in Parquet format, for further work |

`data/US_Lawmaker_Committee_Map.xlsx` holds the lawmaker, committee and sector map.
Run `python run.py map` to refresh it. This step needs git.

## Late-filing rule

A filer must report a trade by whichever comes first: 30 days after they are notified of
the trade, or 45 days after the trade. House filings show the notification date. Senate
electronic filings do not, so for the Senate only the 45-day limit can be applied, and
some late Senate filings will not be flagged. "Severely late" means more than 30 days
past the deadline. This threshold is our own choice, not a legal term.

## Test rules (fixed before we see any results)

- Each trade is bought or sold at the close of the first trading day after the disclosure
  date, never on the date of the trade itself.
- Returns are measured over 21, 63, 126 and 252 trading days. Each return is compared with
  SPY, and also with a market model that uses the stock's beta from the year before entry.
- Each trade pays 50 basis points of round-trip cost.
- t-statistics are clustered by the month of entry.
- A calendar-time portfolio holds each trade for 126 days, equally weighted and also
  weighted by the dollar amount disclosed. Its alpha has Newey-West standard errors.
- The test covers these groups: all trades, party leaders, chairs and ranking members,
  committee-relevant trades (the member sits on a committee that has a Direct link to the
  stock's sector), trades of $250k and above, late filers, trades in the member's own
  account, each party, and each chamber. Sales are tested separately.
- To pass, a group must have alpha above zero after costs and a t-statistic above 3, and
  the alpha must have the same sign in 2013 to 2019 as in 2020 onwards.

## Known gaps

- Scanned paper filings are flagged but not read. OCR is the next step, and your PC
  already has an OCR stack for it.
- Yahoo has no prices for most delisted stocks, so the backtest has survivorship bias.
  The tickers it could not price are listed in `data/prices/unpriced_tickers.json`. Replace
  Yahoo with FactSet or another source to close this gap.
- Sectors come from Yahoo's classification mapped to GICS names, which is close to GICS
  but not exact. Replace these with FactSet GICS codes.
- Only stock trades go into the backtest. Options, funds, bonds and other assets are kept
  in the trades table but left out of the test.
- Executive-branch officials file OGE Form 278-T, which this pipeline does not crawl yet.

## Tests

Run `python -m pytest -q tests`. The suite has 19 tests: the parsers are tested on real
House filing text and on synthetic PDFs, and the backtest is tested for look-ahead bias,
for detection of a planted signal, and for false positives on random data.
