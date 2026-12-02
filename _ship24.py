"""Shared internals for the Ship24 plugin tools.

Every tool needs the same configuration handling, HTTP client, courier lookup
and response formatting. Tools import this module by putting the plugin root
on sys.path, the same location they use to reach ../config.json:

    import pathlib
    import sys

    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

    import _ship24
"""

import json
import pathlib
import time
from urllib.parse import quote

import requests

ROOT = pathlib.Path(__file__).resolve().parent

API_BASE_URL = "https://api.ship24.com/public/v1"

# The plugin runner kills a tool after 30 seconds, so the whole operation is
# bounded by one deadline below that. Every request derives its own timeout
# from the time left rather than using a fixed per-request timeout: a single
# slow request could otherwise consume several per-request budgets and push
# the tool past the kill, which surfaces as a crash instead of a timeout.
DEADLINE_SECONDS = 25


class ToolError(Exception):
    """Fatal, user-facing error whose message is safe to print."""


def load_config() -> dict:
    with (ROOT / "config.json").open() as config_file:
        return json.load(config_file)


def api_deadline() -> float:
    """Start the overall time budget for one tool run."""
    return time.monotonic() + DEADLINE_SECONDS


def remaining_timeout(deadline: float) -> float:
    """Return the seconds left in the run's time budget, possibly negative."""
    return deadline - time.monotonic()


def api_request(
    method: str,
    path: str,
    api_key: str,
    deadline: float,
    body: dict | None = None,
) -> tuple[int, dict]:
    """Send one API request and return its status code and parsed body.

    Non-2xx responses are returned rather than raised so that callers can
    recognise documented outcomes of their own endpoint (a not-found search,
    a refused tracker update). Callers that have no such outcome to handle
    pass the response through require_success.
    """
    timeout = remaining_timeout(deadline)
    if timeout <= 0:
        # Never start a request with no budget left: it would run past the
        # runner's kill. Raising Timeout instead lets the caller's existing
        # timeout handling report a clean "ask again" state.
        raise requests.Timeout("the time budget for this run is exhausted")
    response = requests.request(
        method,
        f"{API_BASE_URL}{path}",
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
        timeout=timeout,
    )
    try:
        payload = response.json()
    except ValueError as error:
        # ValueError covers requests' JSONDecodeError. A proxy or outage page
        # is a loud failure, not an empty result; report it as such instead of
        # letting a traceback from a third-party library reach the assistant.
        raise ToolError(
            f"Ship24 returned a non-JSON response (HTTP {response.status_code})."
        ) from error
    if not isinstance(payload, dict):
        raise ToolError(
            f"Ship24 returned an unexpected response (HTTP {response.status_code})."
        )
    return response.status_code, payload


def api_error_message(status: int, body: dict) -> str:
    """Render Ship24's errors[].code and errors[].message for a failed call."""
    errors = body.get("errors") or []
    details = "; ".join(
        f"{error.get('code')}: {error.get('message')}" for error in errors
    )
    if not details:
        return f"Ship24 returned HTTP {status}."
    return f"Ship24 returned HTTP {status}: {details}"


def require_success(status: int, body: dict) -> None:
    if 200 <= status < 300:
        return
    raise ToolError(api_error_message(status, body))


def error_codes(body: dict) -> list[str]:
    return [str(error.get("code")) for error in body.get("errors") or []]


def quote_path_segment(value: str) -> str:
    # Tracking numbers may legally contain "/" (Ship24's pattern allows it),
    # which would otherwise be read as a path separator and hit another
    # endpoint. safe="" percent-encodes every reserved character.
    return quote(value, safe="")


def extract_trackings(body: dict) -> list[dict]:
    trackings = (body.get("data") or {}).get("trackings")
    if not isinstance(trackings, list):
        raise ToolError("Ship24 returned an unexpected response without trackings.")
    return trackings


def search_trackings(tracking_number: str, api_key: str, deadline: float) -> list[dict]:
    """Return the tracking results Ship24 already holds for a number.

    This endpoint creates nothing and costs no quota, which is why it runs
    before any tracker is created. A 404 with tracker_not_found is the
    documented answer for a number that has no tracker yet, so it becomes an
    empty list; any other error stays fatal.
    """
    status, body = api_request(
        "GET",
        f"/trackers/search/{quote_path_segment(tracking_number)}/results",
        api_key,
        deadline,
    )
    if status == 404 and error_codes(body) == ["tracker_not_found"]:
        return []
    require_success(status, body)
    return extract_trackings(body)


def create_tracking(
    tracking_number: str,
    api_key: str,
    deadline: float,
    courier_code: str | None = None,
) -> list[dict]:
    """Create a tracker (or reuse the existing one) and return its results.

    Ship24 may take up to a minute to answer on the very first call for a
    number, which is why the caller treats a timeout as pending rather than
    as a failure: the tracker can exist even when the answer does not arrive.
    """
    payload: dict = {"trackingNumber": tracking_number}
    if courier_code is not None:
        payload["courierCode"] = [courier_code]
    status, body = api_request("POST", "/trackers/track", api_key, deadline, payload)
    require_success(status, body)
    trackings = extract_trackings(body)
    if not trackings:
        # A successful create must yield the tracker's results. An empty list
        # here is not "the package has no data", it is a response we cannot
        # interpret, and returning it would look like an empty result.
        raise ToolError("Ship24 accepted the tracker but returned no tracking results.")
    return trackings


def set_courier(
    tracker_id: str, courier_code: str, api_key: str, deadline: float
) -> str | None:
    """Set the courier on an existing tracker.

    Returns None when Ship24 accepted the change. Returns Ship24's message
    when it refused with tracker_not_updatable, which is documented for
    trackers whose shipment has already been processed: that is a normal
    outcome, not an error, and the caller reports it next to the results.
    """
    status, body = api_request(
        "PATCH",
        f"/trackers/{quote_path_segment(tracker_id)}",
        api_key,
        deadline,
        {"courierCode": [courier_code]},
    )
    if 200 <= status < 300:
        return None
    if status == 400 and error_codes(body) == ["tracker_not_updatable"]:
        errors = body.get("errors") or []
        return str(errors[0].get("message") or "tracker_not_updatable")
    raise ToolError(api_error_message(status, body))


def tracker_courier_codes(tracking: dict) -> list[str]:
    """Return the courier codes recorded on the tracker itself.

    Ship24 types courierCode as either a string or an array of strings. The
    list is often empty even when tracking works, because Ship24 only records
    a courier there once one was supplied. That is why the PATCH decision in
    track_package must use this function: an event's courierCode does not mean
    the tracker already covers that courier.
    """
    codes = (tracking.get("tracker") or {}).get("courierCode")
    if codes is None:
        return []
    if isinstance(codes, str):
        return [codes]
    return [str(code) for code in codes]


def courier_codes(tracking: dict) -> list[str]:
    """Return the courier codes to show for a tracking result.

    The tracker's own codes come first, then the distinct non-null courier
    codes carried by its events. Events list the courier that actually
    reported each update, so a tracker whose courierCode was never set still
    shows who is handling the parcel; order is preserved so the most recent
    event's courier appears right after the explicitly set ones.
    """
    codes = tracker_courier_codes(tracking)
    for event in tracking.get("events") or []:
        code = event.get("courierCode")
        if code and code not in codes:
            codes.append(code)
    return codes


def format_tracking(tracking: dict) -> dict:
    """Reduce one tracking result to the fields a person asks about."""
    tracker = tracking.get("tracker") or {}
    shipment = tracking.get("shipment") or {}
    delivery = shipment.get("delivery") or {}

    result = {
        "tracking_number": tracker.get("trackingNumber"),
        "status": shipment.get("statusMilestone"),
        "courier_codes": courier_codes(tracking),
        "origin_country": shipment.get("originCountryCode"),
        "destination_country": shipment.get("destinationCountryCode"),
        # Ship24 documents events as newest first and carries all events for
        # API responses, so the order is preserved rather than re-sorted:
        # occurrenceDatetime values can carry different UTC offsets, and
        # string-sorting them would not order them correctly.
        "events": [
            {
                "time": event.get("occurrenceDatetime"),
                "status": event.get("status"),
                "location": event.get("location"),
                "courier_code": event.get("courierCode"),
            }
            for event in tracking.get("events") or []
        ],
    }
    estimated_delivery = delivery.get("estimatedDeliveryDate")
    if estimated_delivery:
        result["estimated_delivery"] = estimated_delivery
    return result


def format_tracking_summary(tracking: dict) -> dict:
    """Reduce one tracking result to the short form list_packages returns.

    Only the latest event is kept: a package list is scanned for "where is
    it now", and carrying the full history for every shipment would dwarf
    the rest of the list in the assistant's context. Events are documented
    newest first, so the first one is the latest.
    """
    tracker = tracking.get("tracker") or {}
    shipment = tracking.get("shipment") or {}
    delivery = shipment.get("delivery") or {}
    events = tracking.get("events") or []

    result = {
        "tracking_number": tracker.get("trackingNumber"),
        "status": shipment.get("statusMilestone"),
        "courier_codes": courier_codes(tracking),
    }
    if events:
        latest = events[0]
        result["latest_event"] = {
            "time": latest.get("occurrenceDatetime"),
            "status": latest.get("status"),
            "location": latest.get("location"),
        }
    estimated_delivery = delivery.get("estimatedDeliveryDate")
    if estimated_delivery:
        result["estimated_delivery"] = estimated_delivery
    return result


def tracker_results(tracker_id: str, api_key: str, deadline: float) -> dict:
    """Return the single tracking result that belongs to a tracker.

    Unlike the by-number search, a trackerId is unique, so Ship24 always
    answers with exactly one tracking; anything else is a response this
    code cannot interpret and must not be reported as an empty package.
    """
    status, body = api_request(
        "GET",
        f"/trackers/{quote_path_segment(tracker_id)}/results",
        api_key,
        deadline,
    )
    require_success(status, body)
    trackings = extract_trackings(body)
    if len(trackings) != 1:
        raise ToolError(
            f"Ship24 returned {len(trackings)} tracking results for one tracker."
        )
    return trackings[0]


def unsubscribe_tracker(tracker_id: str, api_key: str, deadline: float) -> None:
    """Unsubscribe a tracker so Ship24 stops searching and listing it.

    The tracker's existing results stay fetchable by id; unsubscribing only
    stops new data and removes the tracker from the list of active trackers.
    """
    status, body = api_request(
        "PATCH",
        f"/trackers/{quote_path_segment(tracker_id)}",
        api_key,
        deadline,
        {"isSubscribed": False},
    )
    require_success(status, body)


def list_couriers(api_key: str, deadline: float) -> list[dict]:
    status, body = api_request("GET", "/couriers", api_key, deadline)
    require_success(status, body)
    couriers = (body.get("data") or {}).get("couriers")
    if not isinstance(couriers, list):
        raise ToolError("Ship24 returned an unexpected courier list.")
    return couriers


def _courier_candidates(query: str, candidates: list[dict]) -> str:
    if not candidates:
        return (
            f"No Ship24 courier matches '{query}'. Check the courier name or "
            "code and try again."
        )
    listing = ", ".join(
        f"{courier.get('courierCode')} ({courier.get('courierName')})"
        for courier in candidates[:10]
    )
    return (
        f"'{query}' does not name a single Ship24 courier. Candidates: "
        f"{listing}. Retry with one of these codes."
    )


def resolve_courier(couriers: list[dict], query: str) -> str:
    """Resolve a user-supplied courier code or name to a Ship24 courier code.

    A supplied courier must never be silently ignored, so every failure mode
    raises ToolError with candidates to pick from.
    """
    query = query.strip()
    if not query:
        raise ToolError("The 'courier' parameter is empty.")

    for courier in couriers:
        if courier.get("courierCode") == query:
            return query

    name_matches = [
        courier
        for courier in couriers
        if str(courier.get("courierName") or "").lower() == query.lower()
    ]
    if len(name_matches) == 1:
        return str(name_matches[0]["courierCode"])
    if len(name_matches) > 1:
        raise ToolError(_courier_candidates(query, name_matches))

    lowered = query.lower()
    candidates = [
        courier
        for courier in couriers
        if lowered in str(courier.get("courierCode") or "").lower()
        or lowered in str(courier.get("courierName") or "").lower()
    ]
    raise ToolError(_courier_candidates(query, candidates))
