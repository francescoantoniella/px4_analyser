# PX4 Flight Log Analyser — CLAUDE.md

This file is written by Claude (Sonnet 4.6) for Claude working in Cursor.
It describes the architecture, intent, and conventions of this project.

---

## What this is

A web-based interactive flight log analyser for PX4 VTOL aircraft (quadplane).
It parses `.ulg` (ULog) binary log files **or pre-converted `.parquet` files**,
extracts time-series data, and presents a multi-panel diagnostic dashboard
aimed at control loop analysis and tuning.

The primary user is an Italian physicist / UAV engineer with a PhD,
working on a custom VTOL quadplane called **RADON-X**.
He understands control theory, signal processing, and PX4 internals deeply.
Do not oversimplify. Be precise and technical.

---

## Architecture

### File layout

```
server.py           — Python HTTP server (stdlib + pyulog + numpy + scipy + pandas + pyarrow)
ulg2parquet.py      — ULG → Parquet converter (standalone, importable)
index.html          — Single-file frontend (Chart.js, Plotly, vanilla JS, no build step)
build.bat           — Windows PyInstaller build → dist/px4_analyser.exe
```

No framework. No bundler. No node_modules. Keep it that way.

### Two input paths

```
.ulg file  →  POST /upload  →  server extracts FW windows, computes all metrics → JSON
.parquet   →  POST /upload  →  server loads via load_parquet(), computes metrics → JSON
```

Both paths produce the same JSON response. The Parquet path is 10–50× faster
and is the preferred workflow for repeated analysis of the same log.
The server detects the file type by extension.

### Data flow

```
file (ulg or parquet)
  → POST /upload (multipart)
  → server.py: load() → extract_fw_phase() → compute_all() → to_json()
  → JSON response: { raw, ctrl, metrics, params }
  → index.html: loadData() → all panel render functions
```

### JSON structure (served by server.py)

```
raw:
  meta:        { duration, log_name, source_format, fw_windows: [{t0,t1}] }
  attitude:    { t, roll, pitch, yaw }                  — degrees
  attitude_sp: { t, pitch_sp, roll_sp }                 — degrees
  ang_vel:     { t, p, q, r }                           — deg/s
  rates_sp:    { t, p_sp, q_sp, r_sp }                  — deg/s
  airspeed:    { t, ias, tas }                          — m/s
  tecs:        { t, alt_sp, alt_filt, alt_err,
                 thr_sp, thr_integ,
                 pitch_sp, pitch_integ,
                 hr, hr_sp,
                 te_error, ed_error,
                 true_airspeed_filtered, true_airspeed_sp }
  actuators:   { t, aileron, elevator, rudder, throttle }   — [-1,1]
  vtol:        { t, rw_mode }                           — 0=FW, 1=MC
  position:    { t, x, y, z, vz }                       — NED metres, vz=climb rate
  wind:        { t, wspeed_n, wspeed_e, wspeed }         — m/s
  gps:         { t, jamming_state, jamming_indicator }
  battery:     { t, voltage, current, remaining, discharged_mah }

ctrl:
  act0:        { t, aileron, elevator, rudder, throttle }   — actuator_controls_1 (FW)
  act1:        { t, roll_mc, pitch_mc, yaw_mc, thrust_mc }  — actuator_controls_0 (MC)
  rates:       { t, p, q, r }                           — deg/s
  rates_sp:    { t, p_sp, q_sp, r_sp }                  — deg/s
  rcs:         { t, pitch_integ, roll_integ, yaw_integ } — rate_ctrl_status

metrics:
  trim:        { pi_trim, pi_std, N_trim, elev_trim, pitch_trim }
  pitch_loop:  { rmse_qr, rmse_pitch, corr_qr, phase_lag_ms }
  phugoid:     { alt_err_std, T_dom, PSD_dom, tau_decay_est }
  roll:        { corr_ail_yr, corr_rud_ail, yr_err_mean, yr_err_std }
  energy:      { P_level_W, I_level_A, RC_max_est }
  gps:         { jam_pct, jam_indicator_mean }

params:        { FW_PSP_OFF, FW_PR_FF, FW_P_TC, FW_RLL_TO_YAW_FF,
                 FW_T_THR_DAMP, FW_T_ALT_TC, FW_T_SPDWEIGHT,
                 FW_T_CLMB_MAX, FW_T_SINK_MAX, FW_T_CLMB_R_SP,
                 FW_T_RLL2THR, FW_THR_CRUISE, FW_THR_MAX, FW_THR_MIN,
                 FW_PR_P, FW_PR_I, FW_R_TC, FW_RR_FF, ... }
                — all PX4 params as { key: float }
```

All timestamps are **relative seconds from FW phase start** (t=0 at first FW sample).
Downsampling: STEP=2 for time-series display (≈10 Hz from 20 Hz raw).
Metrics are computed on full-resolution data before downsampling.

### Frontend state (index.html globals)

```javascript
RAW         — raw flight data (see above)
CTRL        — control data
METRICS     — pre-computed metrics
PARAMS      — PX4 parameters dict
DURATION    — FW phase duration in seconds
tStart      — current selection start (seconds)
tEnd        — current selection end (seconds)
enabledSet  — Set of signal IDs active in time series
rightSet    — Set of signal IDs on Y2 axis
charts      — { id: Chart } — all live Chart.js instances
LOGS        — array of loaded log objects (for multi-log comparison mode)
```

---

## Panel layout

The UI is organised in **tabs**, each dedicated to one analysis domain.
Switching tabs does not reload data — it shows/hides pre-rendered panels.

### Tab 1 — Panoramica (Overview)

- Time series panel (`tsChart`): dual Y axis, VTOL phase markers,
  signal selector sidebar with checkboxes, drag-to-zoom
- Parameter table: all relevant PX4 params with current values
- KPI bar: trim score, pitch RMSE, alt_err std, GPS jam%, battery
- VTOL phase timeline bar (FW/trans/MC coloured segments)

### Tab 2 — Loop di Pitch

Three sub-panels side by side:

**2a. Rate loop** (`rateChart`):
- Scatter: q_actual vs q_SP, coloured by time
- Overlay: ideal 1:1 line
- Stats box: RMSE, corr, phase lag

**2b. FRF elevatore → pitch rate** (`frfGainChart`, `frfPhaseChart`, `frfCohChart`):
- Bode plot: gain (dB) and phase (deg) vs frequency (Hz, log scale)
- Coherence γ² subplot
- Plotly used here (log axis, multi-subplot) — import from CDN
- Frequency range: 0.05–8 Hz
- Reference lines: f_crit = 1/(4τ_delay), bandwidth estimate
- Comparison overlay: second log in different colour if LOGS.length > 1

**2c. PSD errore pitch rate** (`psdRateChart`):
- Welch PSD of (q − q_SP) in straight flight segments (|roll| < 5°)
- Peak markers with frequency labels
- Alert if peak > 1 Hz (rate loop near limit)

### Tab 3 — Loop TECS / Fugoide

**3a. Serie temporale fugoide** (`phugoidTsChart`):
- alt_err grezzo (grey) + componente filtrata <0.08 Hz (blue)
- Butterworth 2nd order lowpass
- thr_sp overlay on Y2 axis

**3b. PSD fugoide** (`phugoidPsdChart`):
- Welch PSD of alt_err, pitch, hr, thr_sp (all normalised)
- Logarithmic frequency axis, 0.005–0.5 Hz
- Vertical marker at f_phugoid
- Comparison mode: two logs overlaid

**3c. FRF throttle → alt_err** (`frfTecsChart`):
- Bode plot (Plotly): throttle as input, alt_err as output
- Frequency range: 0.005–0.3 Hz
- Phase reference: −90° line (quadrature = neutral damping)
- Coherence subplot

**3d. TECS state panel** (`tecsStateChart`):
- Time series: thr_integ, pitch_integ, alt_err, hr_sp
- Segment colouring: trim / climb / descent / turn
- Annotation: mean thr_integ in each segment

### Tab 4 — Roll / Coordinazione

**4a. FRF aileron → yaw rate** (`frfRollChart`):
- Bode plot: adverse yaw frequency response
- Coherence subplot

**4b. Coordinazione** (`coordChart`):
- Scatter: yaw_rate_actual vs yaw_rate_expected (= g/V × tan(roll))
- Deviation = adverse yaw / sideslip
- Residual histogram

**4c. Throttle in virata** (`turnThrChart`):
- Time series: thr_sp, |roll|, vz
- Boxplot: thr distribution in straight vs turn segments
- Annotates: mean Δthr = thr_turn − thr_straight

### Tab 5 — Margine Statico / CG

**5a. Elevatore trim vs CG** (`marginChart`):
- Scatter: elev_trim vs CG delta (from multi-log comparison)
- Linear regression line + R² annotation
- NP estimate at x-intercept

**5b. Elevatore trim vs IAS** (static margin proxy):
- Scatter: elevator vs IAS coloured by time
- Slope annotation

**5c. FRF elevatore → pitch attitude** (`frfAttChart`):
- Bode plot: phase at 0.5 Hz annotated
- Comparison: multiple logs at same CG

### Tab 6 — Energia / CLMB_MAX

**6a. Stima CLMB_MAX** (`clmbMaxChart`):
- Scatter: vz (climb rate) vs Δthr_ff = thr_sp − thr_integ − thr_cruise
- Linear regression through origin: slope K
- Annotated result: CLMB_MAX_reale = (thr_max−thr_min)/K − SINK_MAX
- Colour by segment (climb / level / descent)
- Confidence interval shown as shaded band

**6b. thr_integ durante salita** (`thrIntegChart`):
- Time series of thr_integ, segmented by flight phase
- Highlight: mean thr_integ in climb segments (calibration quality indicator)
- Alert box: if mean_climb_integ > 0.02 → "CLMB_MAX sovrastimato"

**6c. Potenza e autonomia** (`powerChart`):
- Time series: P_electric = V×I, thr_sp
- Regression: P vs thr for level segments → P_max estimate
- RC_max estimate: (P_max−P_level)×η / (m×g)

### Tab 7 — Confronto Multi-Log

Drop zone for up to 6 log files (ulg or parquet).
Each loaded log gets a colour assignment.
All metric panels in the other tabs show overlaid data for all loaded logs.
Summary table: one row per log, all key metrics as columns.
Export button: download comparison as CSV.

### Tab 8 — Diagnosi AI

Calls `https://api.anthropic.com/v1/messages` with `claude-sonnet-4-20250514`.
Sends `computeSegmentStats()` output as structured prompt.
Response streamed in Italian.
Focus options: tutto / tecs / pitch / fugoide / coordinazione / clmb_max / margine.
API key entered once per session, stored in `window._ANTHROPIC_KEY`, never persisted.

---

## ulg2parquet.py — Log compaction module

This module is **standalone and importable**. It is used both as a CLI tool
and imported by `server.py` for the `/compact` endpoint.

### CLI usage

```bash
python ulg2parquet.py volo.ulg                    # same directory
python ulg2parquet.py *.ulg -o ./parquet/          # batch with output dir
python ulg2parquet.py volo.ulg -q                  # quiet (errors only)
```

### What it does

1. **Finds FW windows**: reads `vtol_vehicle_status` + `vehicle_status`,
   identifies armed FW phases (rw_mode=0, trans_mode=0, armed),
   adds 8 s margin post-transition, discards windows < 30 s.

2. **Extracts minimal topic set** at reduced rates:

   | Topic | Max Hz | Key fields |
   |---|---|---|
   | vehicle_angular_velocity | 50 | xyz[0,1,2] |
   | vehicle_rates_setpoint | 50 | roll, pitch, yaw |
   | actuator_controls_1 | 50 | control[0..3] |
   | vehicle_attitude | 20 | q[0..3] |
   | vehicle_attitude_setpoint | 20 | roll_body, pitch_body |
   | tecs_status | 10 | all relevant fields |
   | vehicle_local_position | 10 | x,y,z,vx,vy,vz,heading |
   | airspeed | 5 | indicated, true, confidence |
   | battery_status | 2 | voltage, current, remaining, discharged_mah |
   | vehicle_status | 2 | nav_state, arming_state, failsafe |
   | vtol_vehicle_status | 2 | rw_mode, trans_mode |
   | wind | 1 | windspeed_north, windspeed_east, beta_innov |
   | sensor_gps | 1 | jamming_state, jamming_indicator |
   | vehicle_imu_status | 1 | accel_vibration_metric |
   | estimator_status | 1 | filter_fault_flags |
   | rate_ctrl_status | 5 | rollspeed_integ, pitchspeed_integ, yawspeed_integ |

3. **Resamples** all topics onto a single time grid anchored to `tecs_status` (10 Hz)
   using linear interpolation.

4. **Writes Parquet** (zstd-9 compression) with flat column names `topic__field`.
   PX4 parameters saved as file metadata (JSON-encoded).
   FW windows saved as metadata.

5. **Typical size reduction**: 350 MB ULG → 10–20 MB Parquet (15–30×).

### load_parquet() API

```python
from ulg2parquet import load_parquet

topics, params, fw_windows = load_parquet('log_68_fw.parquet')

# topics: dict name → pandas DataFrame with timestamp_s + fields
thr   = topics['tecs_status']['throttle_sp'].values
pitch = topics['vehicle_attitude']['q[1]'].values

# params: dict of all PX4 parameters as strings
psp   = float(params['FW_PSP_OFF'])

# fw_windows: list of (t0, t1) in seconds
```

### server.py /compact endpoint

```
POST /compact   multipart: file=<ulg>
Response:       { filename, size_in_mb, size_out_mb, reduction_factor, fw_windows }
Side effect:    saves <basename>_fw.parquet alongside the ulg
```

The UI exposes a "Compatta log" button that calls `/compact` and then
automatically reloads the compacted parquet for display.

---

## server.py — endpoint reference

```
GET  /                     → index.html
POST /upload               → { raw, ctrl, metrics, params } (ulg or parquet)
POST /compact              → compact ulg → parquet, return stats
GET  /params               → all PX4 params from last loaded log
GET  /health               → { status: ok }
```

The server is single-threaded. All state is per-request (no global log cache).
This is intentional — the user loads one log at a time.
For multi-log comparison the frontend loads multiple logs sequentially
and merges the responses client-side.

---

## Analysis modules (server.py internal)

Each module is a pure function: `compute_xxx(topics, params) → dict`.
They are called by the main `compute_all()` function after loading.

### compute_trim(topics, params)
Selects level flight samples: |alt_err| < 1.5 m AND |hr| < 0.25 m/s AND IAS > 14 m/s.
Returns: pi_trim, pi_std, N_trim, elev_trim, pitch_trim.

### compute_pitch_loop(topics, params)
Resamples ang_vel and rates_sp to common grid.
Computes RMSE(q, q_sp), correlation, xcorr phase lag.
Welch PSD of error in straight segments (|roll| < 5°).
Returns: rmse_qr, rmse_pitch, corr_qr, phase_lag_ms, psd_peaks.

### compute_frf(u, y, fs, nperseg)
General FRF computation: CSD(u,y)/PSD(u) using scipy.signal.csd + welch + coherence.
Returns: f, gain_db, phase_deg, coherence.
Called by pitch FRF, TECS FRF, roll FRF with appropriate input/output pairs.

### compute_phugoid(topics, params)
Butterworth lowpass 0.06 Hz → filtered alt_err.
Welch PSD → dominant period and PSD value.
Hilbert envelope → tau_decay estimate.
Returns: alt_err_std, T_dom, PSD_dom, tau_decay_est.

### compute_clmb_max(topics, params)
Finds steady climb segments: vz stable ±0.2 m/s for ≥ 5 s, thr_integ rate < 0.001/s.
Extracts pairs (vz_i, Δthr_ff_i) where Δthr_ff = thr_sp − thr_integ − thr_cruise.
Linear regression through origin: K = Σ(vz×Δthr_ff) / Σ(vz²).
CLMB_MAX_est = (thr_max − thr_min) / K − SINK_MAX.
Returns: K, CLMB_MAX_est, R2, N_points, points_list.

### compute_energy(topics, params)
Level flight mask: |vz_smooth| < 0.3 m AND IAS 15–21 m/s AND thr 0.15–0.55.
P_level = mean(V_bat × I_bat) at level.
RC_max_est = (P_level/thr_cruise − P_level) × 0.70 / (m×g).
Returns: P_level_W, I_level_A, V_bat_mean, RC_max_est.

### compute_roll(topics, params)
corr(aileron, yaw_rate): adverse yaw index.
yr_coord = g/V × tan(roll) × 180/π: expected yaw rate in coordinated flight.
yr_err = yr_actual − yr_coord: coordination error.
Returns: corr_ail_yr, corr_rud_ail, yr_err_mean, yr_err_std, beta_innov_std.

---

## Key helper functions (frontend)

```javascript
filterByTime(t, y)            → {t, y}  filtered to [tStart, tEnd]
interp1(srcT, srcY, dstT)     → array   linear interpolation
linRegress(x, y)              → {slope, intercept, r2}
linRegressOrigin(x, y)        → {slope, r2}        — forced through origin
computeFFT(y)                 → magnitude array (Hanning window, radix-2)
welchPSD(y, fs, nperseg)      → {f, psd}           — client-side Welch estimate
vtolMask(tArr)                → bool[]  true = FW phase
segmentMask(cond, minLen)     → bool[]  connected regions of length ≥ minLen
stats(arr)                    → {min, max, mean, std, p25, p75, p95}
dc(id)                        → destroy Chart.js chart by id
mkS(pos, title, color)        → Chart.js scale config object
mkBode(divId, f, gain, phase, coh, opts) → Plotly Bode diagram
```

For Bode plots always use `mkBode()` with Plotly (not Chart.js).
Plotly is imported from CDN (`plotly-2.26.0.min.js`).
Chart.js is used for all other plots.

---

## Chart conventions

- **Chart.js version**: 4.4.1 from cdnjs. Do not upgrade without testing.
- **Plotly version**: 2.26.0 from cdnjs. Used only for Bode / log-axis plots.
- All Chart.js charts: destroyed and rebuilt on `updateAll()`.
  Use `dc(id)` before creating. Assign to `charts[id]`.
- Scatter charts with connected lines: always set `showLine: true`.
- Dual Y axis: always set `yAxisID` on every dataset explicitly.
- Bode plots (Plotly): 3 subplots stacked — gain / phase / coherence.
  Shared x-axis (frequency), log scale, range [0.04, 10] Hz for rate loop,
  [0.004, 0.5] Hz for TECS/phugoid.
- Colour palette (consistent across all panels):
  - log66: `#185FA5` (blue)
  - log67: `#D85A30` (coral)
  - log68: `#1D9E75` (teal)
  - log65: `#888780` (grey)
  - additional logs: `#854F0B`, `#7F77DD`
- All axis labels include units: "Frequenza (Hz)", "Guadagno (dB)", "Fase (deg)",
  "Errore quota (m)", "Pitch rate (deg/s)", etc.

---

## Multi-log comparison workflow

1. User drops multiple files into the drop zone (Tab 7).
2. Frontend calls `/upload` for each file sequentially.
3. Each response is stored in `LOGS[i]` with its colour.
4. All panel render functions check `LOGS.length`:
   - If 1: render single-log view (current behaviour)
   - If > 1: render comparison overlays using LOGS array
5. Tab 7 summary table is always rebuilt after each load.
6. Log entries can be removed individually (× button).

---

## VTOL-specific notes

- **act1** = FW control surfaces: aileron[0], elevator[1], rudder[2], throttle[3]
  (`actuator_controls_1` in PX4 nomenclature)
- **act0** = MC motor mixing: roll[0], pitch[1], yaw[2], thrust[3]
  (`actuator_controls_0`)
- Static margin analysis on elevator is only meaningful in FW phase.
- `vtol.rw_mode`: 0 = fixed-wing, 1 = multicopter.
- Phase detection: `vtol_in_rw_mode=0` AND `vtol_in_trans_mode=0` AND `arming_state=2`.
- Minimum FW window for analysis: 30 s (shorter windows discarded).

---

## Conventions

- **Language**: UI labels and all user-facing text in Italian.
  Code, comments, variable names in English.
- **British spelling**: analyser, colour, calibration, behaviour.
- **Units**: always in axis labels — degrees, deg/s, m/s, metres, W, mAh.
- **No external dependencies** beyond Chart.js, Plotly (CDN) and
  pyulog, numpy, scipy, pandas, pyarrow (Python pip).
- **No localStorage** — all state is in-memory per session.
- **No framework, no bundler** — vanilla JS + Python stdlib only.
- **Downsampling**: STEP=2 for display (≈10 Hz). Metrics on full resolution.
- **FRF computation**: always use scipy.signal.csd + welch + coherence on server.
  Do not recompute FRF client-side (too slow for 50 Hz data).
  Send pre-computed FRF arrays in the JSON response under `raw.frf.*`.
- **Virtual environment**: `.venv/` in project root.
  Activate before running server.py or ulg2parquet.py.
  Dependencies in `requirements.txt`.
---

## Python dependencies

```
pyulog          # ULG reading
numpy           # arrays, FFT, signal processing
scipy           # welch, butter, csd, coherence, linregress
pandas          # DataFrames (used by load_parquet)
pyarrow         # Parquet read/write
```

Install: `pip install pyulog numpy scipy pandas pyarrow`

No other Python packages. stdlib only for HTTP server.

---

## Known issues / TODO

- [ ] Tab 5 (margine statico): multi-log regression for NP estimation
      needs at least 3 logs with different CG — add UI guidance.
- [ ] Tab 6 (CLMB_MAX): steady-climb segment detection is sensitive to
      fugoide contamination. With FW_T_THR_DAMP=0.10 the segments are
      short and noisy. Improve with a longer stability window (≥ 8 s) and
      |d(thr_integ)/dt| < 0.001/s filter.
- [ ] Plotly Bode: coherence threshold (γ² < 0.15) should grey out
      gain/phase points rather than removing them — preserves context.
- [ ] Parameter update mid-flight (MAVLink PARAM_SET) not captured in
      Parquet metadata. Add `parameter_update` topic extraction to
      ulg2parquet.py as a timestamped event table.
- [ ] GPS jamming pattern analysis: add autocorrelation of jamming_state
      to detect periodicity (suspected external source near Narni).
- [ ] PyInstaller build: Plotly adds ~15 MB to the bundle — verify
      that the CDN fallback works when bundled for offline use.

---

## Aircraft context (RADON-X)

Quadplane VTOL, 14.5 kg, 3 m wingspan, PX4 firmware, CG at −9 mm from reference.

**Confirmed findings (campagna aprile–maggio 2026)**:

- CG is near the neutral point (SM ≈ 0.06% MAC estimated from elevator trim regression).
  The rate loop provides active stabilisation. Do not move CG aft further.
- Optimal `FW_PSP_OFF` with corrected IMU alignment: **3.0–3.3°**
  (log_67/68 use 2.5° — pitch_integ residual +0.52 confirms ~0.6° short).
- `FW_PR_FF = 0.80`: peaks at 1.07/1.27 Hz eliminated vs 0.90. Do not increase.
- `FW_RLL_TO_YAW_FF = 0.30`: optimal confirmed. 0.20 = under-coordination,
  0.40 = rudder→pitch feedback at T=3.41 s.
- `FW_T_THR_DAMP = 0.10` in ALL logs: phugoid τ_decay ≈ 1375 s.
  Target: **0.40** → estimated τ_decay ≈ 208 s. HIGHEST PRIORITY.
- `FW_T_CLMB_MAX = 4.0` is miscalibrated: physical RC_max ≈ 2.4 m/s.
  CLMB_MAX=4.0 causes ~20% feedforward underestimate → thr_integ chronically
  positive in climbs → throttle transient on climb exit ("smotorata").
  Target: **2.4 m/s** — to be confirmed by yoyo calibration flight.
- `FW_T_SPDWEIGHT = 1.5` (log_68): throttle goes negative in turns.
  Cause: TECS interprets decreasing GS as excess kinetic energy.
  Target: **1.0**.
- `FW_T_CLMB_R_SP = 1.5 m/s` never changed: TECS never uses full climb
  authority. Target: **3.0 m/s** after CLMB_MAX is recalibrated.
- GPS jamming: external source near Narni, time-of-day correlated
  (afternoon/evening). EKF healthy throughout (filter_fault_flags=0).
- Phugoid period: T ≈ 51 s (all logs), ζ ≈ 0.006. Purely from THR_DAMP=0.10.
- Figure-8 mission circuit exists in log_65/66: two lobes NE/SW,
  incrocio at x≈−46m, y≈+81m (93m from HOME), max dist 660m.
  Suitable for yoyo CLMB_MAX calibration with ΔH=30–50m added.

**Planned calibration flight (prova yoyo)**:
- Use existing figure-8 mission, raise NE lobe by 30m
- Parameters: CLMB_MAX=2.4, SINK_MAX=2.4, CLMB_R_SP=3.0, THR_DAMP=0.40,
  SPDWEIGHT=1.0, ALT_TC=3.5, PSP_OFF=3.0
- Analysis: regress (vz, thr_sp−thr_integ−thr_cruise) → K → CLMB_MAX_real
- Success criterion: thr_integ ≈ 0 during climbs, R² > 0.95

**Pitch loop cascade theory** (for AI diagnosis context):
- Rate loop BW: ~2.5 Hz (τ_cl ≈ 65 ms with PR_FF=0.80)
- Attitude loop BW: ~0.40 Hz (FW_P_TC=0.40 s)
- TECS loop BW: ~0.04 Hz (FW_T_ALT_TC=4.5 s)
- Separation ratios: 6× (rate/att), 10× (att/TECS) — adequate
- Oscillation at T=3.41 s: TECS→attitude interaction, not rate loop
- Phugoid lives in TEE (total energy), not EDE — only THR_DAMP acts on it

---

*Last updated by Claude Sonnet 4.6 — May 2026*
