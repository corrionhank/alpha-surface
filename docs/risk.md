# Risk

What the book is exposed to, what moves it, what is coming up for what it holds, and what would
have offset it. Everything describes the book; nothing recommends a trade, and nothing on the page
can place one.

Code: valuation, categories, replay and hedges in `alphasurface.derive.portfolio`, bond math in
`alphasurface.derive.bonds`, books and imports in `alphasurface.present.book`, the page in
`alphasurface.present.risk`. Formulas: `docs/formulas.md` section 16.

## Positions

One book per signed-in user, saved to `data/portfolios.json`. Kinds: stock or ETF, equity or
index option, future, option on a future, bond or bill.

| Way in | Notes |
|---|---|
| Add | A dialog with the fields each kind needs. A blank multiplier takes the contract's usual size (100 for equity options, the exchange's for futures roots in `derive.portfolio.FUTURES`). |
| tastytrade | Reads open positions with marks from every account the login sees, read-only. The account number that comes back with each position is dropped before anything is stored. Importing again replaces the last import. Not offered on the demo account. |
| CSV | The template's columns, or a broker export with similar headers (Quantity, Exp Date, Strike Price, Call/Put, ...). OCC option symbols, `/ESZ6` contract codes and tastytrade futures option symbols are read from the symbol alone. Rows that cannot be read are listed, not stored. Loading a file replaces the last file's positions. |

Export downloads the book in the template's columns. Rows selected in the table can be removed.

## Pricing inputs

Per position, with where each came from shown in the table's Inputs column:

| Input | Source, in order |
|---|---|
| Spot | live tastytrade mark; last stored close; the imported mark |
| Option IV | solved from the contract's own live mark; the name's IV at the nearest listed expiry, IVx, VIX or VXN; 21-day realized vol |
| Dividend yield | tastytrade metrics (`feed.dividend_yield`), 0 when unknown |
| Beta to SPY | one year of daily returns; tastytrade's when there is no history (shown beside ours when they differ by more than 0.25); 1 for unknown equities, 0 otherwise |
| Rate sensitivity | bonds from duration and convexity; bond funds and Treasury futures from their slope on the 10-year yield |
| Sector | Yahoo's sector for a stock; Yahoo's sector weights for a fund, and for an index or index future through SPY, QQQ, IWM or DIA |

Futures and futures options price off the continuous contract's series and the front month's
live mark, not the exact month held. Futures options take the root's implied vol, not their own
mark. A position with no price is listed under the table and left out of every figure.

## Panels

| Panel | Contents |
|---|---|
| KPI strip | net and gross delta, SPY-weighted delta in SPY shares, gamma per 1% move, theta per day, vega per vol point, DV01, VaR and expected shortfall at 95% over the horizon, largest sector and effective sectors |
| Risk profile | book P&L against SPY's move over the horizon, now and after it, each position moved by its beta; the priced 1 and 2 SD moves marked |
| Stress grid | P&L after the horizon at SPY moves of -3 to +3 SD and IV scaled by 0.8, 1, 1.25 and 1.5; parallel yield shifts of 25 to 100 bp |
| Exposure | dollar Greeks by sector, asset class, instrument, underlying or expiry bucket, a diverging bar for SPY-weighted delta, each group's share of the tail loss |
| Hedges | SPY, QQQ, IWM, /ES, /MES, TLT and the two largest sectors' SPDR ETFs: beta-neutral size, minimum-variance size fitted to the replay (a sector ETF to its sector's slice), the variance it removes and the book's ES after |
| Replayed P&L | histogram of today's book over the last 504 overlapping windows, VaR and ES marked, median, mean, spread, extremes, share of losing windows |
| Upcoming events | in the next 2 weeks, month or 3 months: earnings for names held (P&L at a 1 SD move priced through the report), ex-dividend dates (shares, short calls in the money), option expiries (their Greeks), key US releases (the whole book at SPY's 1-day SD) |
| Positions | every position with price, IV, value, open P&L, dollar Greeks, beta and inputs |

Horizon (1D, 1W, 1M) sets the profile, the grid, the replay windows and the hedges. The economic
calendar reaches about ten days ahead, so longer windows show earnings, dividends and expiries
only past that.

## Limits

- Replayed windows overlap, so 504 of them carry less information than 504 independent outcomes,
  and two years may hold no crisis. Implied vol is held where it is in the replay.
- The profile and grid move every position by its beta to SPY: no idiosyncratic moves, no skew.
- Bond risk is a parallel shift at each bond's maturity on the Treasury curve; no credit spread.

*2026-10-12: Risk page added.*
