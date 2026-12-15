"""Workout templates: connection test, read, create, update, delete."""
from datetime import date
from typing import Literal, Optional

import garmin_sync
from core import EndCondition, IntervalSet, Step, _client, mcp


# ─── Read tools ────────────────────────────────────────────────────────
@mcp.tool()
def test_garmin_connection() -> str:
    """Verify Garmin Connect login works by doing a real read."""
    try:
        workouts = _client().get_workouts() or []
        return f"Connected. Found {len(workouts)} workout template(s) in library."
    except Exception as e:
        return f"Failed: {type(e).__name__}: {e}"


@mcp.tool()
def list_workout_templates(limit: int = 50) -> list[dict]:
    """List the user's saved workout templates in Garmin Connect.

    Returns id, name, and sport type for each template.
    """
    workouts = _client().get_workouts() or []
    return [
        {
            "workout_id": w.get("workoutId"),
            "name": w.get("workoutName"),
            "sport": w.get("sportType", {}).get("sportTypeKey"),
        }
        for w in workouts[:limit]
    ]


@mcp.tool()
def get_workout_template(workout_id: int) -> dict:
    """Fetch the full structure (segments, steps, targets) of a saved template."""
    return _client().get_workout_by_id(workout_id)




# ─── Write tools ───────────────────────────────────────────────────────
_RUNNING_SPORT = {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1}
# Garmin has no elliptical workout sport (GET /workout-service/workout/types lists
# running, cycling, swimming, strength_training, cardio_training, ...). Tested on an
# FR265 (2026-12-08): a cardio workout shows up only under the watch's Cardio
# activity, NOT under Elliptical. Neither does sport "other" (FIT sport generic),
# and subSportType="ELLIPTICAL" is stored but not written to the watch FIT file.
# Unlisted sportTypeIds are dropped. Elliptical intervals must be set up on the watch.
_CARDIO_SPORT = {"sportTypeId": 6, "sportTypeKey": "cardio_training", "displayOrder": 6}
_SPORTS = {"running": _RUNNING_SPORT, "cardio": _CARDIO_SPORT}
Sport = Literal["running", "cardio"]


def _sport_dict(sport: str) -> dict:
    try:
        return _SPORTS[sport]
    except KeyError:
        raise ValueError(f"Unknown sport {sport!r}; expected one of {sorted(_SPORTS)}.") from None


def _sport_name(sport_type: Optional[dict]) -> Optional[str]:
    """Map a Garmin sportType dict back to our sport name (None if not one of ours)."""
    key = (sport_type or {}).get("sportTypeKey")
    return next((n for n, d in _SPORTS.items() if d["sportTypeKey"] == key), None)


def _check_no_distance(sport: str, ecs: list) -> None:
    """Cardio/elliptical has no reliable distance on the watch: a distance step
    may never end. Only time and lap-button steps are allowed."""
    if sport != "running" and any(ec.type == "distance" for ec in ecs):
        raise ValueError(f"{sport} workouts can't end on distance — use time or lap.button.")
_NO_TARGET = {
    "workoutTargetTypeId": 1,
    "workoutTargetTypeKey": "no.target",
    "displayOrder": 1,
}
# Garmin step type enum — IDs and keys must agree or the API rejects it
_ST_WARMUP = {"stepTypeId": 1, "stepTypeKey": "warmup", "displayOrder": 1}
_ST_COOLDOWN = {"stepTypeId": 2, "stepTypeKey": "cooldown", "displayOrder": 2}
_ST_INTERVAL = {"stepTypeId": 3, "stepTypeKey": "interval", "displayOrder": 3}
_ST_RECOVERY = {"stepTypeId": 4, "stepTypeKey": "recovery", "displayOrder": 4}
_ST_REPEAT = {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6}


def _end_condition_block(ec: EndCondition):
    """Convert an EndCondition to (Garmin endCondition dict, endConditionValue)."""
    if ec.type == "lap.button":
        # Open-ended step: runs until the athlete presses the lap key.
        # Garmin expects a null endConditionValue here.
        return (
            {"conditionTypeId": 1, "conditionTypeKey": "lap.button",
             "displayOrder": 1, "displayable": True},
            None,
        )
    if ec.type == "distance":
        return (
            {"conditionTypeId": 3, "conditionTypeKey": "distance",
             "displayOrder": 3, "displayable": True},
            float(ec.value),
        )
    return (
        {"conditionTypeId": 2, "conditionTypeKey": "time",
         "displayOrder": 2, "displayable": True},
        float(ec.value),
    )


def _executable_step(step_order: int, step_type: dict, ec: EndCondition,
                     description: Optional[str], child_step_id: Optional[int] = None) -> dict:
    ec_dict, ec_val = _end_condition_block(ec)
    step = {
        "type": "ExecutableStepDTO",
        "stepOrder": step_order,
        "stepType": step_type,
        "endCondition": ec_dict,
        "endConditionValue": ec_val,
        "targetType": _NO_TARGET,
    }
    if description:
        step["description"] = description
    if child_step_id is not None:
        step["childStepId"] = child_step_id
    return step


def _continuous_steps(distance_meters: Optional[float], duration_seconds: Optional[float],
                      description: Optional[str]) -> list:
    if (distance_meters is None) == (duration_seconds is None):
        raise ValueError("Provide exactly one of distance_meters or duration_seconds.")
    ec = EndCondition(
        type="distance" if distance_meters is not None else "time",
        value=distance_meters if distance_meters is not None else duration_seconds,
    )
    return [_executable_step(1, _ST_INTERVAL, ec, description)]


def _interval_steps(warmup: Step, sets: list[IntervalSet], cooldown: Step) -> list:
    all_steps: list = [_executable_step(1, _ST_WARMUP, warmup.end_condition, warmup.description)]
    step_order = 2

    for child_id, iset in enumerate(sets, start=1):
        repeat_group = {
            "type": "RepeatGroupDTO",
            "stepOrder": step_order,
            "childStepId": child_id,
            "stepType": _ST_REPEAT,
            "numberOfIterations": iset.repeats,
            "smartRepeat": False,
            "workoutSteps": [
                _executable_step(step_order + 1, _ST_INTERVAL, iset.work.end_condition,
                                 iset.work.description, child_step_id=child_id),
                _executable_step(step_order + 2, _ST_RECOVERY, iset.recovery.end_condition,
                                 iset.recovery.description, child_step_id=child_id),
            ],
        }
        all_steps.append(repeat_group)
        step_order += 3

    all_steps.append(_executable_step(step_order, _ST_COOLDOWN, cooldown.end_condition,
                                       cooldown.description))
    return all_steps


def _interval_end_conditions(warmup: Step, sets: list[IntervalSet], cooldown: Step) -> list:
    return ([warmup.end_condition, cooldown.end_condition]
            + [st.end_condition for iset in sets for st in (iset.work, iset.recovery)])


def _wrap_workout(name: str, all_steps: list, description: Optional[str],
                  sport: str = "running") -> dict:
    sport_type = _sport_dict(sport)
    workout = {
        "workoutName": name,
        "sportType": sport_type,
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": sport_type,
            "workoutSteps": all_steps,
        }],
    }
    if description:
        workout["description"] = description
    return workout


def _register_created_workout(workout_id: int, name: str) -> None:
    """Record an MCP-created workout id in the local registry.

    Garmin's API exposes nothing that distinguishes templates created
    programmatically from ones the user made by hand in the app, so we
    keep our own ledger. cleanup_workout_templates only ever deletes
    ids found here — the user's hand-made templates (e.g. generic
    "5x5") are structurally protected.
    """
    import sqlite3

    with sqlite3.connect(garmin_sync.DB_PATH) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS created_workouts ("
            "workout_id INTEGER PRIMARY KEY, name TEXT, "
            "created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO created_workouts (workout_id, name) VALUES (?, ?)",
            (workout_id, name),
        )


def _upload(workout: dict) -> int:
    result = _client().upload_workout(workout)
    workout_id = result.get("workoutId") if isinstance(result, dict) else None
    if not workout_id:
        raise RuntimeError(f"Upload returned no workout_id: {result!r}")
    _register_created_workout(int(workout_id), workout.get("workoutName") or "")
    return int(workout_id)


@mcp.tool()
def create_continuous_run(
    name: str,
    distance_meters: Optional[float] = None,
    duration_seconds: Optional[float] = None,
    description: Optional[str] = None,
    sport: Sport = "running",
) -> int:
    """Create a single-step workout template (easy, long, recovery, tempo).

    Provide exactly one of `distance_meters` or `duration_seconds` — distance is
    the more natural unit for most runs.

    `sport="cardio"` makes it a cardio session instead of a run: it starts
    on the watch's Cardio activity and is not logged as a run. It does NOT
    show up under the Elliptical activity (Garmin has no elliptical workout
    type) — for elliptical intervals, tell the user to set them up on the watch.
    Cardio sessions must use `duration_seconds`.

    Args:
        name: Template name in Garmin Connect (e.g. 'Easy 8k', 'Long 18k Z2').
        distance_meters: End after this many meters (e.g. 8000 for 8 km).
        duration_seconds: End after this much time (e.g. 2700 for 45 min).
        description: Free-text note shown on the watch & in Connect — use this for
            pace/HR guidance like 'Z2, 4:50-5:10/km, easy effort'. The watch will
            NOT alert if you drift outside it (deliberate).
        sport: "running" (default) or "cardio" (watch's Cardio activity).

    Returns the new workout_id — pass it to schedule_workout to put it on a date.
    """
    if sport != "running" and distance_meters is not None:
        raise ValueError(f"{sport} workouts can't end on distance — use duration_seconds.")
    steps = _continuous_steps(distance_meters, duration_seconds, description)
    return _upload(_wrap_workout(name, steps, description, sport))


@mcp.tool()
def create_interval_workout(
    name: str,
    warmup: Step,
    sets: list[IntervalSet],
    cooldown: Step,
    description: Optional[str] = None,
    sport: Sport = "running",
) -> int:
    """Create a structured interval workout template (running by default).

    `sport="cardio"` builds the same structure as a cardio session: it starts
    on the watch's Cardio activity (not under Elliptical — Garmin has no
    elliptical workout type), and is not logged as a run. Cardio steps must
    end on time or lap.button, never distance. Example, 6×6 min with 1 min easy:

        sport="cardio",
        warmup={"end_condition": {"type": "lap.button"}, "description": "easy"},
        sets=[{"repeats": 6,
               "work": {"end_condition": {"type": "time", "value": 360},
                        "description": "threshold HR"},
               "recovery": {"end_condition": {"type": "time", "value": 60},
                            "description": "easy"}}],
        cooldown={"end_condition": {"type": "time", "value": 300}}

    `sets` is an ordered list of repeat groups. Example for 6×400m + 90s easy
    after 10 min warmup, 10 min cooldown:

        warmup={"end_condition": {"type":"time","value":600},
                "description": "easy 10 min"}
        sets=[{
            "repeats": 6,
            "work":     {"end_condition": {"type":"distance","value":400},
                         "description": "5k pace"},
            "recovery": {"end_condition": {"type":"time","value":90},
                         "description": "easy jog"}
        }]
        cooldown={"end_condition": {"type":"time","value":600},
                  "description": "easy 10 min"}

    Multiple entries in `sets` produce back-to-back repeat groups — useful for
    e.g. pyramid workouts (3×400 + 3×800 + 3×400) or broken miles (4×(1600+200)).

    Any step can instead end on a lap press: `{"type": "lap.button"}` with no
    value. The step then runs open-ended until you press the lap key. This is
    the natural encoding for a warmup you want to finish when *you* decide —
    e.g. Bakken's standard warmup, where an open jog is followed by a fixed
    3-6 min threshold rep used as the day's readiness probe:

        warmup={"end_condition": {"type": "lap.button"},
                "description": "easy jog — press lap when ready"}

    Returns the new workout_id.
    """
    _check_no_distance(sport, _interval_end_conditions(warmup, sets, cooldown))
    steps = _interval_steps(warmup, sets, cooldown)
    return _upload(_wrap_workout(name, steps, description, sport))


@mcp.tool()
def update_workout(
    workout_id: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    warmup: Optional[Step] = None,
    sets: Optional[list[IntervalSet]] = None,
    cooldown: Optional[Step] = None,
    distance_meters: Optional[float] = None,
    duration_seconds: Optional[float] = None,
    step_descriptions: Optional[dict[str, str]] = None,
    sport: Optional[Sport] = None,
) -> dict:
    """Edit an existing workout template IN PLACE — same workout_id, so every
    scheduled instance and plan reference keeps pointing at it. Prefer this
    over create + schedule/unschedule when tweaking a session that is already
    on the calendar.

    Four modes, chosen by which args you pass:
    - Only `name` and/or `description`: steps are left exactly as they are.
    - `step_descriptions`: {"<stepOrder>": "new text"} patches the on-watch
      text of individual steps and leaves the structure alone. stepOrder
      values come from get_workout_template (warmup is 1, and steps inside
      a repeat group have their own orders). The cheapest way to fix a
      pacing note. Pass "" to clear a description.
    - `warmup` + `sets` + `cooldown` (all three): steps are REPLACED with a
      new interval structure — same shapes as create_interval_workout.
    - `distance_meters` or `duration_seconds`: steps are replaced with a
      single continuous step — same as create_continuous_run.

    `sport` ("running" / "cardio") switches the workout between a run and an
    cardio session; omitted, the workout keeps its current sport.

    Anything not passed keeps its current value. `step_descriptions` cannot
    be combined with a structural replacement (the new steps carry their own
    text).

    Returns {workout_id, name, steps_replaced, scheduled_dates} — the dates
    are the calendar instances that now carry the updated content. The watch
    picks up the change on its next Connect sync.
    """
    g = _client()
    existing = g.get_workout_by_id(workout_id)
    if not isinstance(existing, dict) or not existing.get("workoutId"):
        raise RuntimeError(f"Workout {workout_id} not found: {existing!r}")

    interval_args = (warmup, sets, cooldown)
    continuous_args = (distance_meters, duration_seconds)
    if any(a is not None for a in interval_args) and any(a is not None for a in continuous_args):
        raise ValueError("Pass either interval args (warmup/sets/cooldown) or a continuous "
                         "length (distance_meters/duration_seconds), not both.")

    if step_descriptions and (any(a is not None for a in interval_args)
                              or any(a is not None for a in continuous_args)):
        raise ValueError("step_descriptions cannot be combined with replacing the steps — "
                         "put the text on the new steps instead.")

    current_sport = _sport_name(existing.get("sportType"))
    if current_sport is None:
        raise ValueError(
            f"Workout {workout_id} is a {(existing.get('sportType') or {}).get('sportTypeKey')!r} "
            "workout; update_workout only edits running and cardio workouts "
            "(use update_strength_workout for strength)."
        )
    target_sport = sport or current_sport

    steps_replaced = False
    if any(a is not None for a in interval_args):
        if not all(a is not None for a in interval_args):
            raise ValueError("Replacing interval steps requires warmup, sets AND cooldown.")
        _check_no_distance(target_sport, _interval_end_conditions(warmup, sets, cooldown))
        new_steps = _interval_steps(warmup, sets, cooldown)
        steps_replaced = True
    elif any(a is not None for a in continuous_args):
        if target_sport != "running" and distance_meters is not None:
            raise ValueError(f"{target_sport} workouts can't end on distance — "
                             "use duration_seconds.")
        new_steps = _continuous_steps(
            distance_meters, duration_seconds,
            description if description is not None else existing.get("description"),
        )
        steps_replaced = True

    payload = dict(existing)
    if name is not None:
        payload["workoutName"] = name
    if description is not None:
        payload["description"] = description
    steps_patched: list[int] = []
    if step_descriptions:
        wanted = {int(k): v for k, v in step_descriptions.items()}

        def _patch(steps: list) -> None:
            for st in steps:
                order = st.get("stepOrder")
                if order in wanted:
                    st["description"] = wanted[order] or None
                    steps_patched.append(order)
                if st.get("workoutSteps"):
                    _patch(st["workoutSteps"])

        for seg in payload.get("workoutSegments") or []:
            _patch(seg.get("workoutSteps") or [])
        missing = sorted(set(wanted) - set(steps_patched))
        if missing:
            raise ValueError(f"No step with stepOrder {missing} in workout {workout_id}; "
                             "check get_workout_template.")
    if target_sport != current_sport and not steps_replaced:
        # Switching sport on the existing steps: a distance step would never
        # end on the elliptical, so refuse that rather than ship a broken one.
        def _has_distance(steps: list) -> bool:
            return any(
                (st.get("endCondition") or {}).get("conditionTypeKey") == "distance"
                or _has_distance(st.get("workoutSteps") or [])
                for st in steps
            )
        if target_sport != "running" and any(
            _has_distance(seg.get("workoutSteps") or [])
            for seg in payload.get("workoutSegments") or []
        ):
            raise ValueError(f"Workout {workout_id} has distance steps; pass new time-based "
                             f"steps along with sport={target_sport!r}.")
    sport_type = _sport_dict(target_sport)
    payload["sportType"] = sport_type
    if steps_replaced:
        payload["workoutSegments"] = [{
            "segmentOrder": 1,
            "sportType": sport_type,
            "workoutSteps": new_steps,
        }]
    else:
        for seg in payload.get("workoutSegments") or []:
            seg["sportType"] = sport_type

    g.client.put("connectapi", f"/workout-service/workout/{workout_id}",
                 json=payload, api=True)
    _register_created_workout(int(workout_id), payload.get("workoutName") or "")

    # Report which calendar instances now carry the new content.
    from datetime import date as _date, timedelta as _td

    from tools.scheduling import list_scheduled_workouts as _lsw

    today = _date.today()
    scheduled = [
        w["date"] for w in _lsw(today.isoformat(), (today + _td(days=365)).isoformat())
        if w.get("workout_id") == int(workout_id)
    ]
    return {
        "workout_id": int(workout_id),
        "name": payload.get("workoutName"),
        "sport": target_sport,
        "steps_replaced": steps_replaced,
        "steps_patched": sorted(steps_patched),
        "scheduled_dates": scheduled,
    }


@mcp.tool()
def delete_workout_template(workout_id: int) -> str:
    """Delete a workout template entirely (also unschedules it from all dates)."""
    _client().delete_workout(workout_id)
    return f"Deleted workout {workout_id}."


@mcp.tool()
def cleanup_workout_templates(dry_run: bool = True) -> dict:
    """Delete Garmin Connect workout templates that no FUTURE scheduled
    workout references — completed sessions' templates, old blocks,
    one-offs.

    Why this matters: the watch only holds ~25 structured workouts. Stale
    templates crowd out upcoming sessions, so today's scheduled økt can
    silently fail to appear on the watch. Run this as part of the weekly
    review to keep the Connect list lean.

    ⚠ PROCESS: ALWAYS run with dry_run=True first, show the user the
    itemized `would_delete` list (names, grouped), and only re-run with
    dry_run=False after they have confirmed the actual items — approval
    of a count is not approval of the contents.

    Safety:
    - Anything scheduled from today onward is never touched.
    - Only templates in the local `created_workouts` registry (ids this
      MCP created itself) are ever deleted — Garmin's API cannot
      distinguish hand-made from programmatic templates, so the user's
      own templates (e.g. generic "5x5") come back as
      `unmanaged_skipped` and are left alone.
    - Completed *activities* are separate objects and are unaffected.
    Note: deletion in Connect does NOT clean the on-watch Treningsøkter
    list — orphaned entries on the device persist until a Garmin
    Express/USB sync or manual deletion on the watch.

    Args:
        dry_run: True (default) = report only; False = actually delete.

    Returns: total, keeping, `unmanaged_skipped`, and
    `would_delete`/`deleted` + `failed` lists of {workout_id, name,
    created}.
    """
    from datetime import date as _date, timedelta as _td

    from tools.scheduling import list_scheduled_workouts as _lsw

    g = _client()
    all_w: list[dict] = []
    start = 0
    while True:
        batch = g.get_workouts(start, 100) or []
        all_w.extend(batch)
        if len(batch) < 100:
            break
        start += 100

    today = _date.today()
    horizon = today + _td(days=730)
    future = _lsw(today.isoformat(), horizon.isoformat())
    fut_ids = {w["workout_id"] for w in future}

    import sqlite3 as _sqlite3

    with _sqlite3.connect(garmin_sync.DB_PATH) as conn:
        try:
            registry = {
                r[0] for r in conn.execute("SELECT workout_id FROM created_workouts")
            }
        except _sqlite3.OperationalError:
            registry = set()

    seen: set = set()
    candidates = [
        {
            "workout_id": w["workoutId"],
            "name": w.get("workoutName"),
            "created": (w.get("createdDate") or "")[:10],
        }
        for w in all_w
        if w["workoutId"] not in fut_ids
        and not (w["workoutId"] in seen or seen.add(w["workoutId"]))
    ]
    stale = [c for c in candidates if c["workout_id"] in registry]
    unmanaged = [c for c in candidates if c["workout_id"] not in registry]

    result: dict = {
        "total_templates": len(all_w),
        "keeping_future_scheduled": len(all_w) - len(candidates),
        "unmanaged_skipped": unmanaged,
        "dry_run": dry_run,
    }
    if dry_run:
        result["would_delete"] = stale
        result["next_step"] = (
            "Show the user this list grouped by `created`; re-run with "
            "dry_run=False only after they confirm the items."
        )
        return result

    deleted, failed = [], []
    for w in stale:
        try:
            g.delete_workout(w["workout_id"])
            deleted.append(w)
        except Exception as e:
            failed.append({**w, "error": f"{type(e).__name__}: {e}"})
    result["deleted"] = deleted
    result["failed"] = failed
    result["watch_note"] = (
        "Connect is clean, but the watch's own Treningsøkter list keeps "
        "orphaned entries until a Garmin Express/USB sync or manual "
        "on-device deletion."
    )
    return result

