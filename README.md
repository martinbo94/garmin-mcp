# garmin-mcp

Personal running coach MCP server. Plan workouts, push them to Garmin
Connect, pull activity history into a local cache, and reason about
training data through Claude.

Built around Marius Bakken's Norwegian threshold method (sub-threshold-
focused training). The framework, HR zones, and per-activity analysis are
exposed as MCP resources so Claude acts as a coach with consistent priors
across sessions.

## Get started

### What you need

- Garmin Connect account (MFA supported)
- Claude Desktop ([download](https://claude.ai/download)) **or** Claude Code CLI

Nothing else: the setup script installs git, Python and the dependencies.

### Install

**Mac** — open **Terminal** (search "Terminal" in Spotlight) and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/martinbo94/garmin-mcp/main/setup.sh | bash
```

**Windows** — open **PowerShell** (search "PowerShell" in the Start menu) and paste:

```powershell
irm https://raw.githubusercontent.com/martinbo94/garmin-mcp/main/setup.ps1 | iex
```

The script:

1. Installs git if it is missing (Mac: Apple's Command Line Tools, a dialog
   asks you to click Install; Windows: via winget) and downloads the repo to
   `garmin-mcp` in your home folder.
2. Installs [uv](https://docs.astral.sh/uv/), which downloads Python 3.12 into
   the project's `.venv` along with the dependencies. No admin rights, and it
   leaves any other Python on the machine alone.
3. Asks for your Garmin email and password (the password is hidden while you
   type) and saves them to `.env` in the repo folder, readable only by you.
4. Logs in to Garmin (asking for an MFA code if enabled) and caches the tokens.
5. Registers the server with Claude Desktop, and with Claude Code if it is installed.

Every step skips what is already done, so the same command also updates an
existing install. From inside a clone you can run `bash setup.sh` (Mac) or
`powershell -ExecutionPolicy Bypass -File setup.ps1` (Windows) instead.

After setup finishes:
1. Quit Claude Desktop completely and open it again (Mac: Cmd+Q; Windows:
   right-click the Claude icon by the clock and choose Quit)
2. Start a new chat and say **"Let's set up my profile"**

### Good to know

- **Claude Desktop (or Claude Code) on a computer only.** The server runs on
  your own machine, so it is not available in Claude on your phone or on
  claude.ai in a browser.
- **The computer must be on** when you use it; nothing runs in the cloud.
- **If the Garmin login fails**, the setup says why and what to do. A wrong
  password makes the next run ask for the login again. Garmin also blocks
  logins for a while after too many attempts: then wait 15–30 minutes and
  paste the same command again. It picks up where it stopped.
- **To update** later, paste the same command again.

## Architecture

```
┌─ Claude (Desktop / Code / API) ───────────────────────────────┐
│                                                               │
│  ┌─ garmin-mcp (this repo) ────────────────────────────────┐  │
│  │                                                         │  │
│  │  GARMIN WRITE   create / schedule / reschedule /        │  │
│  │                 swap / delete workouts                  │  │
│  │                                                         │  │
│  │  ACTIVITY DATA  sync from Garmin → SQLite cache         │  │
│  │                 weekly_retrospective, list_activities,  │  │
│  │                 activity_breakdown, query_activity_cache│  │
│  │                                                         │  │
│  │  ANALYSIS       progress / PRs / form / elevation /     │  │
│  │                 training_load (ACWR+deload) / taper     │  │
│  │                                                         │  │
│  │  WELLNESS       morning_check_in (readiness: HRV/RHR/   │  │
│  │                 sleep, drift, illness), sleep-vs-perf   │  │
│  │                                                         │  │
│  │  CALCULATORS    pace, intervals, heat (dew-point),      │  │
│  │                 weather (Open-Meteo), GPX race pacing   │  │
│  │                                                         │  │
│  │  PLAN           get / save / materialize /              │  │
│  │                 compare_vs_actual                       │  │
│  │                                                         │  │
│  │  RESOURCES      coach://user_profile                    │  │
│  │  (markdown)     coach://training_philosophy             │  │
│  │                 coach://classification                  │  │
│  │                 coach://plan_design                     │  │
│  └─────────────────────────────────────────────────────────┘  │
└───────────────────────────────────────────────────────────────┘
                            │
                            ▼
                    Garmin Connect
              (workouts, calendar, gear,
               activity history, HRV/sleep)
```

Everything flows through Garmin Connect — no Strava account required.
A local SQLite cache sits between Garmin and Claude so weekly analysis
doesn't re-hit the API on every query.

## Setup details

### Manual setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# edit .env with your Garmin credentials
```

**Claude Desktop** — add to
`~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "garmin-mcp": {
      "command": "/absolute/path/to/garmin-mcp/.venv/bin/python",
      "args": ["/absolute/path/to/garmin-mcp/server.py"]
    }
  }
}
```

**Claude Code** — run once:

```bash
claude mcp add -s user garmin-mcp -- \
  <repo>/.venv/bin/python <repo>/server.py
```

### First-time setup in Claude

Restart Claude, then in a fresh session:

```
# Verify the server is registered and healthy
> test garmin connection

# Pull activity history into the local cache (syncs last 12 weeks by default)
> sync my activities

# To sync more history (e.g. a full year):
> sync my activities for the last 52 weeks

# Set up your training profile — Claude walks you through it
> Let's set up my profile
```

The profile setup (`user_profile_status` → `init_user_profile`) takes
max HR (required) plus optional HR zone ceilings, LT1/LT2, VO2max, weight,
and race PRs. Only max HR is required — everything else can be skipped and
added later. (There's no fixed "athlete type" — the limiter, if known, is
recorded as a revisable note; see `coach://plan_design`.)

If you prefer to hand-write the profile instead:

```bash
cp coach_data/examples/user_profile.example.md coach_data/user_profile.md
# Edit to fill in your own values
```

Both `coach_data/user_profile.md` and `coach_data/plan.json` are
gitignored — they hold personal data and never leave your machine.

### Garmin auth

The setup script handles authentication interactively and caches tokens to
`~/.garminconnect`. After the first run, the MCP logs in automatically
from the token cache — no password or MFA code needed again until the
refresh token expires (typically several months).

**MFA is supported.** If your Garmin account has two-factor
authentication enabled, the setup script will prompt you to enter the code
once. Subsequent logins use the cached token automatically.

Garmin rate-limits login attempts aggressively. You may see `429`
warnings on cold start — the library retries automatically and this is
normal.

## What's in the repo

```
server.py                       # MCP entrypoint — all tools + resources
garmin_sync.py                  # Garmin cache (SQLite), sync, weekly_summary, wellness
plan.py                         # plan.json I/O + compliance comparison
gpx_analysis.py                 # GPX course parsing + grade-adjusted race pacing
requirements.txt
setup.sh / setup.ps1            # one-command install (Mac / Windows)
setup_helper.py                 # setup's second half: .env, Garmin login, Claude registration
.env.example                    # credential template
.env                            # your secrets (gitignored)
coach_data/
  workout_classification.md           # activity classification rules → coach://classification
  training_philosophy.md      # Bakken framework             → coach://training_philosophy
  plan_design.md               # planning guide              → coach://plan_design
  user_profile.md             # YOUR values (gitignored)     → coach://user_profile
  plan.json                   # YOUR active plan (gitignored)
  cache.db                    # SQLite activity cache (gitignored)
  examples/
    user_profile.example.md   # profile template
    plan.example.json         # sample 1-week Bakken plan structure
```

The framework docs (`workout_classification.md`, `training_philosophy.md`,
`plan_design.md`) and all code are committed and shareable. Your HR
zones, plan, and cached activities live alongside them but stay out of
git.

## MCP tools

### Workout creation (Garmin write)

| Tool | What it does |
|---|---|
| `test_garmin_connection` | Verify login works |
| `list_workout_templates` | Library of saved workouts |
| `get_workout_template` | Full structure of one template |
| `create_continuous_run` | Easy / long / tempo (single-step) |
| `create_interval_workout` | Threshold / VO2 / structured intervals |
| `update_workout` | Edit a template in place (name, description or full step structure) — keeps workout_id, so scheduled instances follow |
| `delete_workout_template` | Remove a template |
| `cleanup_workout_templates` | Delete templates no future schedule references (dry-run default; only touches templates this MCP created — hand-made ones are never deleted) |

### Scheduling

| Tool | What it does |
|---|---|
| `list_scheduled_workouts` | Calendar between two dates |
| `schedule_workout` | Put a template on a date |
| `unschedule_workout` | Remove from calendar |
| `reschedule_workout` | Move to a new date |
| `swap_scheduled_workouts` | Swap two dates' workouts |

### Activity sync + analysis

| Tool | What it does |
|---|---|
| `sync_activities` | Pull new activities + HR streams + laps + recent wellness into the cache |
| `list_activities` | Flat, filterable activity list (date, start time, distance, HR, pace, classification) |
| `query_activity_cache` | Read-only SQL SELECT against the local cache for custom analysis |
| `activity_breakdown` | One activity's lap classification, per-rep analysis, and time measured against the profile's bpm anchors (sub-threshold band / hard cap / LT2) — session category judged on seconds at intensity, not momentary HR peaks; races auto-flagged |
| `hr_time_in_buckets` | Time in custom bpm ranges (e.g. 175-180, 181-185, …) for one activity, whole session or work reps only |
| `update_activity` | Edit a completed activity's title/description on Garmin Connect (pin session context — treadmill, heat, illness — where every later reader finds it) |
| `weekly_retrospective` | Per-week volume/sessions/time-in-zone (running and cross-training reported separately), single week or a range, optionally with plan compliance (`with_compliance`) |
| `progress_report` | Track one session type's HR/pace trend over time |
| `detect_personal_records` | Scan cached runs for PRs at common distances |

### Form & terrain

| Tool | What it does |
|---|---|
| `running_form_trends` | Cadence, ground contact, ground-contact balance, vertical oscillation, vertical ratio, stride length, power and respiration trends over the whole cache — split `by_classification`, because form metrics are pace-dependent and a pooled average describes the session mix, not the runner |
| `performance_condition` | Garmin's "ytelseskondisjon" for one session: the number that pops up 6-20 min in, its full time course, per-quarter shape, and per-lap means (where an interval session's rep-to-rep decay shows). `activity_breakdown` also carries the first/last/change summary |
| `weather_performance` | Conditions at each run (Open-Meteo ERA5 at the GPS start, cached on sync; `sync_activities(backfill_weather=True)` for history) vs performance condition, feel and RPE — by temperature bin, wet/dry, rank correlations. Descriptive, with the season caveat built in |
| `elevation_impact` | Grade-adjusted (flat-equivalent) pace for a hilly run |

### Wellness / readiness

| Tool | What it does |
|---|---|
| `morning_check_in` | The single readiness tool: today's metrics + 7-day trend + 90-day baseline drift + acute illness-signal flags + Garmin readiness |
| `get_wellness_history` | Multi-day wellness trends + long-baseline drift check |
| `sleep_performance_correlation` | Pre-run-night sleep vs performance, within one session class |
| `vo2max_trend` | Garmin's VO2max day by day, each move joined to the sessions around it and to per-session-type means |
| `sync_vo2max` | Backfill Garmin's estimate series for a date range: VO2max, lactate threshold (HR/pace/FTP) and race predictions (one API call each for the whole range) |
| `lactate_threshold_trend` | Garmin's lactate-threshold estimate and race predictions over time, next to the LT2 from the profile. Movement, not level; zones are never re-derived from it |

### Training load & periodization

| Tool | What it does |
|---|---|
| `training_load` | One load view: ACWR (acute:chronic) + deload detection (plan-aware) + life-stress overlay |
| `return_from_break` | Detect an inactivity gap and generate a ramp-back plan |
| `taper_plan` | Race taper schedule from today to race day |
| `double_day_advisor` | Whether to adopt double-threshold days (gated on base **or** informed opt-in) |

### Calculators

| Tool | What it does |
|---|---|
| `pace_calculator` | Convert between pace, speed, distance, duration |
| `plan_interval_session` | Interval structure + rep distances from profile paces |
| `forecast_conditions` | Weather (Open-Meteo) for a date/time; auto-locates from latest activity |
| `heat_pace_adjustment` | Adjust pace for heat + humidity (dew-point method) |
| `analyze_race_course` | GPX course analysis (sustained climbs/descents + short steep "wall" pitches) + grade-adjusted per-km race pacing for a goal (even-effort default, optional conservative-start negative-split; `grade_model='fitted'` uses your own fitted hill curve) |
| `analyze_hill_response` | Fit a grade→pace curve from your own run history (how much you slow per 1% incline at easy effort); feeds `analyze_race_course` |

### Gear

| Tool | What it does |
|---|---|
| `list_gear` | Shoes and gear in rotation, with total mileage |
| `get_gear_for_activity` | Which gear was used on a specific activity |
| `shoe_wear_check` | Flag shoes nearing retirement by mileage |

### Profile setup

| Tool | What it does |
|---|---|
| `user_profile_status` | Check whether `user_profile.md` exists / is filled in |
| `init_user_profile` | Generate `user_profile.md` from structured inputs |
| `get_athlete_profile` | Parse current profile into structured fields for tools |
| `read_coach_doc` | Read a `coach://` framework doc as a tool call |

### Strength workouts

| Tool | What it does |
|---|---|
| `list_strength_exercises` | Search Garmin's ~1,500-exercise strength catalog (English) for the category + exercise keys a step needs; cached locally, refreshed monthly |
| `create_strength_workout` | Build a structured strength workout from blocks (single / superset / circuit × rounds; reps, rep ranges, time or until-lap; per-side steps; weight; rests) — runs step by step on the watch. Saved by name as a reusable template |
| `update_strength_workout` | Replace a strength workout's steps, name or description in place — same workout_id, so scheduled dates follow |
| `get_strength_activity_sets` | The sets Garmin recorded for a completed strength activity, grouped per exercise (sets, reps, weight, duration) |

In `plan.json`, `{"type": "strength", "strength_template": "<name>"}` makes
`materialize_plan` schedule that template on the date instead of creating a
new workout each week. Strength templates are never removed by
`cleanup_workout_templates`.

### Plan management

| Tool | What it does |
|---|---|
| `get_plan` | Read current `plan.json` |
| `summarize_plan` | Preview per-week structure before saving |
| `save_plan` | Write `plan.json` |
| `materialize_plan` | Push planned workouts to Garmin calendar — identical sessions share one template, and `start_date`/`end_date` enable the recommended one-week-at-a-time cadence (unbounded calls over >3 weeks require `confirm=True`) |
| `compare_plan_vs_actual` | Compliance per workout (type + ±15% distance) |

## MCP resources

| URI | Content |
|---|---|
| `coach://classification` | Activity classification rules (naming conventions, zone bands, ambiguity handling) |
| `coach://user_profile` | Max HR, zones, VO2max test data, derived target bands, race PRs, pace ↔ HR mapping |
| `coach://training_philosophy` | The Bakken Norwegian threshold framework — session formats, weekly structure, recovery cues |
| `coach://plan_design` | Step-by-step planning guide with grounding checklist |

## Typical workflows

### Weekly summary
```
> summarize last week
```
Claude reads `coach://classification` + `coach://user_profile`, calls
`weekly_retrospective`, interprets zone distribution and flags deviations.

### Drafting a plan
```
> Help me draft a 12-week plan starting next Monday.
> Norwegian Singles structure, 2 sub-threshold sessions per week,
> one long run. Race goal in week 12.
```

### Pushing the plan to Garmin (weekly cadence)
```
> materialize this week
```
Materialize ONE week at a time rather than a whole block: most watches
only hold ~25 structured workouts, and a fully-materialized multi-month
plan crowds today's session off the device. The Monday routine is
`materialize_plan(start_date=<monday>, end_date=<sunday>)` +
`cleanup_workout_templates` (shows an itemized dry-run list first) to
drop completed templates. The rest of the plan stays in `plan.json`
until its week arrives.

### Morning readiness check
```
> Should I do today's threshold session?
```
Claude calls `morning_check_in`, weighs HRV, sleep, and training
readiness against the session and the Bakken traffic-light cues.

### Mid-week adjustments
```
> Move Tuesday's threshold to Wednesday
```

### Race-course pacing from a GPX
```
> Analyze this course (course.gpx) and give me a 1:45 pacing plan
```
Claude calls `analyze_race_course`, profiles the course (sustained climbs
and short steep "wall" pitches detected at the point level, not just per-km
averages), and returns a grade-adjusted per-km plan that sums to the goal —
even-effort by default, with an optional conservative-start negative-split.
For hot races it can pull conditions via `forecast_conditions` and
heat-adjust the target (it'll ask your planned start time).

## Garmin's derived metrics

`vo2max_trend`, `performance_condition` and `running_form_trends` surface
Garmin's own computed numbers. They are wired in as **descriptive only** — the
server's instructions tell the agent to report and trend them, never to gate a
session on them:

- **VO2max** is smoothed over recent history and derived from the pace/HR
  relationship, so heat, hills, fatigue and wrist-HR error all push it down. It
  routinely sags through a heavy block in which fitness is rising. A single
  day's delta is not one session's effect, and race results outrank it.
- **Performance condition** is measured against Garmin's model of *recent*
  performance, so 0 means "as expected", not "average", and the baseline moves
  as fitness moves. The within-session shape (holds vs. sags) is the signal;
  the absolute level is weak evidence.
- **Running dynamics** are strongly pace-dependent — cadence and stride length
  rise with speed, ground contact falls. Only cadence, ground contact, vertical
  oscillation and vertical ratio get an improving/declining verdict; stride
  length, power and respiration rate have no inherently good direction and are
  reported as raw deltas.

## Notes

**Background sync:** every MCP server start runs an incremental
`sync_activities` in a daemon thread — new activities (with HR streams,
laps, and per-activity detail) plus the trailing ~10 days of wellness, so
HRV/RHR/sleep stay current for the readiness tools. Cheap when nothing's
new (seconds), 45-60 s for a cold 12-week backfill. `new_activities: 0`
means "already up to date," not stale — the sync result returns
`cache_newest_activity` / `cache_newest_wellness` to confirm freshness.

**Zone calibration:** HR zones and intensity anchors (sub-threshold
band, hard cap, LT2) live in `coach_data/user_profile.md` — every
intensity judgment in the tools is parsed from there at query time, so
the framework docs stay generic and your numbers drive everything. When
Garmin's zones change, update the table verbatim. Zone time is
recomputed from raw streams on every query, so updates apply
retroactively.

**Plan persistence:** `coach_data/plan.json` is the source of truth for
intent. Garmin calendar is operational state. The two can drift if you
reschedule a lot — compliance comparison still works against the original
plan.

**Watch workout limit:** many Garmin watches sync at most ~25 structured
workouts from Connect. Keep the Connect template list lean (weekly
materialization + `cleanup_workout_templates`) or the day's scheduled
session can silently fail to appear on the device. Note that deleting a
template in Connect does NOT remove it from the watch's local workout
list (verified on a Forerunner 265 — not even a Garmin Express USB sync
does); orphaned entries are cosmetic and can be deleted on-device, and
on-watch deletion never propagates back to Connect.

**Local-only:** runs on your machine. Not reachable from Claude on phone
or web without remote hosting (which is out of scope for this project).
