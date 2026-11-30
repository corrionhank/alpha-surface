# Quant and Volatility Formula Reference

Calculation reference for every metric the app computes or displays, and for the protective put
study's performance stats. Each entry gives the formula and a short note. Math renders on the Docs
page (KaTeX) and on GitHub.

Every metric here is descriptive. It summarizes what has happened or what the market has priced.
None is a forecast or a signal.

## Notation

| Symbol | Meaning |
|--------|---------|
| $P_t$ | price (close) at time $t$ |
| $r_t$ | period return at $t$ (simple unless noted) |
| $\mu,\ \sigma$ | mean and standard deviation of returns |
| $R_f$ | risk-free rate (per period) |
| $S,\ K$ | spot and strike price |
| $T$ | time to expiry, in years |
| $r,\ q$ | risk-free rate, dividend yield (continuous, annual) |
| $\sigma$ | volatility (annualized, unless a per-period estimator) |
| $\Phi,\ \phi$ | standard normal CDF and PDF |
| $P$ | periods per year (annualization factor) |

Annualization factor $P$ (periods per year): daily $=252$, weekly $=52$, monthly $=12$,
1h RTH bars $=6.5\times252=1638$ (the value the app uses for hourly realized vol).
Volatility scales with $\sqrt{P}$, return with $P$.

---

## 1. Returns

$$r_t^{\text{simple}} = \frac{P_t}{P_{t-1}} - 1
\qquad
r_t^{\text{log}} = \ln\!\left(\frac{P_t}{P_{t-1}}\right)$$

Log returns are time-additive (used for volatility). Cumulative return over a window:
$\displaystyle \prod_t (1 + r_t^{\text{simple}}) - 1$.

CAGR (compound annual growth rate):

$$\text{CAGR} = \left(\frac{P_{\text{end}}}{P_{\text{start}}}\right)^{1/y} - 1
\qquad y = \text{years elapsed}$$

---

## 2. Historical / realized volatility (HV, RV)

Close-to-close, annualized. The standard estimator:

$$\sigma_{\text{ann}} = \sqrt{\frac{1}{N-1}\sum_{t=1}^{N}\left(r_t^{\text{log}} - \bar r\right)^2}\ \times\ \sqrt{P}$$

$n$-day HV uses the last $n$ log returns. This is the app's realized vol metric (with $P$
per the interval).

---

## 3. Implied volatility and option pricing

Black-Scholes-Merton (European, continuous dividend $q$):

$$d_1 = \frac{\ln(S/K) + (r - q + \tfrac{1}{2}\sigma^2)T}{\sigma\sqrt{T}}
\qquad d_2 = d_1 - \sigma\sqrt{T}$$

$$C = S e^{-qT}\Phi(d_1) - K e^{-rT}\Phi(d_2)
\qquad P = K e^{-rT}\Phi(-d_2) - S e^{-qT}\Phi(-d_1)$$

Put-call parity: $C - P = S e^{-qT} - K e^{-rT}$.

Implied volatility is the $\sigma$ that makes the BS price equal the market price. No closed
form, so solve numerically (Newton-Raphson using vega, or bisection).

Greeks:

$$\Delta_{\text{call}} = e^{-qT}\Phi(d_1)
\qquad
\Gamma = \frac{e^{-qT}\phi(d_1)}{S\,\sigma\sqrt{T}}
\qquad
\mathcal{V} = S e^{-qT}\phi(d_1)\sqrt{T}$$

$$\Theta_{\text{call}} = -\frac{S e^{-qT}\phi(d_1)\sigma}{2\sqrt{T}} - rKe^{-rT}\Phi(d_2) + qSe^{-qT}\Phi(d_1)
\qquad
\rho_{\text{call}} = KTe^{-rT}\Phi(d_2)$$

Vega is per $1.00$ of vol (divide by 100 for per vol-point). Theta per year (divide by 365 for per day).

IVx, as tastytrade publishes it (`market_metrics.ivx`; the app displays it and does not compute
it), is a VIX-style model-free 30-day implied variance from a strip of OTM options:

$$\sigma^2 = \frac{2}{T}\sum_i \frac{\Delta K_i}{K_i^2}\,e^{rT}\,Q(K_i)\ -\ \frac{1}{T}\left(\frac{F}{K_0} - 1\right)^2$$

$Q(K_i)$ is the mid price of the OTM option at strike $K_i$, $F$ the forward, $K_0$ the first
strike below $F$. $\text{IVx} = 100\,\sigma$, interpolated to a constant 30-day maturity.

Delta as probability (premium-selling shortcut): $\lvert\Delta\rvert \approx P(\text{ITM at expiry})$,
$16\Delta \approx 1\sigma$, $5\Delta \approx 2\sigma$, probability of touch $\approx 2\lvert\Delta\rvert$.

---

## 4. IV context metrics

IV Rank, where current IV sits in its 52-week range:

$$\text{IVR} = \frac{\text{IV} - \text{IV}^{52w}_{\min}}{\text{IV}^{52w}_{\max} - \text{IV}^{52w}_{\min}}$$

IV Percentile, fraction of the last year spent below current IV (steadier than IVR after a spike):

$$\text{IVP} = \frac{\#\{d \in \text{last }252 : \text{IV}_d < \text{IV}_{\text{now}}\}}{252}$$

Variance risk premium (VRP), implied minus realized. The premium sellers harvest:

$$\text{VRP} = \sigma_{\text{IV}} - \sigma_{\text{HV}}$$

Shown in context via its own percentile over trailing history.

---

## 5. Expected move

1-standard-deviation move to a horizon (the cone's half-width):

$$\text{EM}_{1\sigma} = S \cdot \sigma \cdot \sqrt{T}, \qquad T = \frac{\text{DTE}}{365}$$

ATM-straddle approximation: $\text{EM}_{1\sigma} \approx 0.85 \times \text{ATM straddle price}$.

Daily shortcut (why traders eyeball $\text{VIX}/16$): $\sqrt{252}\approx 15.87$, so the SPX
1-day expected move $\approx \dfrac{\text{VIX}}{16}\%$.

---

## 6. Skew and term structure

25-delta skew (put richness, crash insurance demand):

$$\text{skew}_{25\Delta} = \text{IV}(25\Delta\ \text{put}) - \text{IV}(25\Delta\ \text{call})$$

Risk reversal $= \text{IV}(25\Delta\ \text{call}) - \text{IV}(25\Delta\ \text{put})$ (sign-flipped convention).

Term-structure slope, contango (normal) vs. backwardation (fear):

$$\text{slope} = \text{IV}_{\text{back}} - \text{IV}_{\text{front}}
\qquad
\text{contango}\% = \frac{F_2 - F_1}{F_1}\times 100$$

For the VIX complex, $\text{VIX3M} - \text{VIX} > 0$ is contango.

---

## 7. Moving averages

Simple (SMA) and exponential (EMA):

$$\text{SMA}_n = \frac{1}{n}\sum_{i=0}^{n-1} P_{t-i}
\qquad
\text{EMA}_t = \alpha P_t + (1-\alpha)\,\text{EMA}_{t-1},\quad \alpha = \frac{2}{n+1}$$

Distance from an MA (regime/stretch): $\dfrac{P_t - \text{MA}_n}{\text{MA}_n}\times 100$ (e.g. price vs. 50/200-DMA).

---

## 8. Risk-adjusted performance

Used by the protective put study (`studies/protective_puts/metrics.py`).

Sharpe ratio (annualized), excess return per unit total vol:

$$\text{Sharpe} = \frac{\bar r - R_f}{\sigma_r}\,\sqrt{P}$$

Sortino ratio penalizes only downside deviation $\sigma_d$:

$$\text{Sortino} = \frac{\bar r - \text{MAR}}{\sigma_d}\sqrt{P}
\qquad
\sigma_d = \sqrt{\frac{1}{N}\sum_t \min(r_t - \text{MAR},\,0)^2}$$

Calmar $= \dfrac{\text{CAGR}}{\lvert\text{MaxDD}\rvert}$.

Maximum drawdown:

$$\text{MaxDD} = \min_{t}\left(\frac{P_t}{\max_{s\le t} P_s} - 1\right)$$

---

## 9. Statistics

Percentile rank, the context for any raw number:

$$\text{pctile}(x) = \frac{\#\{x_i < x\}}{N}$$

Z-score $z = \dfrac{x - \mu}{\sigma}$; the Screener's price spike is a move measured in daily
realized-vol units (`docs/scanner.md`).

---

## 10. Tail risk

Value at risk at confidence $\alpha$ is the $(1-\alpha)$ quantile of the loss distribution;
expected shortfall (CVaR) is the mean loss beyond it:

$$\text{CVaR}_\alpha = \mathbb{E}\big[\,L \mid L \ge \text{VaR}_\alpha\,\big]$$

Both are read off historical or simulated outcomes. No Gaussian parametric VaR: it
understates the tail.

---

## 11. Pot odds and edge

A defined-risk trade risking $R$ to make $W$ is a bet laid at $b = W/R$. The win rate that makes
it a coin flip in expectation depends on the payoff alone:

$$p^* = \frac{R}{R + W} = \frac{1}{1 + b}$$

This is the poker calculation: call $C$ to win a pot of $P$ and you need $C/(P+C)$ equity. Nothing
about the market or the underlying enters $p^*$. Expected value and edge follow:

$$\text{EV} = pW - (1-p)R \qquad \text{edge} = p - p^*$$

The two collapse into one identity, so a positive edge and a positive EV are the same statement:

$$\text{EV} = (R + W)\,(p - p^*)$$

Options quote the odds directly. A vertical of width $X$ sold for credit $c$ keeps $W = c$ and
risks $R = X - c$:

$$p^*_{\text{credit}} = \frac{X - c}{X} \qquad p^*_{\text{debit}} = \frac{d}{X}$$

So the credit as a fraction of the width is the market's own price of the spread finishing at max
loss. Bought instead for debit $d$, the payoff flips: $R = d$, $W = X - d$.

**The equity side.** $p^*$ is free, but $p$ has to be estimated, and Black-Scholes already supplies
one under the risk-neutral measure (section 3):

$$P(S_T > K) = \Phi(d_2) \qquad P(S_T < K) = \Phi(-d_2)$$

Evaluate it at implied vol and you recover the market's odds, which is why a fairly priced spread
has $p \approx p^*$ and no edge. Evaluate the same expression at realized vol instead and you get the
odds under the historical distribution. The gap between the two is the variance risk premium
(section 4): when $\sigma_{\text{IV}} > \sigma_{\text{RV}}$, the seller is laid better odds than the
risk warrants. Pot odds is the decision rule that VRP feeds.

Kelly gives the log-growth-maximizing stake for an edge:

$$f^* = \frac{pb - (1-p)}{b} = p - \frac{1-p}{b}$$

Full Kelly assumes $p$ is exactly right and punishes overestimation hard, so treat it as a ceiling
on size, not a target. Half-Kelly is the usual concession to the fact that $p$ is a guess.

---

---

## 12. Rich or cheap

The readings behind the vol screen and the symbol page (`derive.richness`). Each compares what
options cost now against the name's own history or against what the stock has done. Every
reading scores $+1$ (rich), $-1$ (cheap) or $0$; a missing input scores $0$ and is reported as
unknown. Descriptive: a statement about price against history, not a forecast.

Each reading but IV rank is taken at a tenor $\tau$ of 7, 30 or 90 calendar days (30 by default;
the vol screen switches between them). The tenor sets the realized window and the move test's
horizon $h$, and the tenor its term reading compares against:

| $\tau$ | $h$ (sessions) | term against | $\sigma_{\text{IV}}$ |
|---|---|---|---|
| 7 | 5 | 30 days | read off the per-expiry curve below |
| 30 | 21 | 90 days | tastytrade IVx |
| 90 | 63 | 180 days | read off the per-expiry curve below |

Below, 30, 21 and 90 stand for $\tau$, $h$ and the term's far tenor at the default.

**IV rank.** tastytrade's published 52-week IV rank of 30-day IV (section 4). It is the only
year-long rank stored, so it reads the same at every tenor:

$$+1 \text{ if } \text{IVR} \ge 0.50 \qquad -1 \text{ if } \text{IVR} \le 0.20$$

**IV against realized.** 30-day IV over 21-session close-to-close realized vol (sections 2, 4):

$$\rho = \frac{\sigma_{\text{IV}}}{\sigma_{\text{RV21}}} \qquad +1 \text{ if } \rho \ge 1.30 \qquad -1 \text{ if } \rho \le 0.95$$

Index IV has run about 1.2 times realized on average, so the rich threshold sits above the usual
premium. The gap $\sigma_{\text{IV}} - \sigma_{\text{RV21}}$ is also shown against its own history,
as the share of past days with a smaller gap, once 60 days of IV are stored.

**Expected move.** The 1 SD move priced to 30 calendar days (section 5), as a fraction of spot,
$m = \sigma_{\text{IV}}\sqrt{30/365}$, tested against the last 252 sessions: the share of
overlapping 21-session windows whose absolute log move beat it,

$$b = \frac{1}{N}\sum_t \mathbf{1}\!\left[\,\left|\ln\frac{P_t}{P_{t-21}}\right| > \ln(1+m)\right]
\qquad b^{*} = 2\,(1 - \Phi(1)) \approx 0.317$$

$b^{*}$ is what a fairly priced normal move would show. $+1$ if $b \le 0.20$ (moves rarely reached
what is priced), $-1$ if $b \ge 0.42$. Needs 60 windows.

**Term structure.** IV at 30 and 90 days from tastytrade's per-expiry IV, interpolated linearly in
total variance $w = \sigma^2 T$ between listed expiries and held flat past the ends:

$$\text{slope} = \sigma_{90} - \sigma_{30} \qquad +1 \text{ if slope} \le -1 \text{ pt} \qquad
-1 \text{ if slope} \ge +4 \text{ pts}$$

An inverted curve prices the near term rich; a very steep one prices it cheap against later
months. A slope inside half a point either way is described as flat. Without tastytrade, SPY's
curve is VIX9D, VIX, VIX3M and VIX6M at 9, 30, 93 and 186 days.

**Verdict.** The sum of the four scores: $\ge 2$ Expensive, $1$ Leaning rich, $0$ Fair, $-1$
Leaning cheap, $\le -2$ Cheap.

**By expiry.** Each listed expiry's IV against the curve through its two neighbors, linear in
total variance:

$$w_i^{*} = w_{i-1} + (w_{i+1} - w_{i-1})\frac{T_i - T_{i-1}}{T_{i+1} - T_{i-1}} \qquad
\sigma_i^{*} = \sqrt{w_i^{*}/T_i}$$

Flagged rich or cheap when $|\sigma_i - \sigma_i^{*}| \ge 1.5$ pts; an earnings date inside the
expiry is the usual reason. The 1 SD move to each expiry is $S\,\sigma_i\sqrt{T_i}$.

**By contract.** IV is Black-76 on the forward put-call parity implies (section 3), solved at the
mid, the bid and the ask. The smile at strike $K$ is what its neighbors imply: a quadratic in
$x = \ln(K/F)$ through up to three out-of-the-money strikes on each side, $K$ itself left out,
each weighted by $1/(\sigma_{\text{ask}} - \sigma_{\text{bid}})$, read at $x$. It needs two
neighbors on each side, so the last strikes of each wing are never flagged.

$$\text{rich if } \sigma_{\text{bid}} - \hat\sigma(K) \ge 0.5 \text{ pt} \qquad
\text{cheap if } \hat\sigma(K) - \sigma_{\text{ask}} \ge 0.5 \text{ pt}$$

So a mid off the curve inside its own spread is not flagged: the trade would have to cross it.
Out-of-the-money contracts only; in the money a quote is mostly intrinsic, wide, and on an American
option carries early-exercise value that a European model reads as extra vol. Against realized,
each contract also shows $\sigma_K - \sigma_{\text{RV21}}$ in points.

**Per expiry summary.** ATM IV is the smile read at $x = 0$; the 1 SD move to expiry
$S\,\sigma_{\text{ATM}}\sqrt{T}$, beside the straddle at the strike nearest the forward (a
straddle costs about 0.8 of the 1 SD move, $\sqrt{2/\pi}$).

*2026-07-10: initial formula reference.*
*2026-07-13: section 11, pot odds.*
*2026-10-08: trimmed to what the code computes (range estimators, technical indicators, beta, Breeden-Litzenberger removed).*
*2026-11-28: section 12, rich or cheap; the regime flag, contract metrics, simulation, surface, portfolio, fair value and mispricing sections went with their pages.*
