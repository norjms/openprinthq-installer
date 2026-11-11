# The install API, version 1

The interview is a state machine over one document, exposed under `/api/v1/install/` (V1-MGR-04). The
manager's own interface is a client of this API and nothing else, so anything the interface does, a
script can do too.

## Stability guarantee

Within version 1:

- No path below is removed or renamed, and no request field is removed, renamed or made required.
- New request fields are optional. New response fields may appear; clients ignore what they do not know.
- Error codes come from the error catalogue and are never removed or renamed (V0-ERR-02).

A change that breaks any of this is version 2, under `/api/v2/install/`, with version 1 kept alongside
it for at least one release. The list of paths is pinned by `backend/tests/golden/install_api_routes.txt`.

## The state

`GET /api/v1/install/state` returns everything a client needs, and every `POST` returns the same
document after its change:

| Field | Meaning |
|---|---|
| `api_version` | `1`. |
| `install_id` | This installation's ID, fixed from the first call. |
| `stage`, `stages` | Where the interview is, and the order: `preflight`, `farm`, `access`, `components`, `steps`, `apply`, `summary`. |
| `preflight` | The printer address given and each check: `id`, `title`, `status`, `detail`, and `error` or `warning` with the catalogue `code`, `message` and `check` list. |
| `farm` | The two `choices`, the chosen `value`, the `workspace_name`, whether it is `locked`, and the `notes` to show. |
| `access` | `away_from_home` and `hub_hostname`. |
| `components` | The `questions` (with each one's `choices` and `skip_consequence`) and the `answers`. |
| `steps` | Each guide-and-verify step this installation needs: explanation, link, fields, and its `result`. |
| `pending` | Steps still `blocking` the installation, and deferred ones to do `later`. |
| `plan` | The plan, once built. Never contains a secret. |
| `apply` | The apply journal, once started. |
| `secrets` | Which secrets are set, as `{reference: true}`. Never a value (V1-MGR-03). |

## Calls

| Call | Body | Does |
|---|---|---|
| `POST /preflight` | `{"printer_address": "192.0.2.10:7125"}` (optional) | Runs the checks; can be run again any time before apply. |
| `POST /preflight/continue` | none | Moves on, if no check failed. |
| `POST /farm` | `{"farm": "legacy_farm" or "openprinthq", "workspace_name": "..."}` | Records the farm. Refused with `FARM_LOCKED` once the hub is set up. |
| `POST /access` | `{"away_from_home": false, "hub_hostname": "hub.example.org"}` | Records how the hub will be reached. |
| `POST /components` | `{"answers": {"database": {"choice": "need"}, "spoolman": {"choice": "have"}}}` | `have`, `need` or `skip` per component; the database takes `"method": "adopt"` or `"manual"` with `have`. |
| `POST /steps/{id}/verify` | `{"values": {"field": "value"}}` | Runs one step's check and records the result. |
| `POST /steps/{id}/defer` | none | Leaves a deferrable step for later. |
| `POST /back` | `{"stage": "farm"}` | Returns to an earlier stage, keeping answers. Not after the hub is set up. |
| `POST /apply` | none | Starts the installation in the background (202). |
| `GET /apply` | none | The apply journal: `state` and each phase's `status`, `started`, `finished` and `error`. |

## Errors

A refused call answers `400` (or `422` for a malformed body) with:

```json
{"error": {"code": "PRE_BLOCKED", "message": "...", "check": ["..."], "detail": "..."}}
```

A step that runs but does not pass is not an error: the call succeeds and the step's `result` carries
the failure.
