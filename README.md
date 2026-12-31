# Noonlight Enhanced for Home Assistant

## Overview

Noonlight Enhanced is an unofficial Home Assistant custom integration for the Noonlight Dispatch API.

It is based on the original Noonlight Home Assistant integration and has been extended for modern dispatch workflows, sandbox testing, richer dispatch context, Home Assistant events, webhook handling, improved diagnostics, and advanced automation-driven safety workflows.

As stated in the original integration:

> "Noonlight connects to emergency 9-1-1 services in all 50 U.S. states. Backed by a UL-compliant alarm monitoring center and staffed 24/7 with live operators in the United States, Noonlight is standing by to send help to your home at a moment's notice."

Currently, Noonlight service availability is limited to the United States.

This fork focuses on safer testing, sandbox vs production separation, richer dispatch information, better Home Assistant automation integration, improved observability, advanced routing workflows, and fail-closed safety protections.

## Important Safety Notice

This project is not certified life-safety software.

This integration is provided as-is without warranties of any kind. Using Home Assistant with Noonlight involves multiple independent systems and providers, including Home Assistant, your internet provider, your networking equipment, your cloud or tunnel provider, Noonlight, Konnected token services, cellular/SMS/voice providers, and your own automations and scripts.

Any of these systems may fail.

You are fully responsible for testing your automations, verifying dispatch behavior, validating notifications, confirming address and contact information, maintaining backup safety systems, and understanding the risks of false alarms or failed alarms.

Do not rely solely on this integration for personal safety, fire protection, medical emergencies, or property protection. Always maintain independent safety measures and test regularly.

## Architecture and Design Philosophy

This fork intentionally follows an automation-first, event-driven architecture.

Core design principles:

* Home Assistant remains the orchestration layer
* Noonlight remains the dispatch provider
* The integration remains transport-focused rather than policy-focused
* Notification routing should be externalized to Home Assistant automations
* Testing and production behavior should be explicitly controlled by the user
* Dangerous endpoint combinations should fail closed

### Event-Driven Architecture

Rather than hardcoding notification behavior inside the integration, this fork emits Home Assistant events and allows users to build their own workflows for SMS, voice, dashboards, logging, escalation, and monitoring.

### On-Demand Token Renewal

This fork intentionally does not perform background token polling while idle.

Access tokens are renewed only when an alarm is actually being created.

Benefits:

* no unnecessary token endpoint traffic
* endpoint alignment with the specific runtime dispatch request
* reduced background API noise
* simpler operational behavior

Dispatch model:

Alarm requested
-> resolve runtime endpoints
-> renew token if required
-> create alarm
-> emit Home Assistant events

The visible informational entity in Devices & Services is intentionally decoupled from real dispatch execution.

## What Changed in This Fork

The original integration supported very minimal dispatch context, primarily police, fire, and medical dispatch requests. This fork modernizes and extends the integration so Home Assistant automations can provide much more useful context to Noonlight.

Major additions include:

* Noonlight Dispatch API v2-compatible workflow support
* Sandbox testing support
* Sandbox server token override support
* Production vs sandbox safety protections
* Human-readable alarm cause support
* Dispatch instruction support
* Home Assistant dispatch lifecycle events
* Webhook receiver support
* Improved logging and diagnostics
* API endpoint override support
* Token endpoint override support
* Better Home Assistant automation integration
* Cleaner event-driven architecture

This allows Home Assistant automations to include information such as which sensor triggered, which room or area was involved, whether the alarm is intrusion/fire/medical related, whether the alarm is TEST or LIVE, occupancy context, property access information, dispatcher instructions, and contact workflows.

Examples:

* "Mud room storm door at rear of home opened while system armed Away."
* "Smoke detector activated in basement utility room near furnace."
* "Medical alert button pressed by homeowner."
* "TEST ONLY. DO NOT DISPATCH."

The goal is to provide monitoring operators and first responders with clearer situational awareness at the same time the alarm is created.

## v1.2.0 Additions

* Optional sensor event reporting through the Noonlight Dispatch API.
* Sensor reporting is disabled by default for both new and existing installations.
* Sensor reporting can be enabled or disabled through the integration's configuration options without restarting Home Assistant.
* Improved protection of credentials, cancellation PINs, and personal contact information in logs.
* Prevented new dispatches after the integration is disabled or removed.
* Added bounded token request timeouts and retry handling.
* Isolated simultaneous alarms to prevent production and sandbox routing, token, and secondary contact conflicts.
* Expanded automated regression testing.

### Upgrading from v1.1.0

No reconfiguration, new credentials, or changes to existing
automations are required for normal operation.

Sensor reporting is entirely optional and must be explicitly enabled.
Live API validation of the new sensor reporting functionality remains
outstanding.

Special thanks to [raixer](https://github.com/raixer) for these
contributions and extensive automated testing.

## v1.1.0 Additions

* Added `noonlight.cancel_alarm` with required alarm IDs, PIN checks, and explicit success/failure events.
* Cancellation remembers each alarm's sandbox or production route for up to 24 hours, including after Home Assistant restarts.
* Added token-renewal, timeout, and fail-closed safeguards for cancellation, plus automated regression tests.
* Updated contact-phone formatting validation during configuration and reconfiguration.

## v1.0.1 Bug Fix

* Fixed per-action endpoint overrides so the documented Home Assistant action fields `api_endpoint` and `token_endpoint` are honored correctly.
* Existing `api_endpoint_override` and `token_endpoint_override` field names remain accepted for backward compatibility.
* Production/sandbox fail-closed safety behavior is unchanged.

## Features

### Core Features

* Home Assistant Noonlight integration
* Police dispatch support
* Fire dispatch support
* Medical dispatch support
* Address-based dispatch support
* Coordinate-based dispatch support
* Home Assistant informational integration entity
* Home Assistant service support
* Config Flow UI setup
* Home Assistant event generation
* Improved logging and diagnostics

### Extended Features Added in This Fork

* Noonlight Dispatch API v2-compatible workflow support
* Sandbox testing support
* Sandbox server token override support
* API endpoint override support
* Token endpoint override support
* Human-readable alarm cause support
* Dispatch instruction injection support
* Sensor events: Noonlight sees which sensor started an alarm and what others see afterwards
* Webhook receiver support
* Dispatch success/failure Home Assistant events
* Fail-closed production/sandbox safety checks
* Improved error handling
* Better Home Assistant automation integration
* Removal of hardcoded notification behavior
* Cleaner event-driven architecture

## Installation

### HACS Installation

1. Open HACS.
2. Go to Integrations.
3. Open the menu in the upper-right corner.
4. Select Custom Repositories.
5. Add this repository URL:

```text
https://github.com/KruseLuds/noonlight-hass
```

6. Category: Integration.
7. Install the integration.
8. Restart Home Assistant.

### Manual Installation

Copy the `custom_components/noonlight` folder into your Home Assistant `custom_components` directory:

```text
/config/custom_components/noonlight
```

Then restart Home Assistant.

## Initial Noonlight Setup

Before configuring the integration, you should create or obtain the Noonlight account and API information needed for your use case.

You will typically need:

* Noonlight Client ID
* Noonlight Client Secret
* A U.S.-based phone number
* Address information or latitude/longitude information
* PIN information

You'll also need:

* Home Assistant
* Internet connectivity

### Credential Note

This integration currently uses the same OAuth-based credential workflow as the original Noonlight Home Assistant integration. If you follow the original Noonlight Home Assistant setup workflow, the Konnected onboarding process provides the OAuth Client ID and Client Secret expected by this integration.

Newer Noonlight developer accounts may instead expose Service Token and Webhook Secret credentials. Those are different authentication mechanisms and are not interchangeable with the OAuth Client ID and Client Secret expected by this integration.

If you obtained your Noonlight account through the original Konnected setup process, you should already have the required OAuth credentials.

Advanced users may optionally use production Dispatch API endpoints, sandbox Dispatch API endpoints, and sandbox server token overrides, depending on their testing and deployment requirements.

The original integration architecture uses Konnected-hosted token broker endpoints to obtain Noonlight access tokens. Advanced users may also use Home Assistant helpers and service-call overrides to switch between sandbox and production workflows.

You can install and configure the integration before all production credentials are finalized. However, you should not attempt LIVE dispatch until credentials, endpoint settings, address information, notification routing, and safety checks have been tested. 

Sandbox testing is strongly recommended before enabling LIVE production dispatch.

For instructions on obtaining the required OAuth credentials, see the original Noonlight Home Assistant setup guide:

https://github.com/konnected-io/noonlight-hass#initial-set-up

## Configuration and Reconfiguration

After installation:

1. Open Home Assistant.
2. Go to Settings -> Devices & Services.
3. Add Integration.
4. Search for Noonlight Enhanced.

The configuration flow is organized to make setup easier:

1. Name and location mode.
2. Address fields or latitude/longitude fields.
3. Credentials, endpoints, contact information, PIN, and instructions.

### Name and Location Mode

Choose a display name and whether the location should be configured by address or by latitude/longitude.

### Address or Latitude/Longitude

If you choose address mode, provide address line 1, optional address line 2, city, state, and ZIP code.

If you choose latitude/longitude mode, provide coordinates for the protected location.

### Credentials and Endpoints

You may be prompted for:

* Noonlight Client ID
* Noonlight Client Secret
* Noonlight API Endpoint
* Token Endpoint
* Phone number
* PIN
* Secondary contact information

Phone numbers must include the country code, as digits only, e.g. `15555555555` for a US number. Spaces, dashes, parentheses and `+` are removed. Setup rejects anything that is not 11-15 ASCII digits, which catches a missing country code before an emergency dispatch fails. It checks the format only, not whether the country code or the number is valid.
* Additional instructions

### Dispatch API Endpoints

Although the enhanced dispatch payload supports fields such as `alarm_cause` and `instructions`, both production and sandbox dispatch endpoints currently use `/dispatch/v1` in the URL.

Production dispatch endpoint:

```text
https://api.noonlight.com/dispatch/v1
```

Sandbox dispatch endpoint:

```text
https://api-sandbox.noonlight.com/dispatch/v1
```

The `/dispatch/v1` URL path should not be interpreted as meaning that only the original minimal payload is supported. This integration uses these dispatch endpoints with the enhanced dispatch payload.

The Platform API endpoint is not the endpoint used to create dispatches:

```text
https://api.noonlight.com/platform/v1
```

Token endpoint example:

```text
https://noonlight.konnected.io/ha/token
```

## Home Assistant Events

This integration fires Home Assistant events that can be used in automations, logging systems, dashboards, and notification routing workflows.

### `noonlight_alarm_attempted`

Fired whenever the integration attempts to create (trigger) a Noonlight alarm.

### `noonlight_alarm_created`

Fired when the external Noonlight service successfully creates an active alarm in response to the above creation.

### `noonlight_alarm_failed`

Fired when alarm creation fails. A failed `noonlight.cancel_alarm` also fires this event, with `action: cancel` and the `alarm_id`.

### `noonlight_alarm_canceled`

Fired once when an alarm is canceled. Data: `alarm_id`, `api_endpoint`, `environment`, and `source`:

* `home_assistant`: `noonlight.cancel_alarm` succeeded.
* `noonlight`: the status check found the alarm canceled, for example after you gave your PIN by phone. Only alarms with [sensor events](#sensor-events) are checked.

### `noonlight_sensor_events`

Fired for each upload of [sensor events](#sensor-events). Data: `alarm_id`, `success`, `events` (a list with `event_type`, `device_name` and `value`), and `error` if Noonlight did not accept them.

### `noonlight_webhook_received`

Fired whenever the integration receives an inbound webhook from the external Noonlight service.

## Recommended Home Assistant Helper Architecture

Many advanced Home Assistant users may prefer to separate TEST and LIVE dispatch behavior using Home Assistant helpers and automations.

A common approach is to create helper entities such as:

* Alarm Mode selector
* Noonlight Endpoint Mode selector
* Sandbox token helper
* Production endpoint helper
* Sandbox endpoint helper
* Notification routing helpers
* Dispatch enable/disable switches

Example helper concepts:

```text
Alarm Mode:
  LIVE
  Test
  Test Sensors/Messages

Noonlight Endpoint Mode:
  Production
  Sandbox
```

Home Assistant automations can then dynamically control sandbox vs production API endpoints, sandbox server token overrides, notification routing behavior, SMS and voice testing workflows, whether Noonlight dispatches are permitted, and dispatch logging/escalation workflows.

This allows users to safely test alarm automations without live dispatches, validate notification routing, verify sensor behavior, simulate intrusion/fire/medical workflows, separate sandbox and production credentials, and implement fail-closed production safety protections.

Example override fields used when calling `noonlight.create_alarm`:

```yaml
api_endpoint:
token_endpoint:
server_token_override:
```

This fork was designed to support automation-driven workflows where dispatch behavior, notification routing, testing modes, and safety protections are controlled externally by Home Assistant logic rather than hardcoded directly inside the integration.

## Service: `noonlight.create_alarm`

Creates an alarm request using the configured Noonlight dispatch endpoint or the optional per-request overrides. See the police, fire, medical, and sandbox examples below.

**When the integration is disabled or removed,** no alarm is dispatched. Until Home Assistant restarts, the action still exists and fires `noonlight_alarm_failed` instead. After a restart, Home Assistant reports it as an unknown action. If you still have `noonlight:` in `configuration.yaml`, delete that too before you remove the integration: a restart imports it again. Disabling the integration does not cancel alarms that are already active, and their webhook events no longer arrive. Until the restart, `noonlight.cancel_alarm` can still cancel them.

**Token requests** get a second try when the first one loses its connection, gets a temporary error (HTTP 429 or 5xx) or has no answer after 20 seconds. A slow first request goes on meanwhile, and the first good answer counts. That is one with a successful HTTP status (2xx), a token that is a non-empty text, and the field `expires`. Getting a token takes about 40 seconds at the latest. This limit is for the token only, not for the whole action. Without a token, `noonlight_alarm_failed` fires, so that an automation can notify somebody or try another way.

`noonlight.cancel_alarm` and the sensor events request their tokens the same way. For how long a cancel can take, see [below](#service-noonlightcancel_alarm). When sensor events get no new token, that is reported by `noonlight_sensor_events`, not by `noonlight_alarm_failed`: the alarm exists and is not affected.

**Known limitation: overlapping token requests.** When the first request needs more than 20 seconds, two of them run at the same time. It is not known whether the token endpoint then keeps the first token valid: Noonlight's documentation does not say so, and the automated tests use a fake server that accepts every token it has issued. If a new token makes the older one invalid, Noonlight can refuse the alarm with HTTP 401, and `noonlight_alarm_failed` fires. `noonlight.cancel_alarm` gets a new token once after a 401. Alarms created at the same time depend on this too.

### Sensor Events

`alarm_cause` and `instructions` are fixed once the alarm exists. With the optional fields below, the integration also reports sensors through the Dispatch API ([`POST /alarms/{id}/events`](https://docs.noonlight.com/reference/post_alarms-alarm-id-events-1)): what started the alarm, and what other sensors see while it is active.

**Off by default.** Turn it on under Settings > Devices & services > Noonlight Enhanced > Configure > "Send sensor events to Noonlight". No reinstall and no new credentials are needed, and the change applies at once. While it is off, which includes every installation upgraded from an earlier version, the fields below are ignored: no sensor is watched, nothing is sent and no status is polled. The alarm is created exactly as before, and `noonlight_sensor_events` reports that sensor events are disabled. Turning it off also stops the reporting for alarms that are active.

When it is on, only the sensors you name in a call are reported. Without `sensors` or `follow_sensors`, nothing changes. This needs a Dispatch API endpoint (one whose path ends in `/dispatch/v1`); with another one, the alarm is created without sensor events and `noonlight_sensor_events` says so.

| Field | Default | Notes |
|---|---|---|
| `sensors` | - | Entities that started the alarm. Sent as tripped, even if a door has closed again since, so list only sensors that did trip |
| `triggered_by` | `sensor` | `person` if somebody requested the alarm by hand |
| `follow_sensors` | - | Entities whose later changes are sent too. Motion that is detected when the alarm starts is included |
| `follow_minutes` | `30` | How long to follow the sensors and check the alarm status. 0 to 120 |
| `alarm_panel` | - | Stop following the sensors once this alarm panel is disarmed. If it is still disarmed when the alarm exists, no sensors are followed |

```yaml
action: noonlight.create_alarm
data:
  service: police
  alarm_cause: Front door opened while the alarm was armed away
  instructions: "Alarm permit #12345"
  sensors:
    - binary_sensor.front_door
  follow_sensors:
    - binary_sensor.kitchen_motion
    - binary_sensor.back_door
  alarm_panel: alarm_control_panel.home_alarm
```

**What can be sent.** `lock` entities, and `binary_sensor` entities with one of these device classes: `door`, `garage_door`, `opening`, `window`, `motion`, `occupancy`, `smoke`, `moisture`, `cold`, `connectivity`, `lock`. Any other entity is skipped with a warning in the log.

| Home Assistant | Noonlight attribute | Values |
|---|---|---|
| `door`, `garage_door`, `opening`, `window` | `contact` | `open` / `closed` |
| `motion`, `occupancy` (a room occupancy sensor) | `motion` | `detected` (`cleared` is not sent) |
| `smoke` | `smoke` | `detected` / `clear` |
| `moisture` | `water_leak` | `detected` / `cleared` |
| `cold` | `freeze` | `detected` / `cleared` |
| `connectivity` | `network_connection` | `lost` (off) / `established` (on) |
| `lock` entity, `lock` binary sensor | `lock` | `unlocked` / `locked` |

Not sent on purpose: `carbon_monoxide` (Noonlight has no event for it; it is never sent as smoke), `heat` (no event either), `presence` (on means somebody is home, often a phone, which is not motion) and `moving` (a device that moves). For these and every other unsupported sensor, the alarm text is all Noonlight gets, so keep describing the cause in `alarm_cause` and keep your dispatch `instructions`.

**What Noonlight receives.** For each reported sensor: its entity ID, its friendly name with the area name added when the name does not already contain it, the device's model and manufacturer (or "Unknown"), the attribute and value above, and the time. Nothing about sensors you did not name in the call.

**The alarm comes first.** Events are sent in the background after the alarm exists. Changes of `follow_sensors` are recorded from the moment `noonlight.create_alarm` is called, so a door that opens and closes again while the alarm is being created is reported too. If `alarm_panel` is disarmed in that time, only the changes before that are sent. A failure is logged and reported by `noonlight_sensor_events`; it never affects the alarm or its text, so keep describing the cause in `alarm_cause`. Every failure, including an unexpected error, fires `noonlight_sensor_events` with `success: false` and an `error`. Following ends `follow_minutes` after the alarm exists. What the sensors saw until then gets at most 10 more seconds to arrive, retries included (counted from the end of the first events if those take longer), and is reported as failed otherwise; when the alarm is canceled, what was still waiting is dropped. Only the first events (what started the alarm) always get their full retries, up to about five minutes in the worst case. Noonlight's API has no way to recognise a repeated request, so an upload that is retried after a timeout may show the same event twice, with the same time. To keep the list useful, the integration does not send "motion cleared", sends motion of a sensor at most once a minute, and stops reporting any other sensor after 50 changes.

**Status checks.** While it follows an alarm, the integration asks Noonlight for the alarm status every minute, and fires `noonlight_alarm_canceled` with `source: noonlight` if the alarm was canceled there. A later `noonlight.cancel_alarm` for that alarm then does nothing and is not a failure. Disarming `alarm_panel` stops the sensors, not the status checks, and does **not** cancel the alarm.

**Restarts.** Reporting and status checks live in memory only. Restarting Home Assistant, reloading the integration or turning the option off ends them, not the alarm, and they do not resume. After a restart, a cancel made at Noonlight is no longer noticed. `noonlight.cancel_alarm` keeps working after a restart as before (see below).

## Service: `noonlight.cancel_alarm`

Cancels an active alarm through the Dispatch API (`POST /alarms/{id}/status` with `status: CANCELED` and the PIN).

| Field | Default | Notes |
|---|---|---|
| `alarm_id` | **Required** | The `alarm_id` from `noonlight_alarm_created` |
| `pin` | Configured PIN | Noonlight verifies it before cancelling |
| `server_token_override` | - | Only to cancel a sandbox alarm created before a restart. Rejected for production |

`alarm_id` is required. A call without it fails (`noonlight_alarm_failed`) and sends nothing to Noonlight, rather than guessing which incident to cancel.

```yaml
action: noonlight.cancel_alarm
data:
  alarm_id: "{{ trigger.event.data.alarm_id }}"
```

**Events.** `noonlight_alarm_canceled` fires only when Noonlight confirms the cancellation (a 2xx response with `status: CANCELED`). Anything else, including token problems, a token renewal that takes longer than about 40 seconds, and a cancel request that takes longer than 20 seconds, fires `noonlight_alarm_failed` with `action: cancel` and the error. After a 401 both can happen a second time, so a failing cancel takes about 2 minutes in the worst case. A failed cancel means the alarm may still be active: answer Noonlight's call or text and give your PIN.

Disarming an alarm panel (Alarmo, manual, etc.) does **not** cancel a Noonlight dispatch. They are separate operations; only this action, confirmed by `noonlight_alarm_canceled`, cancels with Noonlight.

**Environment and restarts.** Each created alarm's route (API endpoint, token endpoint, environment) is stored in Home Assistant's `.storage`, **without tokens**, and kept for 24 hours. A cancel always goes to the environment that created the alarm, even after a restart or a change to the configured endpoint. An `alarm_id` this integration did not create in the last 24 hours (a typo, a stale ID, an alarm from another system) fails closed: nothing is sent to Noonlight and `noonlight_alarm_failed` explains why. The 24 hours are enforced at cancel time too, not only on restart.

If the route cannot be saved, the alarm is still created: `noonlight_alarm_created` carries `restart_safe_cancel: false`, a warning is logged, and a Repairs issue explains that cancelling after a restart is unavailable. It clears once saving works again.

**Tokens.**

| Alarm created with | Cancel uses |
|---|---|
| Production (token broker) | The same token while it has more than 5 minutes left, otherwise a token renewed through the token endpoint that created the alarm. A `401` renews once and retries once |
| Dev token | The configured dev token |
| Sandbox server token | The same token. After a restart it is gone: pass `server_token_override`, or the call fails closed without contacting Noonlight |

## Integration Information Entity

Noonlight Enhanced intentionally exposes a lightweight informational entity inside Home Assistant's Devices & Services UI.

The entity exists to:

* provide integration visibility inside Home Assistant
* improve discoverability for users
* preserve compatibility with Home Assistant integration UI expectations
* provide runtime guidance and integration information

The informational entity does NOT dispatch alarms.

Turning the entity on simply creates a Home Assistant persistent notification explaining that real alarm dispatching should be performed through the `noonlight.create_alarm` Home Assistant action/service.

This design intentionally separates:

* informational UI behavior
* runtime alarm dispatch behavior

The preferred and supported dispatch interface is:

```text
noonlight.create_alarm
```


This integration exposes the following Home Assistant service:

```text
noonlight.create_alarm
```

## Police Alarm Examples

Important:

Do not use the informational integration entity to dispatch alarms.

All supported alarm dispatch workflows should call:

```yaml
service: noonlight.create_alarm
```


### Simple Police Example

```yaml
service: noonlight.create_alarm
data:
  service: police
```

### Advanced Police Example

```yaml
service: noonlight.create_alarm
data:
  service: police
  alarm_cause: Garage entry door opened while armed away
  instructions: >
    Residential intrusion alarm.
    Alarm armed in Away mode.
    Homeowner not expected on premises.
    Garage entry door sensor triggered followed by mud room motion.
    Rear driveway accessible from side street.
    Contact homeowner before dispatch if possible.
```

## Fire Alarm Examples

### Simple Fire Example

```yaml
service: noonlight.create_alarm
data:
  service: fire
```

### Advanced Fire Example

```yaml
service: noonlight.create_alarm
data:
  service: fire
  alarm_cause: Basement smoke detector activated
  instructions: >
    Smoke detector triggered in basement utility room near furnace.
    Occupants evacuating structure.
    Rear basement entrance accessible from driveway.
    Homeowner responding.
```

## Medical Alarm Examples

### Simple Medical Example

```yaml
service: noonlight.create_alarm
data:
  service: medical
```

### Advanced Medical Example

```yaml
service: noonlight.create_alarm
data:
  service: medical
  alarm_cause: Medical alert button pressed by homeowner
  instructions: >
    Homeowner requested medical assistance.
    Front door may be unlocked for responders.
    Emergency contact responding to property.
```

## Extended Dispatch Examples

### Simple Extended Example

```yaml
service: noonlight.create_alarm
data:
  service: police
  alarm_cause: Front door intrusion detected
  instructions: Residential alarm. Contact homeowner before dispatch.
```

### Advanced Extended Example

```yaml
service: noonlight.create_alarm
data:
  service: police
  alarm_cause: Multiple intrusion sensors triggered while armed away
  instructions: >
    Alarm armed in Away mode.
    Basement window vibration sensor triggered followed by family room motion.
    No occupants expected home.
    Exterior cameras active.
    Contact homeowner before dispatch if possible.
    Responding officers may use front driveway entrance.
```

## Sandbox Testing Examples

### Simple Sandbox Example

```yaml
service: noonlight.create_alarm
data:
  service: police
  alarm_cause: TEST alarm only
  instructions: TEST ONLY. DO NOT DISPATCH.
  api_endpoint: https://api-sandbox.noonlight.com/dispatch/v1
  token_endpoint: https://noonlight.konnected.io/ha/token
  server_token_override: YOUR_SANDBOX_SERVER_TOKEN
```

### Advanced Sandbox Example

```yaml
service: noonlight.create_alarm
data:
  service: police
  alarm_cause: TEST intrusion workflow validation
  instructions: >
    TEST ONLY.
    DO NOT DISPATCH.
    Validating Home Assistant automation routing,
    notification sequencing,
    webhook handling,
    dispatch event logging,
    and production safety protections.
  api_endpoint: https://api-sandbox.noonlight.com/dispatch/v1
  token_endpoint: https://noonlight.konnected.io/ha/token
  server_token_override: YOUR_SANDBOX_SERVER_TOKEN
```

## Sandbox vs Production

This fork adds explicit protections intended to reduce accidental production dispatches.

### Sandbox Safety Checks

If the integration detects a sandbox API endpoint but no sandbox server token override is supplied, the dispatch will fail closed.

### Production Safety Checks

If the integration detects a production API endpoint while a sandbox server token override is present, the dispatch will fail closed.

These protections are intended to reduce accidental live dispatches during testing.

Advanced users may also add their own helper-driven safety rules, such as allowing only these combinations:

```text
Alarm Mode = Test  + Endpoint Mode = Sandbox
Alarm Mode = LIVE  + Endpoint Mode = Production
```

and blocking these dangerous combinations:

```text
Alarm Mode = Test  + Endpoint Mode = Production
Alarm Mode = LIVE  + Endpoint Mode = Sandbox
```

## Webhook Support

This fork includes an optional webhook receiver.

The integration registers a fixed Home Assistant webhook ID:

```text
noonlight_dispatch_events
```

The public webhook URL format is:

```text
https://YOUR_HOME_ASSISTANT_DOMAIN/api/webhook/noonlight_dispatch_events
```

Webhook settings are intentionally not shown in the normal Reconfigure screen. The integration owns the webhook endpoint internally, and users normally configure the public URL in Noonlight or in whatever Noonlight developer/dashboard workflow is being used.

The intent is to keep these responsibilities separate:

* The integration receives inbound Noonlight webhook payloads.
* Home Assistant events expose the payload to automations.
* Home Assistant helpers and automations decide whether to notify, log, escalate, or ignore the webhook.

When a webhook is received, the integration fires:

```text
noonlight_webhook_received
```

Webhook behavior may vary depending on Noonlight account configuration, sandbox vs production behavior, Dispatch API behavior, and Tasks/Verification API behavior.

### Local Webhook Test

You can test the Home Assistant webhook receiver locally from the Home Assistant terminal:

```bash
curl -i -X POST \
  -H "Content-Type: application/json" \
  -d '{"event":"manual_test","status":"ok","source":"curl","message":"Noonlight webhook test from Home Assistant terminal"}' \
  http://127.0.0.1:8123/api/webhook/noonlight_dispatch_events
```

Expected response:

```text
HTTP/1.1 200 OK
OK
```

A successful test should also fire the Home Assistant event `noonlight_webhook_received`.

## Recommended Webhook Helper Architecture

Advanced users may want helpers that control how webhook payloads are handled.

Example helper concepts:

```text
Webhook SMS Enabled:
  on/off

Webhook Persistent Notification Enabled:
  on/off

Webhook Influx Logging Enabled:
  on/off

Webhook Debug Mode:
  on/off
```

This allows users to decide whether webhook events should create persistent notifications, send SMS messages, write to InfluxDB, trigger dashboards, or remain silent except for logs.

## Example Webhook Automations

### Persistent Notification on Webhook Receipt

```yaml
- alias: Noonlight Webhook - Persistent Notification
  trigger:
    - platform: event
      event_type: noonlight_webhook_received
  action:
    - service: persistent_notification.create
      data:
        title: Noonlight Webhook Received
        message: >
          Noonlight sent a webhook.
          Webhook ID: {{ trigger.event.data.webhook_id | default('unknown') }}
          Event: {{ trigger.event.data.payload.event | default('unknown') }}
          Payload: {{ trigger.event.data.payload | default({}) }}
```

### Conditional SMS Notification on Webhook Receipt

```yaml
- alias: Noonlight Webhook - Optional SMS
  trigger:
    - platform: event
      event_type: noonlight_webhook_received
  condition:
    - condition: state
      entity_id: input_boolean.noonlight_webhook_sms_enabled
      state: "on"
  action:
    - service: notify.mobile_app_your_phone
      data:
        title: Noonlight Webhook Received
        message: >
          Noonlight webhook received.
          Event={{ trigger.event.data.payload.event | default('unknown') }}
```

### Logging Webhook Events to InfluxDB

```yaml
- alias: Noonlight Webhook - Influx Logging
  trigger:
    - platform: event
      event_type: noonlight_webhook_received
  condition:
    - condition: state
      entity_id: input_boolean.noonlight_webhook_influx_logging_enabled
      state: "on"
  action:
    - service: influxdb.write
      data:
        measurement: noonlight_webhook
        tags:
          webhook_id: "{{ trigger.event.data.webhook_id | default('unknown') }}"
          event: "{{ trigger.event.data.payload.event | default('unknown') }}"
        fields:
          payload: "{{ trigger.event.data.payload | to_json }}"
```

## Example Home Assistant Automations

### Trigger Noonlight From Alarmo

#### Simple Example

```yaml
automation:
  - alias: Trigger Noonlight From Alarmo
    trigger:
      - platform: state
        entity_id: alarm_control_panel.home_alarm
        to: triggered
    action:
      - service: noonlight.create_alarm
        data:
          service: police
          alarm_cause: Alarmo intrusion alarm triggered
```

#### Advanced Example

```yaml
automation:
  - alias: Trigger Noonlight From Alarmo
    trigger:
      - platform: state
        entity_id: alarm_control_panel.home_alarm
        to: triggered
    action:
      - service: noonlight.create_alarm
        data:
          service: police
          alarm_cause: >
            Alarm armed Away. Mud room storm door opened followed by kitchen motion.
          instructions: >
            Residential intrusion alarm.
            Homeowner not expected on premises.
            Exterior cameras active.
            Contact homeowner before dispatch if possible.
```

#### Example With Sensor Events

Alarmo lists the sensors that tripped in its `open_sensors` attribute:

```yaml
automation:
  - alias: Trigger Noonlight From Alarmo
    triggers:
      - trigger: state
        entity_id: alarm_control_panel.home_alarm
        to: triggered
    actions:
      - variables:
          tripped: "{{ (state_attr('alarm_control_panel.home_alarm', 'open_sensors') or {}).keys() | list }}"
      - action: noonlight.create_alarm
        data:
          service: police
          alarm_cause: "{{ tripped | map('state_attr', 'friendly_name') | join(', ') or 'Alarm triggered' }}"
          sensors: "{{ tripped }}"
          follow_sensors:
            - binary_sensor.front_door
            - binary_sensor.kitchen_motion
          alarm_panel: alarm_control_panel.home_alarm
```

### Smoke Alarm Example

#### Simple Example

```yaml
automation:
  - alias: Trigger Noonlight Fire Dispatch
    trigger:
      - platform: state
        entity_id: binary_sensor.smoke_alarm
        to: "on"
    action:
      - service: noonlight.create_alarm
        data:
          service: fire
          alarm_cause: Smoke alarm detected
```

#### Advanced Example

```yaml
automation:
  - alias: Trigger Noonlight Fire Dispatch
    trigger:
      - platform: state
        entity_id: binary_sensor.basement_smoke_detector
        to: "on"
    action:
      - service: noonlight.create_alarm
        data:
          service: fire
          alarm_cause: Basement utility room smoke detector activated
          instructions: >
            Smoke detector activated near furnace and electrical panel.
            Occupants evacuating structure.
            Rear basement entrance accessible from driveway.
            Homeowner responding.
```

## Example Advanced Alarm Routing Architecture

Advanced users may choose to integrate this fork alongside:

* Alarmo
* Twilio
* Home Assistant helpers
* InfluxDB
* Grafana
* Persistent notifications
* Logbook
* Voice call automations
* SMS escalation workflows
* Household notification routing

Example workflows may include TEST vs LIVE dispatch modes, sandbox vs production endpoint separation, dispatch deduplication windows, family escalation sequencing, voice call escalation, SMS queueing, inbound webhook event handling, dashboard monitoring, and automated dispatch logging.

This integration is intentionally designed to integrate cleanly with broader Home Assistant automation ecosystems.

## Automated Tests

`tests/` holds automated tests for `noonlight.cancel_alarm`, the sensor events, and the contact phone validation. They run against a mocked Noonlight Dispatch API and token broker on localhost, so they need no credentials and make no real Noonlight calls. CI runs them on every push and pull request (`.github/workflows/tests.yml`).

```bash
pip install -r requirements_test.txt
pytest tests
```

Live sandbox testing stays manual and separate: use your own developer credentials locally and never commit them.

To observe a cancellation in Home Assistant, open **Developer Tools > Events**, type `noonlight_alarm_canceled` into the event subscription field, and start listening **before** invoking the action. Home Assistant does not list every possible event type in its sidebar, and the event listener does not replay events that already occurred. A `noonlight_webhook_received` event with an `alarm.closed` payload is a separate confirmation that Noonlight closed an alarm; it does not, by itself, prove which cancellation method initiated closure.

## Recommended Testing Workflow

### 1. Configure Sandbox Mode First

Before enabling production dispatching, thoroughly test your complete workflow in the Noonlight Sandbox environment.

Recommended sandbox validation steps:

* Verify SMS notifications
* Verify voice call notifications
* Verify Home Assistant events
* Verify Home Assistant automations
* Verify dispatch instructions
* Verify address information
* Verify cancellation and PIN workflows
* Verify sandbox endpoint selection
* Verify sandbox token handling
* Verify production safety protections
* Verify notification routing
* Verify logging and diagnostics
* Verify fail-safe behavior during errors
* Verify webhook event handling

### 2. Test Production Carefully

Once sandbox testing is fully validated, production testing should be approached cautiously.

Repeat the same categories of testing in production while carefully coordinating with all affected household members, emergency contacts, and monitoring workflows.

Always notify anyone who may receive alarm calls or SMS alerts before testing.

## Recommended Production Readiness Checklist

Before relying on LIVE dispatch behavior, verify:

* Address information is correct
* PIN information is correct
* Phone numbers are correct
* Sandbox testing completed successfully
* SMS notifications work correctly
* Voice call notifications work correctly
* Webhook handling works correctly
* Home Assistant automations behave correctly
* TEST vs LIVE helper protections work correctly
* Sandbox vs production protections work correctly
* Deduplication logic works correctly
* Internet connectivity is stable
* Household members understand testing procedures
* Notification escalation routing works correctly
* Alarm cancellation workflows are understood

## Notification Routing and Dedicated Alarm Numbers

Many users may prefer to use a dedicated phone number and messaging workflow for alarm-related notifications and testing.

While this integration itself does not require Twilio, VoIP services, or any specific SMS provider, advanced Home Assistant users may choose to integrate additional notification systems such as Twilio, VoIP providers, SMS gateways, Home Assistant mobile notifications, voice call automations, and family notification routing workflows.

Using a dedicated alarm notification number can separate alarm traffic from personal messaging, simplify testing workflows, make alarm calls and texts immediately recognizable, allow independent SMS/call routing automations, help coordinate household notifications, and allow centralized logging and auditing.

## Logging and Diagnostics

This fork is intended to integrate cleanly with Home Assistant automations, persistent notifications, system log, Logbook, InfluxDB, Grafana, Twilio notification routing, and Alarmo.

The integration intentionally fires Home Assistant events instead of forcing hardcoded notification behavior.

## Known Limitations

* Requires internet connectivity
* Requires Noonlight service availability
* Requires Home Assistant availability
* Dispatch behavior depends on Noonlight systems
* Sandbox behavior may differ from production
* Webhook behavior may differ between Noonlight products/APIs
* Not officially supported by Noonlight
* Not officially supported by Konnected
* Not officially supported by Home Assistant

## Credits

Original integration concept and implementation:

* Konnected
* Original Noonlight Home Assistant integration contributors

This repository is a community-maintained fork intended to modernize and extend functionality.

* [ChuckBuilds](https://github.com/ChuckBuilds) for the cancellation service, persistence and token-safety implementation, and automated cancellation tests contributed through [PR #2](https://github.com/KruseLuds/noonlight-hass/pull/2).

## Related Links

### Noonlight

[https://noonlight.com](https://noonlight.com)

### Noonlight API Docs

[https://docs.noonlight.com](https://docs.noonlight.com)

### Konnected

[https://konnected.io](https://konnected.io)

### Home Assistant

[https://www.home-assistant.io](https://www.home-assistant.io)

## Terms and Liability

Please read and understand the following:

### Noonlight Terms

[https://noonlight.com/terms](https://noonlight.com/terms)

### Konnected Terms

[https://konnected.io/terms](https://konnected.io/terms)

### Home Assistant Terms

[https://www.home-assistant.io/tos/](https://www.home-assistant.io/tos/)

By using this software, you acknowledge that:

* You are responsible for testing your system
* You are responsible for understanding your automations
* You are responsible for validating all emergency contact information
* You are responsible for all dispatch outcomes
* This software may fail
* False alarms may occur
* Emergency dispatches may fail or be delayed

Use entirely at your own risk.
