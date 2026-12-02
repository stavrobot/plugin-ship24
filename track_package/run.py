#!/usr/bin/env -S uv run
# /// script
# dependencies = ["requests"]
# ///

import json
import pathlib
import sys

import requests

# The shared root module holds config handling, the HTTP client, courier
# resolution and result formatting. It lives at the plugin root so that
# sibling tools can reuse it the same way.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import _ship24
from _ship24 import ToolError

PENDING_NOTE = (
    "Ship24 did not answer within 25 seconds, so the tracking result is "
    "unknown. It may still be creating the tracker or fetching results from "
    "the courier. Ask again in about a minute with the same tracking number: "
    "repeating the same lookup is free if the tracker was created, so it does "
    "not use more of the monthly quota."
)

COURIER_SET_NOTE = (
    "The courier was changed to {code}. Ship24 fetches the new courier's "
    "data in the background, so the events above may still be the previous "
    "courier's until it catches up."
)


def track(
    tracking_number: str,
    api_key: str,
    deadline: float,
    courier_code: str | None,
) -> dict:
    trackings = _ship24.search_trackings(tracking_number, api_key, deadline)

    if not trackings:
        # No tracker exists, so this is the only call that can consume quota.
        created = _ship24.create_tracking(
            tracking_number, api_key, deadline, courier_code
        )
        return {
            "trackings": [_ship24.format_tracking(tracking) for tracking in created]
        }

    results = []
    for tracking in trackings:
        result = _ship24.format_tracking(tracking)
        # The decision uses the tracker's own codes, not the displayed ones:
        # an event's courierCode only says who reported an update, not that
        # the tracker was ever set to that courier.
        tracker_codes = _ship24.tracker_courier_codes(tracking)
        if courier_code is not None and courier_code not in tracker_codes:
            tracker_id = (tracking.get("tracker") or {}).get("trackerId")
            if not tracker_id:
                raise ToolError(
                    "Ship24 returned a tracker without an id, so the courier "
                    "cannot be changed."
                )
            refused = _ship24.set_courier(tracker_id, courier_code, api_key, deadline)
            if refused is None:
                result["note"] = COURIER_SET_NOTE.format(code=courier_code)
            else:
                # The override was refused but the existing results are still
                # valid and worth returning; the note stops the assistant from
                # claiming the courier was changed.
                result["note"] = (
                    f"Ship24 refused to change the courier to {courier_code}: "
                    f"{refused} The results above are from the courier Ship24 "
                    "already had on this tracker."
                )
        results.append(result)

    return {"trackings": results}


def main() -> None:
    params = json.load(sys.stdin)

    tracking_number = str(params.get("tracking_number") or "").strip()
    if not tracking_number:
        raise ToolError("Missing required parameter: tracking_number")

    config = _ship24.load_config()
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        raise ToolError("No api_key is set in config.json.")

    deadline = _ship24.api_deadline()

    # Resolving a supplied courier fails before any tracker is created, so a
    # misspelled name never costs quota.
    try:
        courier_code = None
        if "courier" in params:
            courier_code = _ship24.resolve_courier(
                _ship24.list_couriers(api_key, deadline), params["courier"]
            )

        result = track(tracking_number, api_key, deadline, courier_code)
    except requests.Timeout:
        # The tracker may exist despite the missing answer, so a timeout is a
        # "ask again" state rather than a failure. The courier lookup is inside
        # this block because a slow /couriers call must produce the same answer
        # rather than a crash.
        result = {"trackings": [], "note": PENDING_NOTE}

    json.dump(result, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except ToolError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
