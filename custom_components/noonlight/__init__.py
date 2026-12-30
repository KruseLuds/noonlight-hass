"""Noonlight integration for Home Assistant.

This module contains the runtime portion of the Noonlight integration.
It is responsible for:

- importing YAML configuration into a config entry
- registering the ``noonlight.create_alarm`` Home Assistant service
- registering the Noonlight webhook endpoint
- renewing Noonlight access tokens on demand
- creating Noonlight alarm dispatch requests
- firing Home Assistant events that make dispatch attempts observable

This fork intentionally adds runtime endpoint selection and additional event
visibility so Home Assistant automations can safely route between sandbox and
production behavior without changing integration configuration each time.

Token renewal design:

The integration does not perform background token refreshes while idle. Tokens
are renewed on demand immediately before creating an alarm. This avoids
unnecessary token endpoint traffic and ensures the token endpoint used for a
dispatch matches the runtime endpoint selected by the Home Assistant service
call.
"""

import asyncio
import logging
from datetime import timedelta

from aiohttp import ClientConnectionError, ClientPayloadError, web

import homeassistant.helpers.config_validation as cv
import homeassistant.util.dt as dt_util
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ID, CONF_LATITUDE, CONF_LONGITUDE, CONF_PIN
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

import noonlight as nl

from .const import (
    CONF_ADDRESS_LINE1,
    CONF_ADDRESS_LINE2,
    CONF_API_ENDPOINT,
    CONF_CITY,
    CONF_DEV_TOKEN,
    CONF_INSTRUCTIONS,
    CONF_NAME,
    CONF_NAME2,
    CONF_PHONE,
    CONF_PHONE2,
    CONF_SECRET,
    CONF_STATE,
    CONF_SENSOR_EVENTS,
    CONF_TOKEN_ENDPOINT,
    CONF_ZIP,
    ATTR_ALARM_CAUSE,
    ATTR_ALARM_PANEL,
    ATTR_FOLLOW_MINUTES,
    ATTR_FOLLOW_SENSORS,
    ATTR_INSTRUCTIONS,
    ATTR_SENSORS,
    ATTR_TRIGGERED_BY,
    CONST_ALARM_STATUS_ACTIVE,
    CONST_ALARM_STATUS_CANCELED,
    CONST_NOONLIGHT_HA_SERVICE_CANCEL_ALARM,
    CONST_NOONLIGHT_HA_SERVICE_CREATE_ALARM,
    CONST_NOONLIGHT_SERVICE_TYPES,
    DOMAIN,
    EVENT_NOONLIGHT_ALARM_CANCELED,
    EVENT_NOONLIGHT_ALARM_CREATED,
    EVENT_NOONLIGHT_TOKEN_REFRESHED,
    PLATFORMS,
    TRIGGERED_BY_PERSON,
)
from .sensor_events import (
    EVENT_NOONLIGHT_SENSOR_EVENTS,
    SensorEventReporter,
    SensorRecorder,
    is_dispatch_endpoint,
    parse_entity_ids,
    parse_follow_minutes,
)

_LOGGER = logging.getLogger(__name__)

# Home Assistant event names used for observability and fallback automations.
# These events are intentionally separate from dispatcher signals so YAML
# automations can listen for dispatch lifecycle events directly.
EVENT_NOONLIGHT_ALARM_ATTEMPTED = "noonlight_alarm_attempted"
EVENT_NOONLIGHT_ALARM_FAILED = "noonlight_alarm_failed"
EVENT_NOONLIGHT_WEBHOOK_RECEIVED = "noonlight_webhook_received"

# Stable webhook ID registered with Home Assistant for Noonlight dispatch events.
WEBHOOK_ID = "noonlight_dispatch_events"

# Cancel routing for each created alarm is persisted (without tokens) so a
# cancel after a restart still goes to the environment that created it.
# Entries older than this are pruned; a dispatch is long over by then.
ALARM_ROUTE_TTL = timedelta(hours=24)
ALARM_ROUTES_STORAGE_KEY = "noonlight.alarm_routes"
ALARM_ROUTES_STORAGE_VERSION = 1

# Repairs issue shown while cancel routes cannot be saved / loaded, i.e. while
# cancelling after a restart is not possible.
ISSUE_ROUTES_NOT_SAVED = "alarm_routes_not_saved"

# A stored broker token with less than this left is renewed before a cancel.
CANCEL_TOKEN_MIN_REMAINING = timedelta(minutes=5)

# Upper bound for one cancel request, so a hung connection reports failure
# instead of stalling. A token renewal before it has its own limits, see below.
CANCEL_REQUEST_TIMEOUT = timedelta(seconds=20)

# How long to wait for the answer to a token request before the next try starts,
# and the number of tries. Together they limit how long all tries may take.
# Without a limit, a token endpoint that never answers holds back an alarm, and
# the event that reports its failure, for the five minutes the shared session
# allows. After a lost connection or a temporary error the next try starts after
# a short pause instead, because the cause may last for a moment.
TOKEN_REQUEST_TIMEOUT = timedelta(seconds=20)
TOKEN_REQUEST_TRIES = 2
TOKEN_RETRY_PAUSE = timedelta(seconds=2)

# How long to wait for token requests that were canceled. They end at once, so
# this only makes sure that one that does not cannot hold back an alarm.
TOKEN_CANCEL_TIMEOUT = timedelta(seconds=1)


# YAML configuration schema retained for import/backward compatibility. Newer
# Home Assistant integrations prefer config entries, so async_setup imports YAML
# config into a config entry and raises a deprecation repair warning.
CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_ID): cv.string,
                vol.Required(CONF_SECRET): cv.string,
                vol.Required(CONF_API_ENDPOINT): cv.string,
                vol.Required(CONF_TOKEN_ENDPOINT): cv.string,
                vol.Optional(CONF_ADDRESS_LINE1): cv.string,
                vol.Optional(CONF_ADDRESS_LINE2): cv.string,
                vol.Optional(CONF_CITY): cv.string,
                vol.Optional(CONF_STATE): cv.string,
                vol.Optional(CONF_ZIP): cv.string,
                vol.Optional(CONF_NAME): cv.string,
                vol.Optional(CONF_PHONE): cv.string,
                vol.Optional(CONF_PIN): cv.string,
                vol.Optional(CONF_NAME2): cv.string,
                vol.Optional(CONF_PHONE2): cv.string,
                vol.Optional(CONF_INSTRUCTIONS): cv.string,
                vol.Inclusive(
                    CONF_LATITUDE, "coordinates", "Include both latitude and longitude"
                ): cv.latitude,
                vol.Inclusive(
                    CONF_LONGITUDE, "coordinates", "Include both latitude and longitude"
                ): cv.longitude,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up from YAML and import the YAML config into a config entry.

    Home Assistant is moving away from YAML setup for integrations. This path
    is kept so existing installations can still start, while Home Assistant is
    also asked to create/import a config entry from the YAML values.
    """
    if DOMAIN not in config:
        return True

    # Never log the values: they include the secret, the PIN and contact details.
    _LOGGER.debug("[async_setup] config fields: %s", sorted(config[DOMAIN]))

    # Inform the user that YAML setup is deprecated. The integration continues
    # to work, but users should eventually migrate to config-entry setup.
    async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2025.1",
        is_fixable=False,
        is_persistent=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "Noonlight",
        },
    )

    # Import YAML configuration asynchronously into Home Assistant's config
    # entry flow. This preserves older configuration while aligning with the
    # modern Home Assistant setup model.
    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data=config[DOMAIN],
        )
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the Noonlight integration from a config entry.

    This creates the integration runtime object, registers Home Assistant
    services, registers the webhook handler, and loads the integration
    platforms.

    This fork intentionally does not schedule background token renewal. The
    ``create_alarm`` flow force-renews the token immediately before dispatch,
    using the token endpoint chosen by that service call.
    """

    # Never log entry.data: it has the secret, the PIN and contact details.
    _LOGGER.debug("[init async_setup_entry] entry_id: %s", entry.entry_id)
    noonlight_integration = NoonlightIntegration(hass, entry.data, entry.options, entry_id=entry.entry_id)
    await noonlight_integration.async_load_alarm_routes()

    async def options_updated(hass, entry):
        """Apply the options at once: no reload, so nothing else is touched."""
        noonlight_integration.async_set_options(entry.options)

    entry.async_on_unload(entry.add_update_listener(options_updated))
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = noonlight_integration

    async def handle_create_alarm_service(call):
        """Create a Noonlight alarm from a Home Assistant service call.

        This is the Home Assistant service entry point for automations/scripts:
        ``noonlight.create_alarm``.

        The endpoint and token override fields allow a caller to route a single
        dispatch attempt to sandbox or production without changing the saved
        integration configuration. The server token override is used for the
        Noonlight sandbox dispatch endpoint only.
        """
        service = call.data.get("service", None)
        alarm_cause = call.data.get(ATTR_ALARM_CAUSE)
        instructions = call.data.get(ATTR_INSTRUCTIONS)
        api_endpoint_override = (
            call.data.get("api_endpoint")
            or call.data.get("api_endpoint_override")
        )
        token_endpoint_override = (
            call.data.get("token_endpoint")
            or call.data.get("token_endpoint_override")
        )
        server_token_override = call.data.get("server_token_override")

        await noonlight_integration.create_alarm(
            alarm_types=[service],
            alarm_cause=alarm_cause,
            instructions=instructions,
            api_endpoint_override=api_endpoint_override,
            token_endpoint_override=token_endpoint_override,
            server_token_override=server_token_override,
            sensors=call.data.get(ATTR_SENSORS),
            follow_sensors=call.data.get(ATTR_FOLLOW_SENSORS),
            follow_minutes=call.data.get(ATTR_FOLLOW_MINUTES),
            alarm_panel=call.data.get(ATTR_ALARM_PANEL),
            triggered_by=call.data.get(ATTR_TRIGGERED_BY),
        )

    hass.services.async_register(
        DOMAIN, CONST_NOONLIGHT_HA_SERVICE_CREATE_ALARM, handle_create_alarm_service
    )

    async def handle_cancel_alarm_service(call):
        """Cancel a Noonlight alarm from a Home Assistant service call.

        This is the Home Assistant service entry point for automations/scripts:
        ``noonlight.cancel_alarm``. ``alarm_id`` (from ``noonlight_alarm_created``)
        is required; the PIN defaults to the configured PIN.
        """
        await noonlight_integration.cancel_alarm(
            alarm_id=call.data.get("alarm_id"),
            pin=call.data.get(CONF_PIN),
            server_token_override=call.data.get("server_token_override"),
        )

    hass.services.async_register(
        DOMAIN, CONST_NOONLIGHT_HA_SERVICE_CANCEL_ALARM, handle_cancel_alarm_service
    )

    async def handle_noonlight_webhook(hass, webhook_id, request):
        """Receive Noonlight webhook events and forward them to Home Assistant.

        Noonlight may send dispatch status callbacks. The integration does not
        try to interpret every possible payload here. Instead, it fires a Home
        Assistant event containing the raw payload so YAML automations can log,
        notify, or inspect it without requiring a code change for each payload
        shape.
        """
        try:
            payload = await request.json()
        except Exception:
            # If the webhook body is not valid JSON, preserve the raw body so
            # troubleshooting still has the original inbound content.
            payload = {"raw_body": await request.text()}

        event_data = {
            "webhook_id": webhook_id,
            "payload": payload,
            "remote": request.remote,
        }

        _LOGGER.info("Noonlight webhook received: %s", event_data)
        hass.bus.async_fire(EVENT_NOONLIGHT_WEBHOOK_RECEIVED, event_data)

        return web.Response(text="OK", status=200)

    webhook.async_register(
        hass,
        DOMAIN,
        "Noonlight Dispatch Events",
        WEBHOOK_ID,
        handle_noonlight_webhook,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the Noonlight config entry and unregister runtime resources."""
    _LOGGER.info("Unloading entry_id: %s", entry.entry_id)

    webhook.async_unregister(hass, WEBHOOK_ID)

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        for integration in hass.data.pop(DOMAIN, {}).values():
            integration.async_stop_reporting()

    return unload_ok


class NoonlightException(HomeAssistantError):
    """General exception for Noonlight integration failures."""

    pass


class TokenEndpointBusy(NoonlightException):
    """The token endpoint, or a proxy before it, has a temporary problem."""


def _retrieve_exception(task):
    """Look at the exception of a finished task, or asyncio logs it as never retrieved."""
    if not task.cancelled():
        task.exception()


class NoonlightIntegration:
    """Runtime helper for communicating with Noonlight.

    The object owns the aiohttp session, token state, and last alarm object. It
    also centralizes the custom endpoint override and Home Assistant event
    behavior used by this fork.

    Alarms can be created and cancelled at the same time. So each call uses its
    own Noonlight client, with its own endpoint and token, and never reads them
    or its alarm back from this object after waiting for something.
    """

    def __init__(self, hass, conf, options=None, entry_id=None):
        """Initialize the Noonlight runtime wrapper."""
        self.hass = hass
        self.config = conf
        self._entry_id = entry_id

        # Sensor events are opt-in (integration options, off by default). While
        # off, the sensor fields of create_alarm are ignored: nothing is
        # watched, sent or polled.
        self.sensor_events_enabled = bool((options or {}).get(CONF_SENSOR_EVENTS, False))

        # Raw token response from the token broker/endpoint. The response is
        # normalized by _set_token_response so the expires value is a datetime.
        self._access_token_response = {}

        # Last alarm object returned by a Noonlight client, only shown by the
        # information entity. Another alarm may replace it at any time.
        self._alarm = None

        # alarm_id -> where and how that alarm was created (endpoint, token
        # endpoint, environment, token source, created_at), so a cancel goes to
        # the same environment even after a restart or a config change.
        # Persisted WITHOUT tokens; pruned after ALARM_ROUTE_TTL.
        self._alarm_routes = {}
        self._routes_store = Store(hass, ALARM_ROUTES_STORAGE_VERSION, ALARM_ROUTES_STORAGE_KEY)

        # alarm_id -> (token, expires) used to create that alarm. Memory only:
        # tokens are never written to disk.
        self._alarm_tokens = {}

        # alarm_id -> background task sending its sensor events. Memory only: a
        # restart ends the reporting, never the alarm.
        self._reporting = {}

        # IDs of alarms the status check found canceled by Noonlight. Canceling
        # one of them again is not a failure. Memory only, like the check.
        self._canceled_by_noonlight = set()

        # Renew when less than two hours remain if a caller uses non-forced
        # token checking. Dispatch calls force renewal before creating an alarm.
        self._time_to_renew = timedelta(hours=2)
        self._websession = async_get_clientsession(self.hass)

        # Store address components once for payload construction. The dispatch
        # endpoint uses the address-based payload, while the older/default flow
        # can fall back to coordinates if no address is configured.
        self.addline1 = self.config.get(CONF_ADDRESS_LINE1, "")
        self.addline2 = self.config.get(CONF_ADDRESS_LINE2, "")
        self.addcity = self.config.get(CONF_CITY, "")
        self.addstate = self.config.get(CONF_STATE, "")
        self.addzip = self.config.get(CONF_ZIP, "")

    @callback
    def async_set_options(self, options):
        """Apply the integration options. Turning sensor events off stops them."""
        self.sensor_events_enabled = bool((options or {}).get(CONF_SENSOR_EVENTS, False))
        if not self.sensor_events_enabled:
            self.async_stop_reporting()

    @property
    def enabled(self):
        """Return False once the config entry is disabled or removed.

        The actions stay registered until Home Assistant restarts and keep
        using this object. That is wanted while the entry is only reloading: an
        alarm requested in that moment must not get lost.
        """
        if self._entry_id is None:
            return True
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        return entry is not None and entry.disabled_by is None

    @property
    def latitude(self):
        """Return latitude from integration config or Home Assistant config."""
        return self.config.get(CONF_LATITUDE, self.hass.config.latitude)

    @property
    def longitude(self):
        """Return longitude from integration config or Home Assistant config."""
        return self.config.get(CONF_LONGITUDE, self.hass.config.longitude)

    @property
    def access_token(self):
        """Return the currently stored Noonlight access token."""
        return self._access_token_response.get("token")

    @property
    def access_token_expiry(self):
        """Return the timestamp when the current access token expires."""
        return self._access_token_response.get("expires", dt_util.utc_from_timestamp(0))

    @property
    def access_token_expires_in(self):
        """Return the remaining lifetime of the current access token."""
        return self.access_token_expiry - dt_util.utcnow()

    @property
    def should_token_be_renewed(self):
        """Return true when there is no token or it is close to expiring."""
        return (
            self.access_token is None
            or self.access_token_expires_in <= self._time_to_renew
        )

    async def check_api_token(self, force_renew=False, token_endpoint_override=None):
        """Check whether the Noonlight API token needs renewal and renew it.

        Args:
            force_renew: Force a token renewal even if the current token has
                sufficient lifetime remaining. Dispatch calls use this to avoid
                sending an alarm with stale or environment-mismatched credentials.
            token_endpoint_override: Optional token endpoint to use for this
                renewal. This is how service calls can choose production vs
                sandbox token behavior at runtime.

        Returns:
            True when a valid token is available, otherwise False.
        """
        _LOGGER.debug(
            "Checking if token needs renewal, expires: {0:.1f}h".format(
                self.access_token_expires_in.total_seconds() / 3600.0
            )
        )

        if self.should_token_be_renewed or force_renew:
            try:
                _LOGGER.debug("Renewing Noonlight access token")
                path = token_endpoint_override or self.config.get(CONF_TOKEN_ENDPOINT)

                if token_endpoint_override:
                    # Log at warning level because endpoint overrides are powerful
                    # and intentional. This makes routing mistakes visible in logs.
                    _LOGGER.warning(
                        "Using overridden Noonlight token endpoint: %s",
                        token_endpoint_override,
                    )

                self._set_token_response(await self._async_request_token(path))
                _LOGGER.debug("Token renewed successfully")
                async_dispatcher_send(self.hass, EVENT_NOONLIGHT_TOKEN_REFRESHED)
                return True

            except Exception:
                _LOGGER.exception("Failed to renew Noonlight token")
                return False

        return True

    async def _async_request_token(self, endpoint):
        """Return the response of a token endpoint. Changes nothing here.

        Every token request goes through here, for creating and cancelling
        alarms and for sensor events, so that all have the same limit and the
        same second try. A slow try goes on when the next one starts, and the
        first good answer counts: an endpoint that always needs longer than
        TOKEN_REQUEST_TIMEOUT must not fail every alarm.

        So two requests can overlap, and the token of the first one may be used
        after the second one was sent. It is not known whether an endpoint
        makes a token invalid when it issues the next one. Alarms created at
        the same time depend on that too.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        pending = set()
        try:
            for number in range(1, TOKEN_REQUEST_TRIES + 1):
                error = None
                task = asyncio.create_task(self._async_request_token_once(endpoint))
                task.add_done_callback(_retrieve_exception)
                pending.add(task)
                # Time that an earlier try did not need is left for this one.
                end = start + number * TOKEN_REQUEST_TIMEOUT.total_seconds()
                while pending:
                    done, pending = await asyncio.wait(
                        pending,
                        timeout=max(0, end - loop.time()),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        break
                    for task in done:
                        error = task.exception()
                        if error is None:
                            return task.result()

                if number == TOKEN_REQUEST_TRIES:
                    break
                if pending:
                    _LOGGER.warning("The Noonlight token endpoint did not answer yet; trying again")
                elif isinstance(error, (ClientConnectionError, ClientPayloadError, TokenEndpointBusy)):
                    _LOGGER.warning(
                        "The Noonlight token request failed (%s); trying again",
                        error if isinstance(error, TokenEndpointBusy) else type(error).__name__,
                    )
                    await asyncio.sleep(TOKEN_RETRY_PAUSE.total_seconds())
                else:
                    # It did answer. Asking again would not change that.
                    break
            raise error or TimeoutError("The Noonlight token endpoint did not answer")
        finally:
            for task in pending:
                task.cancel()
            if pending:
                # Leave no request behind that still uses the connection.
                await asyncio.wait(pending, timeout=TOKEN_CANCEL_TIMEOUT.total_seconds())

    async def _async_request_token_once(self, endpoint):
        """Send one token request and return its response, if that has a usable token."""
        data = {
            "id": self.config.get(CONF_ID),
            "secret": self.config.get(CONF_SECRET),
        }
        headers = {"Content-Type": "application/json"}

        async with self._websession.post(endpoint, json=data, headers=headers) as resp:
            status = resp.status
            if status == 429 or status >= 500:
                raise TokenEndpointBusy(f"HTTP {status} from the token endpoint")
            token_response = await resp.json()

        # The callers log what is raised here. The response may hold a valid
        # token, so name its fields only.
        if not isinstance(token_response, dict):
            problem = type(token_response).__name__
        else:
            problem = f"fields: {sorted(token_response)}"
            token = token_response.get("token")
            if not isinstance(token, str) or not token.strip():
                problem += ", no usable token"
            elif 200 <= status < 300 and "expires" in token_response:
                return token_response
        raise NoonlightException(f"unexpected token_response: HTTP {status}, {problem}")

    def _set_token_response(self, token_response):
        """Normalize and store a token endpoint response."""
        try:
            expires = dt_util.parse_datetime(token_response["expires"])
        except (TypeError, ValueError):
            expires = None
        if expires is None:
            # Failing closed is safer than pretending an invalid expiry is valid.
            expires = dt_util.utc_from_timestamp(0)
        elif expires.tzinfo is None:
            # It is compared with the current time, which fails without a zone.
            expires = expires.replace(tzinfo=dt_util.UTC)
        token_response["expires"] = expires

        self._access_token_response = token_response

    def _fire_noonlight_event(self, event_type, event_data):
        """Fire a Home Assistant event for Noonlight dispatch observability.

        These events are used by Home Assistant automations for logging,
        dashboards, and fallback escalation when dispatch fails.
        """
        self.hass.bus.async_fire(event_type, event_data)

    async def create_alarm(self, *args, sensors=None, follow_sensors=None, alarm_panel=None, **kwargs):
        """Create a Noonlight alarm. See _async_create_alarm.

        With sensor events enabled and sensors given, the followed sensors are
        recorded from now on, so that nothing that changes while the alarm is
        being created is lost. The recording ends here unless reporting took
        it over.
        """
        recorder = None
        if self.sensor_events_enabled and (sensors or follow_sensors):
            try:
                recorder = SensorRecorder(self.hass, sensors, follow_sensors, alarm_panel)
            except Exception:
                # Whatever is wrong with the sensors: the alarm comes first.
                _LOGGER.exception("Could not record the sensors for a Noonlight alarm")
        try:
            return await self._async_create_alarm(
                *args,
                sensors=sensors,
                follow_sensors=follow_sensors,
                alarm_panel=alarm_panel,
                recorder=recorder,
                **kwargs,
            )
        finally:
            if recorder is not None and not recorder.adopted:
                recorder.async_close()

    async def _async_create_alarm(
        self,
        alarm_types=[nl.NOONLIGHT_SERVICES_POLICE],
        alarm_cause=None,
        instructions=None,
        api_endpoint_override=None,
        token_endpoint_override=None,
        server_token_override=None,
        sensors=None,
        follow_sensors=None,
        follow_minutes=None,
        alarm_panel=None,
        triggered_by=None,
        recorder=None,
    ):
        """Create a Noonlight alarm.

        This method supports both the original integration behavior and the
        dispatch-specific flow used by this fork.

        Runtime override behavior:
        - api_endpoint_override chooses the API base URL for this dispatch.
        - token_endpoint_override chooses the token renewal endpoint.
        - server_token_override supplies a sandbox server token for sandbox
          dispatch testing.

        Safety behavior:
        - Sandbox dispatch requires a sandbox server token.
        - Production dispatch rejects sandbox server token overrides.
        - Token renewal failure fires a Home Assistant failure event and stops
          the dispatch attempt.
        - Nothing is dispatched once the integration is disabled or removed.
        - Any API exception fires a Home Assistant failure event.

        Sensor events (only when enabled in the options, dispatch endpoints
        only, see sensor_events.py) are sent in the background once the alarm
        exists:
        - sensors started the alarm.
        - follow_sensors are reported while they change, for follow_minutes or
          until alarm_panel is disarmed.
        - triggered_by "person" marks an alarm somebody requested by hand.
        """
        services = {}
        for alarm_type in alarm_types or ():
            if alarm_type in CONST_NOONLIGHT_SERVICE_TYPES:
                services[alarm_type] = True

        # Resolve runtime endpoints. Overrides are used by the service caller,
        # usually a Home Assistant script, to switch between sandbox and
        # production without changing the saved integration configuration.
        api_endpoint = (api_endpoint_override or self.config.get(CONF_API_ENDPOINT, "")).strip()
        token_endpoint = (token_endpoint_override or self.config.get(CONF_TOKEN_ENDPOINT, "")).strip()
        clean_server_token_override = (
            server_token_override.strip()
            if isinstance(server_token_override, str)
            else ""
        )

        # Environment detection is intentionally endpoint-based so it follows
        # the actual URL being used for this dispatch attempt.
        is_sandbox = "api-sandbox.noonlight.com" in api_endpoint
        is_production = "api.noonlight.com" in api_endpoint and not is_sandbox

        event_base = {
            "api_endpoint": api_endpoint,
            "environment": "sandbox" if is_sandbox else "production" if is_production else "unknown",
            "alarm_cause": alarm_cause,
            "services": list(services.keys()),
        }

        self._fire_noonlight_event(EVENT_NOONLIGHT_ALARM_ATTEMPTED, event_base)

        def refused_as_disabled():
            """Report a failure and return True if nothing may be dispatched."""
            if self.enabled:
                return False
            msg = "The Noonlight integration is disabled or removed. Alarm was not dispatched."
            _LOGGER.error(msg)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "error": msg},
            )
            return True

        if refused_as_disabled():
            return False

        if not services:
            msg = "No valid Noonlight service type was supplied."
            _LOGGER.error(msg)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "error": msg},
            )
            return False

        if is_sandbox and not clean_server_token_override:
            msg = (
                "Noonlight sandbox endpoint was selected, but no sandbox server token "
                "was supplied. Failing closed and not calling production."
            )
            _LOGGER.error(msg)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "error": msg},
            )
            return False

        if is_production and clean_server_token_override:
            msg = (
                "Noonlight production endpoint was selected, but a sandbox server token "
                "override was also supplied. Failing closed and not dispatching."
            )
            _LOGGER.error(msg)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "error": msg},
            )
            return False

        if api_endpoint_override:
            _LOGGER.warning(
                "Using overridden Noonlight API endpoint: %s",
                api_endpoint,
            )

        if clean_server_token_override:
            # Sandbox dispatch can use a provided server token directly. This is
            # intentionally separate from production token renewal.
            _LOGGER.warning("Using overridden Noonlight server token")
            token, token_expires = clean_server_token_override, None
        else:
            # Production and non-server-token flows must renew through the
            # configured or overridden token endpoint before dispatch.
            token_ok = await self.check_api_token(
                force_renew=True,
                token_endpoint_override=token_endpoint,
            )
            if not token_ok:
                msg = "Noonlight token renewal failed. Alarm was not dispatched."
                _LOGGER.error(msg)
                self._fire_noonlight_event(
                    EVENT_NOONLIGHT_ALARM_FAILED,
                    {**event_base, "error": msg},
                )
                return False
            # Read right after the renewal, without waiting for anything in
            # between: the next renewal, for another alarm, replaces it.
            token, token_expires = self.access_token, self.access_token_expiry

            # It may have been disabled while the token endpoint took its time.
            if refused_as_disabled():
                return False

        try:
            # Optional developer token compatibility. This preserves the existing
            # behavior while allowing sandbox server-token dispatch to bypass it.
            if self.config.get(CONF_DEV_TOKEN) and not clean_server_token_override:
                token, token_expires = self.config.get(CONF_DEV_TOKEN), None

            client = nl.NoonlightClient(token=token, session=self._websession)
            client.set_base_url(api_endpoint)

            if "dispatch" in api_endpoint:
                # Dispatch endpoint payload. This includes address, contact,
                # PIN, service selection, and optional operator instructions.
                alarm_body = {
                    "location": {
                        "address": {
                            "line1": self.addline1,
                            "line2": self.addline2 or "N/A",
                            "city": self.addcity,
                            "state": self.addstate,
                            "zip": self.addzip,
                        }
                    },
                    "name": self.config.get(CONF_NAME),
                    "phone": self.config.get(CONF_PHONE),
                    "pin": self.config.get(CONF_PIN),
                }

                dispatch_instructions = instructions or self.config.get(CONF_INSTRUCTIONS)

                # Put the trigger cause at the front of the instructions so a
                # Noonlight operator can see the important sensor context first.
                if alarm_cause:
                    if dispatch_instructions:
                        dispatch_instructions = (
                            f"Alarm cause is {alarm_cause}. {dispatch_instructions}"
                        )
                    else:
                        dispatch_instructions = f"Alarm cause is {alarm_cause}."

                if dispatch_instructions:
                    alarm_body["instructions"] = {"entry": dispatch_instructions}

                if services:
                    alarm_body["services"] = services

                # Avoid logging address, contact number or cancellation PIN.
                _LOGGER.debug(
                    "Noonlight alarm payload prepared (%s), fields: %s",
                    event_base["environment"],
                    sorted(alarm_body),
                )

                alarm = await client.create_alarm(body=alarm_body)

            else:
                # Original/non-dispatch style payload. If an address is
                # configured, use it. Otherwise fall back to Home Assistant
                # coordinates or configured coordinates.
                if len(self.addline1) > 0:
                    alarm_body = {
                        "location.address": {
                            "line1": self.addline1,
                            "city": self.addcity,
                            "state": self.addstate,
                            "zip": self.addzip,
                        }
                    }
                    if len(self.addline2) > 0:
                        alarm_body["location.address"]["line2"] = self.addline2
                else:
                    alarm_body = {
                        "location.coordinates": {
                            "lat": self.latitude,
                            "lng": self.longitude,
                            "accuracy": 5,
                        }
                    }

                if services:
                    alarm_body["services"] = services

                # Avoid logging address, contact number or cancellation PIN.
                _LOGGER.debug(
                    "Noonlight alarm payload prepared (%s), fields: %s",
                    event_base["environment"],
                    sorted(alarm_body),
                )

                alarm = await client.create_alarm(body=alarm_body)

        except Exception as err:
            msg = f"Failed to send alarm to Noonlight: {type(err).__name__}: {err}"
            _LOGGER.exception("Failed to send alarm to Noonlight")
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "error": msg},
            )
            return False

        self._alarm = alarm
        if alarm and alarm.status == CONST_ALARM_STATUS_ACTIVE:
            event_data = {
                **event_base,
                "alarm_id": alarm.id,
                "status": alarm.status,
            }
            # Restart-safe cancel needs the route on disk. Creating the alarm
            # never depends on that; the event says whether it is available.
            event_data["restart_safe_cancel"] = await self._async_remember_alarm_route(
                alarm.id,
                token=token,
                token_expires=token_expires,
                api_endpoint=api_endpoint,
                token_endpoint=token_endpoint,
                environment=event_base["environment"],
                token_source=(
                    "server_override" if clean_server_token_override
                    else "dev" if self.config.get(CONF_DEV_TOKEN)
                    else "broker"
                ),
            )
            # The primary alarm is already ACTIVE and its cancellation route
            # is now recorded. An optional secondary-contact API failure must
            # not turn a successfully dispatched alarm into a false create failure.
            if (
                "dispatch" in api_endpoint
                and self.config.get(CONF_NAME2)
                and self.config.get(CONF_PHONE2)
            ):
                try:
                    async with asyncio.timeout(20):
                        await client._post(
                            f"{client.alarms_url}/{alarm.id}/people",
                            data=[
                                {
                                    "name": self.config.get(CONF_NAME2),
                                    "phone": self.config.get(CONF_PHONE2),
                                    "pin": self.config.get(CONF_PIN),
                                }
                            ],
                        )
                    event_data["secondary_contact_added"] = True
                except Exception:
                    event_data["secondary_contact_added"] = False
                    _LOGGER.exception(
                        "Noonlight alarm %s is ACTIVE, but adding the optional "
                        "secondary contact failed; the primary dispatch remains active",
                        alarm.id,
                    )

            async_dispatcher_send(self.hass, EVENT_NOONLIGHT_ALARM_CREATED)
            self._fire_noonlight_event(EVENT_NOONLIGHT_ALARM_CREATED, event_data)

            # After the created event, so that automations know the alarm first.
            self._start_reporting(
                event_data["alarm_id"],
                api_endpoint=api_endpoint,
                recorder=recorder,
                sensors=sensors,
                follow_sensors=follow_sensors,
                follow_minutes=follow_minutes,
                alarm_panel=alarm_panel,
                triggered_by=triggered_by,
            )

            _LOGGER.info(
                "Noonlight alarm initiated. id: %s status: %s environment: %s",
                alarm.id,
                alarm.status,
                event_base["environment"],
            )

            return True

        msg = "Noonlight alarm call completed, but no active alarm object was returned."
        _LOGGER.error(msg)
        self._fire_noonlight_event(
            EVENT_NOONLIGHT_ALARM_FAILED,
            {**event_base, "error": msg},
        )
        return False

    def _start_reporting(
        self,
        alarm_id,
        *,
        api_endpoint,
        recorder,
        sensors,
        follow_sensors,
        follow_minutes,
        alarm_panel,
        triggered_by,
    ):
        """Start sending sensor events for a created alarm. Never raises.

        Every reason not to report fires a failed noonlight_sensor_events, so
        automations see it.
        """

        def not_reported(error, level=logging.WARNING):
            _LOGGER.log(level, "%s. Alarm %s is active without sensor events", error, alarm_id)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_SENSOR_EVENTS,
                {"alarm_id": alarm_id, "success": False, "events": [], "error": error},
            )

        try:
            sensors = parse_entity_ids(sensors)
            follow_sensors = parse_entity_ids(follow_sensors)
            if not (sensors or follow_sensors):
                return
            if not self.sensor_events_enabled:
                not_reported("Sensor events are disabled in the integration options")
                return
            if recorder is None:
                not_reported("The sensors were not recorded when the alarm was requested")
                return
            route = self._alarm_routes.get(alarm_id)
            if route is None:
                not_reported("The endpoint and token of the alarm could not be recorded")
                return

            if not is_dispatch_endpoint(api_endpoint):
                not_reported("Sensor events need a Dispatch API endpoint (/dispatch/v1)")
                return

            async def renew_token():
                return await self._async_renew_alarm_token(alarm_id)

            @callback
            def canceled():
                self._canceled_by_noonlight.add(alarm_id)
                self._announce_cancel(alarm_id, source="noonlight")
                self.hass.async_create_task(self._async_save_alarm_routes())

            # Sandbox server tokens and dev tokens are never replaced.
            renewable = route["token_source"] == "broker"
            reporter = SensorEventReporter(
                self.hass,
                self._websession,
                alarm_id=alarm_id,
                api_endpoint=api_endpoint,
                token=self._alarm_tokens[alarm_id][0],
                renew_token=renew_token if renewable else None,
                on_canceled=canceled,
                recorder=recorder,
                sensors=sensors,
                follow_sensors=follow_sensors,
                follow_minutes=parse_follow_minutes(follow_minutes),
                alarm_panel=next(iter(parse_entity_ids(alarm_panel)), None),
                by_person=triggered_by == TRIGGERED_BY_PERSON,
            )
            task = self.hass.async_create_background_task(
                reporter.async_run(), f"noonlight sensor events {alarm_id}"
            )
            recorder.adopted = True
            self._reporting[alarm_id] = task

            @callback
            def done(_):
                # Also when the task is canceled before it ever ran.
                recorder.async_close()
                if self._reporting.get(alarm_id) is task:
                    del self._reporting[alarm_id]

            task.add_done_callback(done)
        except Exception as err:
            _LOGGER.exception(
                "Could not start sensor events; Noonlight alarm %s remains active", alarm_id
            )
            try:
                not_reported(f"Unexpected error: {type(err).__name__}", logging.DEBUG)
            except Exception:
                pass

    def async_stop_reporting(self, alarm_id=None):
        """Stop sending sensor events for one alarm, or for all of them."""
        for key in [alarm_id] if alarm_id else list(self._reporting):
            if task := self._reporting.pop(key, None):
                task.cancel()

    async def _async_renew_alarm_token(self, alarm_id):
        """Return a new broker token for an existing alarm, or None.

        Unlike check_api_token this does not replace the stored token: another
        alarm, maybe for another environment, may be being created right now.
        """
        route = self._alarm_routes.get(alarm_id)
        if route is None:
            return None
        endpoint = route.get("token_endpoint") or self.config.get(CONF_TOKEN_ENDPOINT)
        try:
            return (await self._async_request_token(endpoint))["token"]
        except Exception:
            _LOGGER.exception("Noonlight token renewal for alarm %s failed", alarm_id)
            return None

    @callback
    def _announce_cancel(self, alarm_id, *, source):
        """Forget a canceled alarm and announce it, exactly once.

        ``source`` is "home_assistant" when noonlight.cancel_alarm got the
        confirmation and "noonlight" when the status check found the alarm
        canceled, for example after the owner gave the PIN by phone. Both can
        find out at the same time. The caller saves the routes afterwards.
        """
        route = self._alarm_routes.pop(alarm_id, None)
        self._alarm_tokens.pop(alarm_id, None)
        if route is None:
            return
        _LOGGER.info("Noonlight alarm %s canceled (%s)", alarm_id, source)
        async_dispatcher_send(self.hass, EVENT_NOONLIGHT_ALARM_CANCELED)
        self._fire_noonlight_event(
            EVENT_NOONLIGHT_ALARM_CANCELED,
            {
                "alarm_id": alarm_id,
                "api_endpoint": route.get("api_endpoint"),
                "environment": route.get("environment"),
                "source": source,
            },
        )

    async def async_load_alarm_routes(self):
        """Load persisted cancel routes and drop expired ones."""
        try:
            self._alarm_routes = await self._routes_store.async_load() or {}
        except Exception:
            _LOGGER.exception("Could not load stored Noonlight alarm routes")
            self._alarm_routes = {}
            self._set_routes_issue(True)
        if self._prune_alarm_routes():
            await self._async_save_alarm_routes()

    def _prune_alarm_routes(self):
        """Remove routes older than ALARM_ROUTE_TTL. Returns True if any were removed."""
        cutoff = dt_util.utcnow() - ALARM_ROUTE_TTL
        stale = [
            alarm_id
            for alarm_id, route in self._alarm_routes.items()
            if (dt_util.parse_datetime(str(route.get("created_at", ""))) or cutoff) <= cutoff
        ]
        for alarm_id in stale:
            self._alarm_routes.pop(alarm_id, None)
            self._alarm_tokens.pop(alarm_id, None)
        return bool(stale)

    def _set_routes_issue(self, active):
        """Show / clear the Repairs issue for unavailable restart-safe cancel."""
        if active:
            async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_ROUTES_NOT_SAVED,
                is_fixable=False,
                is_persistent=False,
                severity=IssueSeverity.WARNING,
                translation_key=ISSUE_ROUTES_NOT_SAVED,
            )
        else:
            async_delete_issue(self.hass, DOMAIN, ISSUE_ROUTES_NOT_SAVED)

    async def _async_save_alarm_routes(self):
        """Persist routes. Returns True if saved.

        Never raises: a storage error must not affect dispatch. A failure is
        logged and raised as a Repairs issue (cancelling after a restart is
        unavailable until a save succeeds again).
        """
        try:
            await self._routes_store.async_save(self._alarm_routes)
        except Exception:
            _LOGGER.warning(
                "Could not save Noonlight alarm routes: alarms are still created, but "
                "cancelling them after a Home Assistant restart is unavailable",
                exc_info=True,
            )
            self._set_routes_issue(True)
            return False
        self._set_routes_issue(False)
        return True

    async def _async_remember_alarm_route(
        self,
        alarm_id,
        *,
        token,
        token_expires,
        api_endpoint,
        token_endpoint,
        environment,
        token_source,
    ):
        """Record where and how an alarm was created, for a later cancel.

        The route (no token) is persisted; the token stays in memory only.
        Returns True if the route was saved to disk (cancel survives a
        restart). Never raises, so it cannot interfere with reporting a
        created alarm.
        """
        try:
            self._alarm_routes[alarm_id] = {
                "api_endpoint": api_endpoint,
                "token_endpoint": token_endpoint,
                "environment": environment,
                "token_source": token_source,
                "created_at": dt_util.utcnow().isoformat(),
            }
            self._alarm_tokens[alarm_id] = (token, token_expires)
            self._prune_alarm_routes()
            return await self._async_save_alarm_routes()
        except Exception:
            _LOGGER.exception("Could not record cancel route for Noonlight alarm %s", alarm_id)
            self._set_routes_issue(True)
            return False

    async def cancel_alarm(self, alarm_id, pin=None, server_token_override=None):
        """Cancel a Noonlight alarm.

        Posts ``{"status": "CANCELED", "pin": ...}`` to the Dispatch API
        ``/alarms/{id}/status`` endpoint of the environment that created the
        alarm. Only alarms this integration created in the last
        ALARM_ROUTE_TTL can be cancelled; any other ID fails closed without
        contacting Noonlight.

        Args:
            alarm_id: Alarm to cancel, from ``noonlight_alarm_created``.
                Required: a missing ID fails rather than guessing which
                incident to cancel.
            pin: PIN verified by Noonlight. Defaults to the configured PIN.
            server_token_override: Sandbox server token, only needed to cancel
                a sandbox alarm created before a restart. Rejected for
                production, like in ``create_alarm``.

        Token handling:
            - sandbox: the server token used at creation, or the override.
              Never refreshed automatically.
            - dev token: the configured dev token.
            - production (token broker): the token used at creation while it
              has more than CANCEL_TOKEN_MIN_REMAINING left, otherwise a token
              renewed through the token endpoint that created the alarm. A 401
              renews once and retries once.

        Fires ``noonlight_alarm_canceled`` only when Noonlight confirms
        (2xx with status CANCELED). Anything else fires
        ``noonlight_alarm_failed`` with ``action: cancel``, unless the status
        check already found the alarm canceled by Noonlight. Never raises.
        """
        pin = pin or self.config.get(CONF_PIN)
        override = server_token_override.strip() if isinstance(server_token_override, str) else ""

        # Only alarms this integration created (within ALARM_ROUTE_TTL) can be
        # cancelled. There is no fallback to the configured endpoint: a typo'd
        # or stale ID must never be sent to an environment it did not come from.
        # Expire routes here too, not only on load / create, so a long-running
        # Home Assistant never uses a route past its TTL.
        if self._prune_alarm_routes():
            await self._async_save_alarm_routes()
        route = self._alarm_routes.get(alarm_id) if alarm_id else None
        api_endpoint = ((route or {}).get("api_endpoint") or "").strip()
        token_endpoint = (route or {}).get("token_endpoint") or self.config.get(CONF_TOKEN_ENDPOINT)
        token_source = (route or {}).get("token_source", "broker")
        is_sandbox = "api-sandbox.noonlight.com" in api_endpoint
        is_production = "api.noonlight.com" in api_endpoint and not is_sandbox
        event_base = {
            "alarm_id": alarm_id,
            "api_endpoint": api_endpoint,
            "environment": "sandbox" if is_sandbox else "production" if is_production else "unknown",
        }

        def fail(msg):
            if alarm_id in self._canceled_by_noonlight:
                # Nothing is left to cancel, and that was announced already.
                _LOGGER.info("Noonlight alarm %s was already canceled", alarm_id)
                return True
            _LOGGER.error(msg)
            self._fire_noonlight_event(
                EVENT_NOONLIGHT_ALARM_FAILED,
                {**event_base, "action": "cancel", "error": msg},
            )
            return False

        if not alarm_id:
            return fail(
                "noonlight.cancel_alarm needs an alarm_id (from noonlight_alarm_created). "
                "Nothing was sent to Noonlight."
            )
        if route is None:
            return fail(
                f"Unknown Noonlight alarm_id {alarm_id}: no alarm with this ID was created "
                f"by this integration in the last {int(ALARM_ROUTE_TTL.total_seconds() // 3600)} "
                "hours. Nothing was sent to Noonlight. Check the ID, or cancel by answering "
                "Noonlight's call or text with your PIN."
            )
        if is_production and override:
            return fail(
                "Noonlight production endpoint with a sandbox server token override. "
                "Failing closed and not cancelling."
            )
        # Noonlight's Dispatch API accepts cancellation requests without a PIN.
        # This home-security integration deliberately refuses to send one:
        # a missing/blank PIN must never silently bypass identity verification.
        if pin is None or not str(pin).strip():
            return fail(
                "No Noonlight cancellation PIN is available. Refusing to send a "
                "PIN-less cancellation request. Nothing was sent to Noonlight."
            )

        async def get_token(renew):
            """Token for this cancel, or None. Never raises."""
            try:
                if token_source == "server_override":
                    return override or self._alarm_tokens.get(alarm_id, (None, None))[0]
                if token_source == "dev":
                    # The recorded authentication source must never change.
                    # If the dev token disappears, do not silently use a broker token.
                    return self.config.get(CONF_DEV_TOKEN) or None
                if not renew:
                    token, expires = self._alarm_tokens.get(alarm_id, (None, None))
                    if token and expires and expires - dt_util.utcnow() > CANCEL_TOKEN_MIN_REMAINING:
                        return token
                configured = self.config.get(CONF_TOKEN_ENDPOINT)
                renewed = await self.check_api_token(
                    force_renew=True,
                    token_endpoint_override=token_endpoint if token_endpoint != configured else None,
                )
                if not renewed:
                    return None
                return self.access_token
            except Exception:
                _LOGGER.exception("Noonlight token renewal for cancel failed")
                return None

        token = await get_token(renew=False)
        if not token:
            if token_source == "server_override":
                return fail(
                    "No sandbox server token for this sandbox alarm (tokens are not kept "
                    "across restarts). Call noonlight.cancel_alarm with server_token_override."
                )
            if token_source == "dev":
                return fail(
                    "The dev token used for this alarm is no longer configured. "
                    "Refusing to switch authentication sources. Nothing was sent to Noonlight."
                )
            return fail("Noonlight token renewal failed. Alarm was not cancelled.")

        body = {"status": CONST_ALARM_STATUS_CANCELED, "pin": str(pin).strip()}

        response = None
        for attempt in (1, 2):
            client = nl.NoonlightClient(token=token, session=self._websession)
            client.set_base_url(api_endpoint)
            try:
                async with asyncio.timeout(CANCEL_REQUEST_TIMEOUT.total_seconds()):
                    response = await client._post(client.alarm_status_url.format(id=alarm_id), body)
                break
            except TimeoutError:
                return fail(
                    f"Noonlight did not answer the cancel within "
                    f"{int(CANCEL_REQUEST_TIMEOUT.total_seconds())} s. The alarm may still be "
                    "active: answer Noonlight's call or text and give your PIN."
                )
            except nl.NoonlightClient.Unauthorized as err:
                # A broker token can expire or be revoked between create and cancel.
                if attempt == 1 and token_source == "broker":
                    _LOGGER.warning("Noonlight rejected the token for cancel (401); renewing once and retrying")
                    token = await get_token(renew=True)
                    if not token:
                        return fail("Noonlight token renewal after 401 failed. Alarm was not cancelled.")
                    continue
                return fail(f"Failed to cancel Noonlight alarm: {type(err).__name__}: {err}")
            except Exception as err:
                _LOGGER.exception("Failed to cancel Noonlight alarm %s", alarm_id)
                return fail(f"Failed to cancel Noonlight alarm: {type(err).__name__}: {err}")

        # Only a confirmed cancellation counts.
        if not isinstance(response, dict) or response.get("status") != CONST_ALARM_STATUS_CANCELED:
            return fail(f"Noonlight did not confirm the cancellation. Response: {response}")

        self.async_stop_reporting(alarm_id)
        self._announce_cancel(alarm_id, source="home_assistant")
        await self._async_save_alarm_routes()
        return True
