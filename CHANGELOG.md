# Changelog

## Unreleased

### Safety and reliability

* Every token request now gets a second try: also the one before `noonlight.cancel_alarm`, and the one for sensor events. In v1.2.0 only `noonlight.create_alarm` had it.
* The second try also follows a lost connection and a temporary error (HTTP 429 or 5xx). Before, one of these was enough to lose an alarm.
* A token endpoint that needs more than 20 seconds each time no longer fails every alarm. The first request goes on while the second one runs, and the first good answer counts. Getting a token still takes about 40 seconds at the latest. That limit is not for the whole action: a cancel can need a token twice.
* An expiry without a time zone from the token endpoint is read as UTC. Before, the first alarm worked, but every later one until the next restart ended in an error, without a dispatch and without `noonlight_alarm_failed`. An empty or unreadable expiry no longer stops an alarm either.
* An answer of the token endpoint only counts with a successful HTTP status and a token that is a non-empty text. Before, for example, a 403 with the expected fields passed as a good answer.

### Known limitations

* It is not known whether the token endpoint keeps a token valid when it issues the next one. If it does not, an alarm can be refused when two token requests overlap, and `noonlight_alarm_failed` fires. See the README.

## v1.2.0 (2026-12-28)

### Added

* Option "Send sensor events to Noonlight" (off by default). When on, `noonlight.create_alarm` can report sensors to Noonlight as Dispatch API events: `sensors` (what started the alarm), `triggered_by`, and `follow_sensors` (what others see afterwards, for `follow_minutes` or until `alarm_panel` is disarmed).
* `noonlight_sensor_events` event with the result of each upload.
* `noonlight_alarm_canceled` is also fired when Noonlight itself canceled an alarm whose sensors are reported, and has a `source` (`home_assistant` or `noonlight`).

### Notes

* Upgrading changes nothing: the option is off, and while it is off the new fields are ignored (no sensors watched, no events sent, no status polled).
* Without the new fields, `noonlight.create_alarm` behaves as before.
* Events are sent in the background after the alarm exists. A failure never affects the alarm or its text.

### Security

* The configuration and the answers of the token endpoint are no longer written to the Home Assistant log. Before, the Noonlight secret, the cancellation PIN, contact names and phone numbers, and the address were logged on every unload or reload at level `info`, and on every start at level `debug`. An unexpected answer of the token endpoint was logged in full as an error, including a token if it had one. If you have shared a log with `info` or `debug` enabled for this integration, change the PIN and the secret.

### Safety and reliability

* `noonlight.create_alarm` no longer dispatches after the integration is disabled or removed. Before, it kept dispatching real alarms until Home Assistant restarted. It now fires `noonlight_alarm_failed`.
* A token request that gets no answer within 20 seconds is repeated once. If that fails too, `noonlight_alarm_failed` fires after about 40 seconds instead of 5 minutes.
* Alarms created at the same time no longer share a connection. Before, a sandbox alarm created while a real alarm was still waiting for its token could send the real alarm to the sandbox, where nobody responds, while Home Assistant reported it as a production alarm. The secondary contact could also be added to the other alarm, and `noonlight.cancel_alarm` could start with the other alarm's token.

### Contributors

* Special thanks to [raixer](https://github.com/raixer)
  for contributing the sensor reporting functionality,
  credential privacy improvements, dispatch safety
  enhancements, simultaneous alarm isolation, documentation,
  and extensive automated regression tests through
  [PR #4](https://github.com/KruseLuds/noonlight-hass/pull/4),
  [PR #5](https://github.com/KruseLuds/noonlight-hass/pull/5),
  [PR #6](https://github.com/KruseLuds/noonlight-hass/pull/6),
  and [PR #7](https://github.com/KruseLuds/noonlight-hass/pull/7).

## v1.1.0

### Added

* `noonlight.cancel_alarm` service for explicitly cancelling a known alarm with a nonblank PIN.
* Route persistence for up to 24 hours so cancellation stays in the environment where the alarm was created. No access tokens are stored in Home Assistant's persistent route store.
* `noonlight_alarm_canceled` success event and `noonlight_alarm_failed` events marked `action: cancel`.
* Automated cancellation regression tests and a GitHub Actions `pytest` workflow.
* Contact-phone format validation, including rejection of non-ASCII numeral characters.

### Safety and reliability

* Reject unknown, expired, and missing alarm IDs without contacting Noonlight.
* Prevent sandbox and production credentials or routes from being silently interchanged.
* Reject cancellation attempts with blank or missing PINs.
* Reuse valid tokens when available and refresh broker tokens before expiry, with a bounded 401 retry and request timeouts.
* Record the alarm's cancellation route before adding an optional secondary contact, so a secondary-contact error does not misreport a successfully created primary alarm.
* Avoid logging alarm request bodies containing personal contact details or PINs.

### Notes

* Alarmo or another alarm panel being disarmed does not cancel a Noonlight dispatch. Cancellation requires an explicit action, and the integration reports success only on a confirmed API response.
* A failed cancellation does not establish that an active dispatch has stopped. Confirm directly with Noonlight if needed.
* Testing on the sandbox is not equivalent to verification of the production authentication path. Coordinate any live dispatch tests appropriately.
* No automatic migrations or Home Assistant entity renames are required by these changes.

### Contributors

* [ChuckBuilds](https://github.com/ChuckBuilds) contributed the cancellation functionality and automated test suite through [PR #2](https://github.com/KruseLuds/noonlight-hass/pull/2). Additional safety hardening and release preparation were completed by the repository maintainer.

## v1.0.1 (2026-08-20)

* Fixed per-action endpoint overrides for `noonlight.create_alarm`, including sandbox endpoints with `server_token_override`.

## v1.0.0 (2026-08-05)

* Initial stable release of Noonlight Enhanced, including Dispatch API v2 support and richer alarm context.
