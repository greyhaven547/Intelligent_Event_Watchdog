# ADR 0003: Layered detection (rolling statistics plus Isolation Forest)

**Status:** Accepted (implemented in `src/event_watchdog/detection/`)

## Context
The brief asks for anomaly or spike detection "using AI logic". Fixed thresholds either miss slow degradation or page on harmless blips. Detection must be explainable and must not alert on traffic changes alone.

## Decision
Score every completed window per service with two detectors behind one `Detector` interface (swappable; tests swap in a stub).

1. **Statistical detector** on the error ratio (errors / total), with three rules:
   - **Spike:** robust z-score `(ratio - baseline) / sigma`.
   - **Drift:** an EWMA (exponentially weighted moving average) of recent windows, to catch slow ramps before any single window looks extreme.
   - **Novelty:** errors whose signature was first seen within the last 10 minutes (`novel_errors`). The raw "new signature" count only exists in the single window where a signature first appears, so it could never meet the persistence rule below; `novel_errors` stays high while a new failure keeps happening.
2. **Isolation Forest (scikit-learn)**, trained per service on recent clean windows, with features: error ratio, error count, log request volume, p95 latency (filled with the training median when absent) and novel errors. It reports the three features that deviate most from the service's normal.

**Baseline:** the expected error ratio is the **pooled** rate of the clean history (sum of errors / sum of requests), not the median of per-window ratios. For low-volume services most windows have 0 errors, so the median is 0 and every 1-error window looked like a spike; in a 24-hour check this was the main source of false anomalies. `sigma` is the larger of the robust spread (1.4826 × MAD) and the binomial sampling noise for this window's request count, so small windows are judged with appropriate tolerance.

**Combining:** a window is flagged if the statistical detector fires, or the Isolation Forest fires **and** the error ratio is at least 2 sigma above baseline or novel errors are present. A pure traffic surge therefore never counts. The method that fired (`stats`, `iforest`, `both`) is recorded.

**Persistence:** an anomaly is written only after **N consecutive flagged windows**; later flagged windows extend the same anomaly. N depends on window size, because short windows hold few requests and are noisier:
- 60 s windows: **N = 2** (`WATCHDOG_CONSECUTIVE_WINDOWS`).
- 5 s demo windows: **N = 3** (`WATCHDOG_DEMO_CONSECUTIVE_WINDOWS`).
These are starting values. Measured at 60 s windows on evaluation seeds 1 to 4 (4 simulated days, 40 incidents; `WATCHDOG_CONSECUTIVE_WINDOWS=N uv run watchdog eval --out <folder>`):

| N | Alerts | False alerts | Precision | Incidents caught | Average delay |
|---|---|---|---|---|---|
| 1 | 504 | 463 | 8.1% | 35 of 40 | 115 s |
| **2 (current)** | 95 | 47 | 50.5% | 40 of 40 | 172 s |
| 3 | 51 | 3 | 94.1% | 40 of 40 | 253 s |
| 4 | 45 | 0 | 100.0% | 37 of 40 | 303 s |

The value has not been changed on these results. Whoever picks a new N from this table should confirm it on seeds that are not in it.

**Avoiding training on anomalous data:**
1. The baseline and Isolation Forest training use only windows that were **not flagged**, so an incident never becomes the new normal (tested: a 60-window incident stays flagged to the end).
2. No scoring until a service has `min_history` clean windows; no Isolation Forest until `iforest_min_train`.
3. Novelty only counts once a service has `min_history` + 10 minutes of history, so its ordinary error types are already known.
4. `contamination` stays small (1%) because the training set is already cleaned, and the model is retrained every 60 windows so it follows slow, benign change.

**Comparison baseline:** a fixed error-rate threshold that fires on every breach (`fixed_threshold_flag`), for evaluation only.

**The LLM never makes detection decisions.**

## Default thresholds and why

| Setting | Default | Reason |
|---|---|---|
| `z_threshold` | 4.0 | A spike must be far outside normal noise; 4 sigma keeps false spikes rare across 5 services × 1440 windows a day. |
| `ewma_alpha` | 0.3 | Remembers roughly the last 5 windows: quick enough for a 30-minute ramp, smooth enough to ignore single noisy windows. |
| `ewma_threshold` | 3.0 | The EWMA is already smoothed, so 3 of its own sigmas is a strong signal. |
| drift also needs current z ≥ `z_threshold`/2 | 2.0 | Without this, the EWMA tail after a spike flagged recovered windows and created a second, false anomaly (caught by a test). |
| `min_delta` | 0.02 | Ignore changes smaller than 2 percentage points; below that, nobody should be paged. |
| `min_requests` | 5 | Windows with fewer requests are too small to judge a ratio. |
| `baseline_windows` | 60 | One hour of 60 s windows: enough to be stable, recent enough to follow the daily pattern. |
| `min_history` | 10 | Do not score until 10 clean windows exist. |
| `novelty_horizon_seconds` | 600 | A new error signature counts as novel for 10 minutes, long enough for N consecutive windows. |
| `min_novel_errors` | 2 | One novel error alone counts only if the error ratio is also up; two in a window count on their own. |
| `iforest_train_windows` | 240 | Four hours of clean 60 s windows. |
| `iforest_min_train` | 30 | Fewer points make an unstable forest. |
| `iforest_retrain_every` | 60 | Retrain hourly at 60 s windows; training is the expensive step. |
| `iforest_contamination` | 0.01 | Training data is already cleaned, so only ~1% should look odd. |
| `iforest_trees` | 100 | The scikit-learn default; stable scores. |
| `fixed_threshold` | 0.05 | A typical static "5% errors" alert rule, the baseline to beat. |

## Alternatives
- **Fixed thresholds only:** simple, but noisy and blind to drift. Kept as the baseline to beat.
- **Deep learning (LSTM or autoencoder):** more data and tuning than the time box allows, and harder to explain.
- **LLM-based detection:** not reproducible, costly, and poor at numeric judgment.

## Consequences
- Each anomaly can be explained: score, which rules fired, and the features that drove it.
- Detection delay is at least N windows: about 2 minutes at 60 s windows, about 15 s plus processing in demo mode.
- The Isolation Forest is a **secondary** signal in practice. Its cut-off is set by the rarest clean windows (error counts are small integers), and a value far outside the training range on one feature saturates at about the same score as the edge. In our measurements it fired on strong error spikes and new error types, not on traffic or latency changes alone. In the [evaluation](../eval-report.md) (seeds 1 to 4) it agreed with the statistics on 43 of 48 correct alerts, but the 15 alerts it raised alone were all false.
- Lines that arrive for an already-scored window are counted but the window is not re-scored.
- A permanent level shift stays flagged until someone acts (the baseline never absorbs flagged windows). That is intended for an MVP; v2 could add an explicit "accept new normal" action.

## Measured (24-hour simulated run, seed 42, 60 s windows; one development check, not the formal evaluation)
| | First version | After pooled baseline + novelty warm-up + cache |
|---|---|---|
| Labeled incidents detected | 10 / 10 | 10 / 10 |
| Benign noise events alerted | 0 / 8 | 0 / 8 |
| Anomalies not matching any labeled event | 42 | 8 |
| Scoring speed | 27 windows/s | 67 windows/s |
