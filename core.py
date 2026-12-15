"""garmin-mcp — MCP server for managing Garmin Connect workouts.

Run with:
    python server.py             # via stdio (how Claude Desktop/Code invokes it)
    mcp dev server.py            # interactive inspector for development
"""
import math
import os
import sys
import threading
from datetime import date
from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv
from garminconnect import Garmin
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, model_validator

load_dotenv(Path(__file__).parent / ".env", interpolate=False)

import garmin_sync  # noqa: E402  (must load after dotenv so token refresh works)
import plan as plan_mod  # noqa: E402
import gpx_analysis  # noqa: E402

SERVER_INSTRUCTIONS = """
This server is a personal running coach MCP. It connects to Garmin
Connect for workouts, activity history, and wellness data. It hosts
`coach://` resources with training framework docs and the user's
calibrated HR zones and profile.

━━━ FIRST SESSION — NEW USER SETUP ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

At the start of any session, call `user_profile_status` silently.

If the profile is missing or has placeholder values:
1. Tell the user the server is set up but needs a personal profile.
2. Ask: "Do you want to use the Bakken Norwegian threshold framework
   as your training philosophy, or would you prefer to use this mainly
   for creating/editing workouts and tracking health data?"
3. Based on their answer:
   - **Bakken framework**: walk through the full profile setup
     (`user_profile_status` → ask questions → `init_user_profile`),
     then offer to sync activities and explain the weekly review flow.
   - **Workouts + health only**: still run the minimal profile setup
     (max HR is needed for zone computation) but skip the framework
     discussion. Explain the core tools: create_continuous_run /
     create_interval_workout for building sessions, morning_check_in
     for daily readiness, activity_breakdown for reviewing a session.
4. After setup, offer to sync activities: `sync_activities()`. Mention
   that the default window is 12 weeks, and they can call
   `sync_activities(weeks_back=52)` for a full year of history.

If the profile exists and is filled in, proceed normally.

━━━ ROUTING RULES ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. HR ZONES AND PACES come from `get_athlete_profile` (or
   `coach://user_profile`). Never use zones from third-party apps —
   they may use different calibration or be based on a race HR, not
   the user's true max.

2. ACTIVITY ANALYSIS: use `activity_breakdown(activity_id)` for any
   completed session. Returns lap classification, per-lap zone time,
   session category, and overall zone distribution in one call.

3. RECOVERY / READINESS: `morning_check_in` returns HRV, RHR, sleep,
   Garmin training_status, and 7-day trend deltas. Call it before
   deciding whether to push a quality session.

4. WEEKLY VOLUME / ZONE TIME: `weekly_summary`.

5. GARMIN'S DERIVED METRICS — `vo2max_trend`, `performance_condition`,
   `running_form_trends`, `lactate_threshold_trend`. All are DESCRIPTIVE
   ONLY. Report them,
   trend them, use them to raise a question — but they never gate a
   session and they never override the athlete's own read of the day or
   a race result. Specifically:
   - VO2max is smoothed and derived from the pace/HR relationship, so
     heat, hills, fatigue and wrist-HR error push it down, and it often
     sags through a block in which fitness is rising. Never present a
     single day's delta as a given workout's effect.
   - Performance condition is measured against Garmin's model of RECENT
     performance, so 0 means "as expected", not "average". Read the
     within-session shape (holds vs. sags), not the absolute level.
   - Garmin's lactate threshold / race predictions are model estimates
     that update after hard efforts. The LT2 in the profile stays
     the anchor — never re-derive zones or the sub-threshold band from
     the watch's value; report its movement as one more form signal.
   - Running-dynamics numbers are pace-dependent. Compare like session
     type with like session type (`by_classification`), never a pooled
     average across easy runs and intervals.
   These are the same class of signal as HRV/readiness: context to
   explain, not a verdict to obey.

━━━ WHEN THE USER USES THE BAKKEN FRAMEWORK ━━━━━━━━━━━━━━━━━━━━━━━━

Pre-analysis protocol (race goal, weekly review, plan tweak):
  a. `get_athlete_profile` — lock in zones, paces, PRs.
  b. `morning_check_in` — current readiness.
  c. `weekly_summary` for the relevant window.
  d. `activity_breakdown` for specific reference sessions.
  e. THEN reason — not before.

Interpretation rules for interval sessions:
- Use drag laps' `avg_hr` from `activity_breakdown.laps`, NEVER the
  session-wide `avg_hr`. A 3×6 min sub-threshold session can show
  session avg 165 bpm while the reps were at 184 — concluding "not
  threshold" from session avg is the classic error.
- HR-lag on the first rep: low-Z2 avg with Z3+ max still counts as a
  working rep (the classifier rescues these via the pace co-signal).

Athlete profile and race-goal estimation:
- Profile A (VO2-strong, utilization-weak): Riegel/VDOT overestimate.
  Bias goals slightly conservative.
- Profile B (utilization-strong, VO2-weak): Riegel underestimates.
- Profile C (balanced): Riegel/VDOT as-is.

━━━ WHEN THE USER USES WORKOUTS + HEALTH ONLY ━━━━━━━━━━━━━━━━━━━━━━

Core tools:
- Build sessions: `create_continuous_run`, `create_interval_workout`; edit in place with `update_workout`.
  Pass `sport="cardio"` for a session on the watch's Cardio activity (time or lap steps only).
  It does not appear under Elliptical; elliptical intervals must be set up on the watch.
- Schedule: `schedule_workout`, `reschedule_workout`, `swap_scheduled_workouts`
- Review a session: `activity_breakdown`
- Daily readiness: `morning_check_in`
- Trends: `get_wellness_history`, `weekly_summary`, `vo2max_trend`,
  `running_form_trends`
- Single-session Garmin metrics: `performance_condition`
- Conditions vs how sessions went: `weather_performance` (descriptive;
  temperature and fitness both follow the calendar — read `monthly`)
- Strength: `list_strength_exercises` (English search) →
  `create_strength_workout` / `update_strength_workout`; plan.json can
  reuse a template by name (`strength_template`), and
  `get_strength_activity_sets` shows what was done

Skip the Bakken-specific analysis (session_category,
sub-threshold band) — just use HR zones and lap data directly.
""".strip()

mcp = FastMCP("garmin-mcp", instructions=SERVER_INSTRUCTIONS)
_COACH_DATA = Path(__file__).parent / "coach_data"
_USER_PROFILE_PATH = _COACH_DATA / "user_profile.md"


# ─── Auth ──────────────────────────────────────────────────────────────
_garmin: Optional[Garmin] = None
_GARMIN_TOKEN_STORE = str(Path.home() / ".garminconnect")


def _client() -> Garmin:
    """Lazy singleton. Prefers cached tokens; falls back to credentials."""
    global _garmin
    if _garmin is not None:
        return _garmin

    # Try cached tokens first (works after setup.sh has run once).
    if Path(_GARMIN_TOKEN_STORE).exists():
        try:
            g = Garmin()
            g.login(tokenstore=_GARMIN_TOKEN_STORE)
            _garmin = g
            return _garmin
        except Exception:
            pass  # Tokens expired or corrupt — fall through to credentials.

    # Fresh login with email/password.
    email = os.environ.get("GARMIN_EMAIL")
    password = os.environ.get("GARMIN_PASSWORD")
    if not email or not password:
        raise RuntimeError(
            "No cached Garmin tokens found and GARMIN_EMAIL / GARMIN_PASSWORD "
            "are not set. Run 'bash setup.sh' to authenticate once."
        )

    g = Garmin(email, password, return_on_mfa=True)
    status, _ = g.login(tokenstore=_GARMIN_TOKEN_STORE)
    if status == "needs_mfa":
        raise RuntimeError(
            "Garmin account has MFA enabled. Run 'bash setup.sh' once to "
            "authenticate interactively — tokens are cached afterwards and "
            "MFA will not be required again until the refresh token expires."
        )
    _garmin = g
    return _garmin


# ─── Input schemas (these become the JSON Schema Claude sees) ─────────
class EndCondition(BaseModel):
    """How a workout step ends."""

    type: Literal["time", "distance", "lap.button"]
    value: Optional[float] = Field(
        default=None,
        description=(
            "Seconds if type='time', meters if type='distance'. "
            "Omit for type='lap.button' — the step then runs open-ended until "
            "you press the lap key on the watch."
        ),
    )

    @model_validator(mode="after")
    def _check_value(self):
        if self.type == "lap.button":
            if self.value is not None:
                raise ValueError(
                    "end_condition type 'lap.button' takes no value — the step "
                    "ends when you press lap."
                )
        elif self.value is None:
            raise ValueError(f"end_condition type '{self.type}' requires a value.")
        return self


class Step(BaseModel):
    """A single workout step. Intensity is descriptive only — no watch alerts."""

    end_condition: EndCondition
    description: Optional[str] = Field(
        default=None,
        description="Free-text note shown on watch & in Connect (e.g. 'Z2, 4:50-5:10/km').",
    )


class IntervalSet(BaseModel):
    """A repeated group: e.g. 6 × (400m work + 90s recovery)."""

    repeats: int = Field(ge=1)
    work: Step
    recovery: Step


class StrengthExercise(BaseModel):
    """One exercise inside a strength block. Give exactly one of reps,
    duration_s or until_lap."""

    category: str = Field(description="Garmin exercise category, e.g. 'LUNGE' (see list_strength_exercises).")
    exercise_name: Optional[str] = Field(
        default=None,
        description=(
            "Garmin exercise key within the category, e.g. 'DUMBBELL_BULGARIAN_SPLIT_SQUAT'. "
            "Omit for an exercise the catalog lacks: the step then shows the category, "
            "and `note` should name the real exercise."
        ),
    )
    reps: Optional[int | str] = Field(
        default=None,
        description="Reps per set, or a range like '6-10' (the watch counts to the top; the range goes in the step note).",
    )
    duration_s: Optional[float] = Field(default=None, description="Timed exercise, seconds per set (per side if per_side).")
    until_lap: bool = Field(default=False, description="Open-ended set: ends when you press lap.")
    per_side: bool = Field(
        default=False,
        description="Two steps per round, one per side (labels from side_labels), each with the full reps/duration.",
    )
    weight_kg: Optional[float] = Field(default=None, description="Planned load in kg (shown on the watch).")
    note: Optional[str] = Field(default=None, description="Shown on the watch step, e.g. 'Dumbbells' or 'Pallof press, band'.")

    @model_validator(mode="after")
    def _one_length(self):
        given = [self.reps is not None, self.duration_s is not None, self.until_lap]
        if sum(given) != 1:
            raise ValueError("Give exactly one of reps, duration_s or until_lap.")
        return self


class StrengthBlock(BaseModel):
    """A group of exercises done for N rounds: one exercise for N sets
    ('single'), two back to back ('superset') or several ('circuit')."""

    type: Literal["single", "superset", "circuit"] = "single"
    kind: Literal["main", "warmup", "cooldown"] = Field(
        default="main", description="Step type on the watch; warmup/cooldown blocks are labelled as such.")
    rounds: int = Field(default=1, ge=1, description="Rounds (sets of the whole block).")
    exercises: list[StrengthExercise] = Field(min_length=1)
    rest_between_exercises_s: float = Field(
        default=0, ge=0, description="Rest between exercises inside a round (0 = straight on).")
    rest_after_round_s: Optional[float | Literal["lap"]] = Field(
        default=None,
        description="Rest after each round: seconds, 'lap' (open rest until you press lap) or omit for none.",
    )

    @model_validator(mode="after")
    def _shape(self):
        n = len(self.exercises)
        if self.type == "single" and n != 1:
            raise ValueError("A 'single' block has exactly one exercise.")
        if self.type == "superset" and n != 2:
            raise ValueError("A 'superset' block has exactly two exercises (use 'circuit' for more).")
        if self.type == "circuit" and n < 2:
            raise ValueError("A 'circuit' block has two or more exercises.")
        return self

