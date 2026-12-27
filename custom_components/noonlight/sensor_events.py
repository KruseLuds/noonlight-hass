"""Sensor events for an active Noonlight alarm.

The Dispatch API accepts device events for an alarm that already exists
(``POST /alarms/{alarm_id}/events``). Noonlight shows them to its dispatchers
and to first responders, so they carry what the free-text instructions cannot:
which sensor started the alarm, and what other sensors saw afterwards.

This module

- maps Home Assistant entities to the attributes and values Noonlight accepts,
- sends the sensors that started an alarm,
- keeps sending later changes of selected sensors for a limited time,
- polls the alarm status, so Home Assistant learns when Noonlight cancels it.

Nothing here may affect the alarm itself: it runs in a background task after
the alarm exists, and every failure is logged and reported as an event only.
Nothing here runs unless sensor events are enabled in the integration options.
"""

import asyncio
import logging
import re
from datetime import timedelta, timezone
from urllib.parse import urlsplit

import aiohttp

import homeassistant.util.dt as dt_util
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .const import CONST_ALARM_STATUS_CANCELED

_LOGGER = logging.getLogger(__name__)

# Dispatch API event types.
EVENT_TYPE_SENSOR = "alarm.device.activated_alarm"
EVENT_TYPE_PERSON = "alarm.person.activated_alarm"
EVENT_TYPE_CHANGE = "alarm.device.value_changed"

# Home Assistant event reporting the result of each upload.
EVENT_NOONLIGHT_SENSOR_EVENTS = "noonlight_sensor_events"

# binary_sensor device_class -> (Noonlight attribute, tripped value, normal
# value). Classes that are not listed have no Noonlight attribute. That includes
# carbon_monoxide: it must be described in the alarm text, never sent as smoke,
# and heat. Also left out on purpose: presence (on means somebody is home, often
# a phone) and moving (a device that moves, e.g. a cover), which would mislead
# as "motion detected". Occupancy is a room sensor, so it is sent as motion.
_CONTACT = ("contact", "open", "closed")
_MOTION = ("motion", "detected", "cleared")
BINARY_SENSOR_ATTRIBUTES = {
    "door": _CONTACT,
    "garage_door": _CONTACT,
    "opening": _CONTACT,
    "window": _CONTACT,
    "motion": _MOTION,
    "occupancy": _MOTION,
    "smoke": ("smoke", "detected", "clear"),
    "moisture": ("water_leak", "detected", "cleared"),
    "cold": ("freeze", "detected", "cleared"),
    "connectivity": ("network_connection", "lost", "established"),
    "lock": ("lock", "unlocked", "locked"),
}
# States that say nothing about the entity.
NO_STATE = ("unavailable", "unknown")
# Every other class trips when the binary_sensor turns on.
TRIPS_WHEN_OFF = {"connectivity"}

MAX_EVENTS_PER_REQUEST = 25  # Limit of the Dispatch API.
MAX_CHANGES_PER_SENSOR = 50  # Per alarm, against a sensor that never stops flapping.
MAX_FOLLOW_MINUTES = 120
DEFAULT_FOLLOW_MINUTES = 30

# Seconds.
BATCH_DELAY = 2
MOTION_REPEAT_INTERVAL = 60
STATUS_INTERVAL = 60
REQUEST_TIMEOUT = 15
LAST_SEND = 10  # For what was seen before the following time was up.
RETRY_DELAYS = (2, 5, 15)


_DISPATCH_PATH = re.compile(r"(?:^|/)dispatch/v\d+/?$")


class AlarmCanceled(Exception):
    """Noonlight refused an event because the alarm is canceled."""


def is_dispatch_endpoint(url):
    """Return True for a Dispatch API base URL, the only API with sensor events."""
    try:
        parts = urlsplit(str(url).strip())
    except ValueError:
        return False
    return bool(parts.scheme in ("http", "https") and _DISPATCH_PATH.search(parts.path))


def parse_entity_ids(value):
    """Return entity IDs from a list, a mapping, or a comma-separated string."""
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    try:
        entity_ids = [str(item).strip().lower() for item in value]
    except TypeError:
        _LOGGER.warning("Ignoring invalid entity IDs: %s", value)
        return []
    return list(dict.fromkeys(item for item in entity_ids if item))


def parse_follow_minutes(value):
    """Return the minutes to follow an alarm, limited to a sane range."""
    if value is None or value == "":
        return DEFAULT_FOLLOW_MINUTES
    try:
        return max(0.0, min(float(value), float(MAX_FOLLOW_MINUTES)))
    except (TypeError, ValueError):
        _LOGGER.warning("Ignoring invalid follow_minutes: %s", value)
        return DEFAULT_FOLLOW_MINUTES


def _attribute_values(state):
    """Return (attribute, tripped value, normal value), or None if unsupported."""
    domain = state.entity_id.partition(".")[0]
    if domain == "lock":
        return BINARY_SENSOR_ATTRIBUTES["lock"]
    if domain == "binary_sensor":
        return BINARY_SENSOR_ATTRIBUTES.get(state.attributes.get("device_class"))
    return None


def _is_tripped(state):
    """Return True/False for tripped/normal, None if the state says neither."""
    if state.state in ("on", "unlocked", "open"):
        on = True
    elif state.state in ("off", "locked"):
        on = False
    else:
        return None
    return on != (state.attributes.get("device_class") in TRIPS_WHEN_OFF)


def _device_meta(hass, state):
    """Return the fields that tell Noonlight which device it is.

    The ID keeps sensors with the same name apart. Noonlight refuses a request
    that contains two identical events.
    """
    name = str(state.name)
    model = manufacturer = area_id = None
    entry = er.async_get(hass).async_get(state.entity_id)
    if entry is not None:
        area_id = entry.area_id
        device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
        if device is not None:
            model = device.model
            manufacturer = device.manufacturer
            area_id = area_id or device.area_id
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    # The API has no field for the room, so it goes into the name.
    if area is not None and not re.search(
        rf"(?<!\w){re.escape(area.name)}(?!\w)", name, re.IGNORECASE
    ):
        name = f"{name} ({area.name})"
    return {
        "device_id": state.entity_id,
        "device_name": name,
        "device_model": model or "Unknown",
        "device_manufacturer": manufacturer or "Unknown",
    }


def build_event(hass, state, event_type, *, tripped, when):
    """Return one Dispatch API event for a state, or None if it has no equivalent."""
    values = _attribute_values(state)
    if values is None:
        return None
    attribute, tripped_value, normal_value = values
    when = when.astimezone(timezone.utc)
    return {
        "event_type": event_type,
        "event_time": when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z",
        "meta": {
            "attribute": attribute,
            "value": tripped_value if tripped else normal_value,
            **_device_meta(hass, state),
        },
    }


def last_values(hass, entity_ids):
    """Return {entity_id: tripped} before an alarm is created. Never raises.

    Creating the alarm takes a few seconds. Whatever differs afterwards changed
    in the meantime. Motion is left out: it counts whenever it is detected.
    """
    values = {}
    try:
        for entity_id in parse_entity_ids(entity_ids):
            state = hass.states.get(entity_id)
            attribute = _attribute_values(state) if state else None
            if attribute and attribute[0] != "motion" and _is_tripped(state) is not None:
                values[entity_id] = _is_tripped(state)
    except Exception:
        _LOGGER.exception("Could not read the sensors to follow")
    return values


class SensorRecorder:
    """Record the sensors from before the alarm request on.

    Creating the alarm takes a few seconds. A door that opens and closes again
    in that time looks unchanged afterwards, so every change is kept and handed
    to the reporter, which then takes over the same subscription: there is no
    moment in which a change could be lost.
    """

    def __init__(self, hass, sensors=None, follow_sensors=None, alarm_panel=None):
        """Take the snapshot and start recording."""
        self.started = dt_util.utcnow()
        self.known = last_values(hass, follow_sensors)
        # entity_id -> state before the alarm request, None if there was none.
        self.states = {
            entity_id: hass.states.get(entity_id)
            for entity_id in (
                *parse_entity_ids(sensors),
                *parse_entity_ids(follow_sensors),
                *parse_entity_ids(alarm_panel)[:1],
            )
        }
        self._events = []
        self._sink = None
        self._unsubscribe = None
        self.adopted = False  # True once a reporter owns it
        entity_ids = [*parse_entity_ids(follow_sensors), *parse_entity_ids(alarm_panel)[:1]]
        if entity_ids:
            try:
                self._unsubscribe = async_track_state_change_event(
                    hass, entity_ids, self._state_changed
                )
            except Exception:
                _LOGGER.exception("Could not follow the sensors")

    @callback
    def _state_changed(self, event):
        if self._sink is not None:
            self._sink(event)
        else:
            self._events.append(event)

    @callback
    def async_hand_over(self, sink):
        """Replay the recorded changes into sink, then send every new one there."""
        events, self._events = self._events, []
        for event in events:
            sink(event)
        self._sink = sink

    @callback
    def async_close(self):
        """Stop recording. Safe to call more than once."""
        self._sink = None
        self._events = []
        if self._unsubscribe is not None:
            self._unsubscribe, unsubscribe = None, self._unsubscribe
            unsubscribe()


class SensorEventReporter:
    """Send sensor events for one alarm and watch its status."""

    def __init__(
        self,
        hass,
        session,
        *,
        alarm_id,
        api_endpoint,
        token,
        renew_token,
        on_canceled,
        recorder,
        sensors=(),
        follow_sensors=(),
        follow_minutes=DEFAULT_FOLLOW_MINUTES,
        alarm_panel=None,
        by_person=False,
    ):
        """Prepare reporting. Nothing is sent before async_run.

        renew_token is None for a token that cannot be renewed. recorder was
        started before the alarm request; the reporter takes it over and closes
        it when it is done.
        """
        self.hass = hass
        self._session = session
        self._alarm_id = alarm_id
        self._url = f"{api_endpoint.rstrip('/')}/alarms/{alarm_id}"
        self._token = token
        self._renew_token = renew_token
        self._on_canceled = on_canceled
        self._sensors = list(sensors)
        self._follow_sensors = list(follow_sensors)
        self._follow_seconds = follow_minutes * 60
        self._alarm_panel = alarm_panel
        self._by_person = by_person
        self._queue = asyncio.Queue()
        self._recorder = recorder
        self._alarm_time = recorder.started
        self._known = dict(recorder.known)  # entity_id -> last value, True if tripped
        self._deadline = None  # loop time after which nothing is sent anymore
        self._following = False
        self._panel_state = None  # last state the alarm panel really reported
        self._end = None  # loop time at which the following time is up
        self._changes = {}  # entity_id -> number of changes
        self._last_motion = {}  # entity_id -> time of the last motion sent

    # ----- what to send -------------------------------------------------

    def _trigger_events(self):
        """Return the events for the sensors that started the alarm.

        A sensor may have been back to normal when the alarm was requested, for
        example a door that closed during the entry delay. It did trip, but its
        state no longer says when. What it did after the request is a change.
        """
        event_type = EVENT_TYPE_PERSON if self._by_person else EVENT_TYPE_SENSOR
        events = []
        for entity_id in self._sensors:
            before = self._recorder.states.get(entity_id)
            state = self.hass.states.get(entity_id) or before
            event = None
            if state is not None:
                known = before is not None and _is_tripped(before) and not self._by_person
                when = before.last_changed if known else self._alarm_time
                event = build_event(self.hass, state, event_type, tripped=True, when=when)
            if event:
                events.append(event)
                self._known[entity_id] = True
                self._last_motion[entity_id] = when
            else:
                _LOGGER.warning(
                    "%s has no Noonlight sensor event; only the alarm text describes it",
                    entity_id,
                )
        return events

    def _news(self, state):
        """Return the event for a followed sensor, or None if it is nothing new.

        Compares with the last known value, not with the previous state: a
        sensor may have been unavailable in between, or have changed while the
        alarm was being created.
        """
        values, tripped = _attribute_values(state), _is_tripped(state)
        if values is None or tripped is None:
            return None
        entity_id = state.entity_id
        known = self._known.get(entity_id)
        self._known[entity_id] = tripped
        if values[0] == "motion":
            # "Cleared" only means a timer in the sensor ran out, so it is not
            # sent, and neither is the next "detected" shortly after.
            last = self._last_motion.get(entity_id)
            if not tripped or known or (
                last is not None
                and 0 <= (state.last_changed - last).total_seconds() < MOTION_REPEAT_INTERVAL
            ):
                return None
            self._last_motion[entity_id] = state.last_changed
        else:
            # Not known: it was unavailable. Then only a tripped value is news.
            if tripped == bool(known):
                return None
            count = self._changes[entity_id] = self._changes.get(entity_id, 0) + 1
            if count > MAX_CHANGES_PER_SENSOR:
                if count == MAX_CHANGES_PER_SENSOR + 1:
                    _LOGGER.warning("%s changes too often; no longer reported", entity_id)
                return None
        when = state.last_changed
        if entity_id in self._sensors and when <= self._alarm_time:
            # A door that started the alarm and closed before it must not look
            # as if it closed first (see _trigger_events).
            when = self._alarm_time + timedelta(milliseconds=1)
        return build_event(self.hass, state, EVENT_TYPE_CHANGE, tripped=tripped, when=when)

    @callback
    def _state_changed(self, event):
        """Queue a change of a followed sensor, or stop once the panel is disarmed."""
        if not self._following or self.hass.loop.time() >= self._end:
            return
        new = event.data["new_state"]
        if event.data["entity_id"] != self._alarm_panel:
            self._queue_news(new)
        elif new is not None and new.state not in NO_STATE:
            before, self._panel_state = self._panel_state, new.state
            if new.state == "disarmed" and before != "disarmed":
                # From here on the sensors see the people who disarmed the alarm.
                self._following = False

    @callback
    def _queue_news(self, state):
        """Queue the event for a state of a followed sensor if it is news."""
        if state is not None and (item := self._news(state)):
            self._queue.put_nowait(item)

    def _take_queue(self):
        """Return everything that is waiting to be sent."""
        items = []
        while not self._queue.empty():
            items.append(self._queue.get_nowait())
        return items

    @callback
    def _start_following(self):
        """Queue what the followed sensors saw since the alarm was requested."""
        if not self._follow_sensors or self._follow_seconds <= 0:
            self._recorder.async_close()
            return
        before = self._recorder.states
        panel = before.get(self._alarm_panel)
        if panel is not None and panel.state not in NO_STATE:
            self._panel_state = panel.state
        if self._panel_state == "disarmed":
            # Nothing to follow, unless the panel was triggered together with
            # the alarm, for example by a panic button.
            panel = self.hass.states.get(self._alarm_panel)
            if panel is None or panel.state in ("disarmed", *NO_STATE):
                self._recorder.async_close()
                return
        self._following = True
        # Motion that was detected at the time counts, even if it is over by
        # now, and so does a door that started the alarm and was closed.
        for entity_id in self._follow_sensors:
            self._queue_news(before.get(entity_id))
        # Then every change since, also one that was undone, and from here on
        # every new one, until the panel is disarmed.
        self._recorder.async_hand_over(self._state_changed)
        if self._following:
            for entity_id in self._follow_sensors:
                self._queue_news(self.hass.states.get(entity_id))

    # ----- talking to Noonlight -----------------------------------------

    async def _request(self, method, path, body=None):
        """Call the Dispatch API. Returns (status, parsed body or None).

        A 401 renews the token and repeats the request once. If Noonlight
        refuses the new token too, no request renews again. Nothing runs past
        the deadline, once there is one.
        """
        async with asyncio.timeout_at(self._deadline):
            return await self._request_renewing(method, path, body)

    async def _request_renewing(self, method, path, body):
        status, data = await self._request_once(method, path, body)
        if status == 401 and self._renew_token is not None:
            token = await self._renew_token()
            if token:
                self._token = token
                status, data = await self._request_once(method, path, body)
                if status == 401:
                    self._renew_token = None
        return status, data

    async def _request_once(self, method, path, body):
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with self._session.request(
                method,
                f"{self._url}/{path}",
                json=body,
                headers={"Authorization": f"Bearer {self._token}"},
            ) as resp:
                # A created event is answered without a documented body.
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = None
                return resp.status, data

    async def _post_events(self, events):
        """Post one batch. Returns None when accepted, otherwise the error."""
        delays = iter(RETRY_DELAYS)
        while True:
            try:
                status, data = await self._request("POST", "events", events)
            except (aiohttp.ClientError, TimeoutError) as err:
                error = type(err).__name__
            else:
                if 200 <= status < 300:
                    return None
                data = data if isinstance(data, dict) else {}
                error = f"HTTP {status} {data.get('key') or ''} {data.get('details') or ''}".strip()
                if data.get("key") == "alarm_canceled":
                    raise AlarmCanceled(error)
                # A 401 is temporary while the token can still be renewed.
                if not (
                    status == 429
                    or status >= 500
                    or (status == 401 and self._renew_token is not None)
                ):
                    return error
            delay = next(delays, None)
            if delay is None:
                return error
            if self._deadline is not None and self.hass.loop.time() + delay >= self._deadline:
                return f"{error}; reporting time is up"
            await asyncio.sleep(delay)

    async def _send(self, events):
        """Send events in batches and report the result to Home Assistant."""
        for start in range(0, len(events), MAX_EVENTS_PER_REQUEST):
            batch = events[start : start + MAX_EVENTS_PER_REQUEST]
            error = canceled = None
            if self._deadline is not None and self.hass.loop.time() >= self._deadline:
                error = "reporting time is up"
            else:
                try:
                    error = await self._post_events(batch)
                except AlarmCanceled as err:
                    error, canceled = str(err), err
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    _LOGGER.exception("Unexpected error sending sensor events")
                    error = f"Unexpected error: {type(err).__name__}"
            result = {
                "alarm_id": self._alarm_id,
                "success": error is None,
                "events": [
                    {
                        "event_type": item["event_type"],
                        "device_name": item["meta"]["device_name"],
                        "value": item["meta"]["value"],
                    }
                    for item in batch
                ],
            }
            if error is not None:
                result["error"] = error
                _LOGGER.warning(
                    "Noonlight did not accept %d sensor event(s) for alarm %s: %s. "
                    "The alarm itself is not affected",
                    len(batch),
                    self._alarm_id,
                    error,
                )
            self.hass.bus.async_fire(EVENT_NOONLIGHT_SENSOR_EVENTS, result)
            if canceled is not None:
                raise canceled

    def _report_error(self, error):
        """Fire a failed result that belongs to no batch, e.g. an unexpected error."""
        try:
            self.hass.bus.async_fire(
                EVENT_NOONLIGHT_SENSOR_EVENTS,
                {"alarm_id": self._alarm_id, "success": False, "events": [], "error": error},
            )
        except Exception:
            _LOGGER.exception("Could not report a sensor events failure")

    async def _is_canceled(self):
        """Return True if canceled, False if not, None if the status is off limits."""
        try:
            # Not longer: the time after it is for what the sensors saw.
            async with asyncio.timeout_at(self._end):
                status, data = await self._request("GET", "status")
        except (aiohttp.ClientError, TimeoutError):
            return False
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Unexpected error checking the Noonlight alarm status")
            return False
        if status == 403 or (status == 401 and self._renew_token is None):
            _LOGGER.info("This Noonlight token may not read the alarm status (HTTP %s)", status)
            return None
        return (
            status == 200
            and isinstance(data, dict)
            and data.get("status") == CONST_ALARM_STATUS_CANCELED
        )

    # ----- the task -----------------------------------------------------

    async def async_run(self):
        """Send the first events, then follow the alarm until it is over."""
        try:
            loop = self.hass.loop
            self._end = loop.time() + self._follow_seconds
            trigger = self._trigger_events()
            self._start_following()
            # A separate request: nothing may keep the trigger from arriving.
            # Its only limit is its number of retries (see RETRY_DELAYS).
            await self._send(trigger)
            # Everything else ends with the following time, whatever requests,
            # retries and batches take. Only what was seen until then may still
            # be on its way for a moment.
            self._deadline = max(self._end, loop.time()) + LAST_SEND
            await self._send(self._take_queue())
            await self._follow()
        except AlarmCanceled:
            self._on_canceled()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.exception("Reporting sensors for Noonlight alarm %s failed", self._alarm_id)
            self._report_error(f"Unexpected error: {type(err).__name__}")
        finally:
            self._following = False
            self._recorder.async_close()

    async def _follow(self):
        """Send queued changes and poll the status until the time is up."""
        loop, end = self.hass.loop, self._end
        next_poll = loop.time() + STATUS_INTERVAL
        while (now := loop.time()) < end:
            if next_poll is not None and now >= next_poll:
                canceled = await self._is_canceled()
                if canceled:
                    self._on_canceled()
                    return
                next_poll = None if canceled is None else loop.time() + STATUS_INTERVAL
                continue
            wake = end if next_poll is None else min(end, next_poll)
            try:
                async with asyncio.timeout_at(wake):
                    batch = [await self._queue.get()]
            except TimeoutError:
                continue
            await asyncio.sleep(max(0, min(BATCH_DELAY, end - loop.time())))
            await self._send(batch + self._take_queue())
        # Nothing seen in time is dropped: it is sent now or reported as failed.
        await self._send(self._take_queue())
