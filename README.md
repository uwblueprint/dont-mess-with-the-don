# Don't Mess With The Don

Don't Mess With The Don (DMWTD) is a non-profit organization based in the GTA that focuses on environmental and community initiatives. DMWTD connects volunteers, residents, and local partners and hosts events, educational programs, and fundraising initiatives related to sustainability.

## The Problem

A lot of people register for volunteering events online but don't show up. This is a recurring problem — the actual output of volunteer efforts isn't living up to its potential.

## Our Solution

This project is built by [UW Blueprint](https://uwblueprint.org) to address this with a centralized event management portal. The platform streamlines event discovery, attendee registration and vetting, attendance tracking, and data reporting for both staff and community members.

## Stack

- **Backend:** Python (FastAPI + SQLModel)
- **Frontend:** React (TypeScript)
- **Database:** PostgreSQL
- **Infrastructure:** Docker

## Environment Setup

### Prerequisites

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) installed and running
- Node.js 24+ (install directly from [nodejs.org](https://nodejs.org/) or via [nvm](https://github.com/nvm-sh/nvm))

### Initial Setup

1. Clone this repository and `cd` into the project folder
2. Set up environment files:

   **Ask PL** To share `.env` (root) and `frontend/.env` and place them in the repo root and `frontend/` respectively.

   Optional `frontend/.env` variables for the map POC (`/mapPOC`):

   | Variable | Purpose |
   | --- | --- |
   | `REACT_APP_GOOGLE_MAPS_API_KEY` | Google Maps JavaScript API key. Without it, the Google tab renders in watermarked development mode. |
   | `REACT_APP_GOOGLE_MAPS_MAP_ID` | Google Cloud map ID for advanced markers and cloud styling. Defaults to Google's `DEMO_MAP_ID`. |

   The Leaflet and MapLibre tabs need no keys. Restart the frontend after editing `.env`.

3. Start all services:
```bash
docker-compose up --build
```

The backend runs at http://localhost:8080 and the frontend at http://localhost:3000.

### Python Backend

The backend uses **FastAPI** with **SQLModel** (SQLAlchemy + Pydantic). Database migrations are managed with Alembic and run automatically on container startup.

#### Generating a new migration

After modifying a model in `backend/python/app/models/`, generate a migration:

```bash
docker exec -it don-backend alembic revision --autogenerate -m "describe your change"
```

Alembic diffs your models against the current DB schema and writes the migration file to `backend/python/migrations/versions/`.

#### Running migrations manually

```bash
docker exec -it don-backend alembic upgrade head
```

### Seeding sample data (development & testing)

Sample data lives as plain CSV files in `backend/python/seeds/` — one file per
table (`event_types.csv`, `users.csv`, `events.csv`, `form_submissions.csv`,
`registrations.csv`, `attendance.csv`). To change what gets seeded, just edit
the CSVs; the header row of each file matches the model's field names.

Run the seeder against the running dev database (via the `make` shortcuts, with
the raw commands shown for reference):

```bash
# Seed only if the database is empty (safe to run anytime)
make seed          # docker exec -it don-backend python -m app.seed

# Wipe the seeded tables and reload them from the CSVs
make seed-reset    # docker exec -it don-backend python -m app.seed --reset

# Wipe and seed the test database instead of the dev database
make seed-test     # docker exec -it -e APP_ENV=testing don-backend python -m app.seed --reset
```

Run `make help` to see all available shortcuts (start/stop, migrations, linting,
tests, DB shell, etc.).

To seed automatically when the backend container starts, set `SEED_DB=true` in
the root `.env`. Startup seeding is off by default and idempotent — it skips if
the database already has data, so it is safe to leave enabled across restarts.

**CSV notes:**
- Blank cells fall back to the model default (usually `NULL`) — leave optional
  columns empty.
- Rows are inserted in file order, so list parents before children in
  `users.csv` (the `guardian_id` self-reference).
- JSON/array columns (`form_json`, `response_json`, `post_event_photo_keys`, `notes`) must
  contain valid JSON, e.g. `{"formId": "frm_beach_cleanup"}` or `["a", "b"]`.
  Wrap those cells in double quotes and double any internal quotes (standard
  CSV quoting).
- `form_json` and `response_json` must follow the registration form schema: a
  response's `formId`, `formVersion` and answers have to match the form of the
  event it points to (the event's own `form_json`, or its event type's when
  that is blank).

### Useful Commands

```bash
# List running containers
docker ps

# Open a shell in the backend container
docker exec -it don-backend /bin/bash

# Open a psql shell in the database container
docker exec -it don-db psql -U postgres -d postgres

# Lint Python code (check only)
docker exec don-backend ruff check .

# Auto-fix lint issues
docker exec don-backend ruff check --fix .

# Format Python code
docker exec don-backend ruff format .

# Check formatting without applying
docker exec don-backend ruff format --check .

# Type check
docker exec don-backend mypy .

# Run Python tests
docker exec -it don-backend pytest
```

## Registration Forms

Events can have a registration form. The form definition is stored as JSON on `event_types.form_json` (the template for an event type) and can be overridden per event on `events.form_json`. A user's answers are stored as JSON on `form_submissions.response_json`. Both formats are defined by the Pydantic schemas in `backend/python/app/models/form.py` and validated whenever an event, event type or form submission is created or updated through the API. When a form submission is created or its response is updated, the response is also checked against the event's form (the event's own `form_json`, falling back to its event type's) with `validate_form_response` in `backend/python/app/utilities/form_validation.py`; a response that does not match returns a 422.

`None` or `{}` means "no form" / "no response". Unknown keys are rejected everywhere.

### Form JSON definition

A form is an ordered list of **questions**; they render in list order. Questions are referenced by `id`, never by their label, so two questions may share a label.

```json
{
  "formId": "frm_workshop_signup",
  "version": 1,
  "title": "Workshop Registration",
  "questions": [
    { "id": "q_name", "type": "short_answer", "label": "Name", "required": true },
    { "id": "q_email", "type": "email", "label": "Email", "required": true },
    { "id": "q_why", "type": "paragraph", "label": "Why are you joining?" },
    {
      "id": "q_dietary",
      "type": "multiple_choice",
      "label": "Dietary restrictions",
      "required": true,
      "options": [
        { "id": "opt_none", "label": "None" },
        { "id": "opt_veg", "label": "Vegetarian" }
      ]
    },
    {
      "id": "q_food",
      "type": "checkboxes",
      "label": "What food do you want during the event",
      "options": [
        { "id": "opt_pizza", "label": "pizza" },
        { "id": "opt_cookies", "label": "cookies" }
      ]
    },
    { "id": "q_birthday", "type": "date", "label": "Birthday" },
    { "id": "q_arrival", "type": "time", "label": "Arrival time" }
  ]
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `formId` | yes | Non-empty string identifying the form |
| `version` | no (default `1`) | Integer ≥ 1; bump it when the questions change |
| `title` | yes | Display title |
| `questions` | yes | At least one question; `id`s must be unique within the form |
| `questions[].id` | yes | Stable key used in `answers` |
| `questions[].type` | yes | One of the types below |
| `questions[].label` | yes | Display text |
| `questions[].required` | no (default `false`) | |
| `questions[].options` | choice types only | List of `{ "id", "label" }`; option `id`s must be unique within the question |

| Type | UI input | Answer format |
| --- | --- | --- |
| `short_answer` | single-line text | string |
| `paragraph` | multi-line text | string |
| `email` | email input | string matching a basic email pattern |
| `date` | date picker | `"YYYY-MM-DD"` |
| `time` | time picker | `"HH:MM"` (24-hour) |
| `multiple_choice` | radio buttons | one option `id` (string) |
| `checkboxes` | checkboxes | list of option `id`s, no duplicates |

### Form JSON response

```json
{
  "formId": "frm_workshop_signup",
  "formVersion": 1,
  "answers": {
    "q_name": "Ben Ng",
    "q_email": "ben@example.com",
    "q_dietary": "opt_veg",
    "q_food": ["opt_pizza", "opt_cookies"],
    "q_birthday": "2000-11-29",
    "q_arrival": ""
  },
  "responseVersion": 1
}
```

`answers` maps question `id` to its answer. An unanswered question may be omitted or given as `""` / `[]`; a whitespace-only string also counts as unanswered. `responseVersion` defaults to `1`.

To be accepted for an event that has a form, a response must use the form's `formId` and `version`, answer only questions that exist in the form, answer every required question, and match each question's answer format. An empty response is rejected. Events without a form are not checked beyond the response's shape.

### Design decisions

- **Questions are identified by `id`, not `key`.** The `id` is the stable key used in `answers`; it never changes when a label is edited.
- **Options are `{ "id", "label" }`, not `{ "value", "label" }`.** Answers store option `id`s, so an option's label can be reworded without invalidating existing responses.
- **Order is list position.** Questions and options render in the order they appear in their lists; there is no `order` field to keep in sync.
- **No sections.** A form is a flat list of questions. `sections`, `goToSection` and a response `path` are rejected as unknown keys.

### Feedback forms

The post-event feedback form isn't tied to one event. It lives in the `forms` table (`id` + `form_json`, same format as above), and the newest row is the current form for every event. `GET /feedback-form` returns it, and `PUT /feedback-form` (admin, short-answer questions only) saves changes as a new row, so old answers keep the questions they answered. `/forms` gives access to every row.

- A submission to one of these forms sets `form_id` on the form submission. Its response is checked against that form instead of the event's registration form. Submissions without a `form_id` are registration responses, as before.
- `GET /events/{event_id}/feedback` returns every submission for that event that has a `form_id`. `GET /form_submissions/?form_id=...` filters by form.
- A form can't be deleted while submissions still use it (409).

## Object storage (Cloudflare R2)

File uploads go to Cloudflare R2 (S3-compatible, accessed with boto3) through `R2StorageService` (`backend/python/app/services/implementations/storage_service.py`, get it with `get_storage_service()`). Config is read from the root `.env` through `app/config.py`:

| Variable | Required | Notes |
|---|---|---|
| `R2_ENDPOINT_URL` | yes | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `R2_PUBLIC_BUCKET_NAME` | yes | `dmwtd-public-{env}`. Public access enabled on this bucket only |
| `R2_PRIVATE_BUCKET_NAME` | yes | `dmwtd-private-{env}`. Never public |
| `R2_PUBLIC_BASE_URL` | yes | Public URL of the public bucket (r2.dev subdomain or custom domain) |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | yes | From an R2 API token with access to both buckets |
| `R2_KEY_PREFIX` | no | e.g. `dev/` or `prod/` if environments share a bucket |
| `SIGNED_URL_TTL_MEDIA_SECONDS` | no | Default `3600` (profile pics, post-event photos) |
| `SIGNED_URL_TTL_WAIVER_SIGNED_SECONDS` | no | Default `300` (completed/signed waivers) |

The R2 settings are required in production, where missing ones fail the deploy. In development and testing you can leave all of them unset: the app then uses `UnconfiguredStorageService`, which returns placeholder URLs (`https://r2-not-configured.invalid/...`) and raises on upload or delete. Setting only some of them is an error in every environment.

R2 enables public access per bucket, so each environment has two buckets: a public one for objects anyone may fetch and a private one reachable only through short-lived signed URLs. `url_for(key, visibility)` builds either: a permanent public URL, or a signed URL (signing is local, no network call). `upload_file` and `delete_file` take a `BucketVisibility` to pick the bucket. Keys are UUID-based (`events/{event_id}/{uuid}.jpg`, from `build_key`), never the uploaded filename, and the environment's key prefix is applied by the service, so the same key works in every environment.

### Access model: public-read vs signed URLs

The database stores **object keys only** (never URLs, never a signed URL). Serializers in `app/serializers/` build each response from its row and call `url_for` on the storage service for the URL fields; routes return `event_read(event, storage)` and so on, and the ORM models know nothing about storage.

| Type | Column | Bucket / access | Lifetime |
|---|---|---|---|
| Event / series / type headline image | `events.headline_image_key`, `event_series.headline_image_key`, `event_types.headline_image_key` | public; permanent URL | n/a |
| Waiver template (blank PDF) | `waiver_template.document_key` | public; permanent URL | n/a |
| Profile pic | `users.profile_pic_key` | private; signed URL | ~1 hour |
| Post-event photos (events only) | `events.post_event_photo_keys[]` | private; signed URL, admins and the event's attendees only | ~1 hour |
| Completed waivers | `waiver_signed.document_key` (empty if accepted with a checkbox) | private; signed URL, owner / guardian / admin only | ~5 minutes |

Why: headline images and blank templates are promotional or contain no personal data, so a public URL is fine (and cacheable). Photos of identifiable people (often minors) and signed waivers are private, so deleting the object makes every link stop working within the URL lifetime. Signing is local (no network call).

API responses return resolved URLs in the fields `headline_image_url`, `post_event_photo_urls`, `profile_pic_url` and `document_url`. Only admins also get the keys of events, event types and series (`headline_image_key`, `post_event_photo_keys`); for everyone else they are null. So is `notification_body`, which people with a spot get by email. Saving `post_event_photo_keys` replaces the whole list, so to add or remove one photo, start from the keys in the response and send all the ones to keep. `[]` removes them all, and null is refused. **Frontend:** if the keys are null, load the record again as an admin instead of saving. Treat the URLs as opaque strings, and refetch the record when an image returns 403 or the URL has expired. `post_event_photo_urls` (post-event photos) are filled only for admins and the event's attendees: anyone with an accepted registration or a check-in for that event, and the guardian of such a child (`app/utilities/photo_access.py`). Everyone else, including anonymous callers, gets an empty list. Event series have no post-event photos. Completed waivers are fetched with `GET /waiver-signed/{id}/url`, which checks authorization and returns a fresh 5-minute URL. A waiver accepted with the checkbox at sign-up (`accepted_waiver_template_id` on `POST /registrations/`) has no file, so that route returns a 404 for it. `GET /events/{id}/waiver` says whether someone still has to accept an event's waiver, with the template's id to send back and a link to the blank document.

**Deleting files:** when a row stops using a headline image, post-event photo or profile picture (it's replaced, removed or the row is deleted), the service adds the key to `unused_files` in the same transaction (`note_unused_files` in `app/utilities/unused_files.py`). The `delete_unused_files` job runs every 5 minutes and deletes those files, skipping any that something still uses, since a series shares its image with its events. If R2 fails, it tries again in the next run. Waiver templates and signed waivers are never deleted.

## Production settings

Set these where the backend is deployed. With `APP_ENV=production`, the app doesn't start if another one is missing, except `STRIKE_NO_SHOW_START`.

| Variable | Value |
|---|---|
| `APP_ENV` | `production` |
| `DATABASE_URL` | The Postgres address as the host gives it. `postgres://`, `?sslmode=require` and `?host=/cloudsql/...` work. Other options are only used by migrations |
| `FIREBASE_PROJECT_ID` | The project the frontend logs in with. See [Auth](#auth) |
| `FRONTEND_URL` | `https://<frontend domain>`. See [Frontend URL](#frontend-url) |
| `CORS_ORIGINS` | The sites that may call the API, as a JSON list: `["https://<frontend domain>"]`, with no `/` at the end |
| `R2_...` | See [Object storage](#object-storage-cloudflare-r2) |
| `RESEND_API_KEY`, `EMAIL_FROM` | See [Email](#email-resend) |
| `STRIKE_NO_SHOW_START` | The launch date. See [Strikes](#strikes) |

Run one server process, and pick a host that never puts it to sleep: the jobs that send emails, give strikes and release spots run inside it.

## Frontend URL

The backend builds some links that point at the frontend (for example event check-in links). It reads the frontend's base URL from `FRONTEND_URL` in the root `.env`, defaulting to `http://localhost:3000`. Set it in every deployed environment, e.g. `FRONTEND_URL=https://<frontend domain>`.

## Email (Resend)

Emails are sent through [Resend](https://resend.com) by `ResendEmailService` (`backend/python/app/services/implementations/email_service.py`). Get it with `get_email_service()` and call `await send_email(to, subject, html, text=..., idempotency_key=...)`. It returns Resend's email id, or raises `EmailSendError` (with `status_code`, e.g. `429` when rate limited, and Resend's `name` for the error). Pass an `idempotency_key` from scheduled jobs (e.g. `reminder/<group id>`) so a retried run can't send the same email twice.

| Variable | Required | Notes |
|---|---|---|
| `RESEND_API_KEY` | in production | From Resend's API keys page. Without it, development and testing log emails instead of sending them (`LoggingEmailService`). To see them: `docker logs -f don-backend 2>&1 \| grep -A 15 "Email not sent"` |
| `EMAIL_FROM` | with the key | Sender, e.g. `Don't Mess With The Don <noreply@yourdomain>`. The domain must be verified in Resend (DNS records). Before that, `onboarding@resend.dev` only delivers to the Resend account owner's own address; `delivered@resend.dev` is a safe test recipient. |

Resend allows 10 requests per second by default.

Nothing is emailed from a request. A job runs every 5 minutes (`send_due_emails`, using `notification_service.py`) and emails the account holder, which is the guardian for children:

- after a sign-up: they're in, on the waitlist, or entered in the lottery
- when they get a spot, or a lottery is drawn without them getting one
- 48 hours before the event, as a reminder (skipped if they got their spot later than that, and sent again if staff move the event to a later date)
- when they get a strike, or one is removed
- when they have to confirm their spot, with a deadline and a link to `{FRONTEND_URL}/confirm/<group id>`
- again, with the same deadline, when staff remind everyone who hasn't answered (`POST /events/{id}/confirmation-reminders`, once an hour at most)
- when they lose that spot because they didn't answer in time

Before sending, each run frees the spots whose deadline has passed and gives them to the waitlist. Then it asks people with 2 or more active strikes to confirm, from 72 hours before their event (`confirmation_service.py`). The deadline is set when the confirm email is first tried, and only people whose email went out can lose their spot.

A family gets one email. People who still have to confirm their spot get no other emails about it until they answer. `registrations.emailed_status` and `reminder_sent_at`, `confirmation_requests.email_status` and `reminder_sent_at`, and `strikes.emailed_active` remember what was sent. An email that fails is tried again in the next run, until the event starts or the strike expires. At Resend's limit (100 emails a day on the free plan) the run stops, and the rest go out in a later one.

The wording is in `backend/python/app/utilities/email_texts.py`.

## Strikes

People get strikes for missing events. They're stored in the `strikes` table and expire after a set time. Settings, all optional, in the root `.env`:

| Variable | Default | Meaning |
|---|---|---|
| `STRIKE_NO_SHOW_GRACE_MINUTES` | `60` | How long after an event ends, with no check-in, before a no-show strike is given |
| `STRIKE_LATE_CANCELLATION_HOURS` | `48` | Cancelling less than this many hours before the start gives a strike, for events without an event type. Events with one use its `cancellation_cutoff_hours`. Never for someone who is checked in |
| `STRIKE_EXPIRY_MONTHS` | `6` | Strikes expire this many months after they're given |
| `STRIKE_NO_SHOW_START` | unset | Only events ending at or after this time (e.g. `2026-12-01T00:00:00`) give no-show strikes. Unset means no-show strikes are off. Set it to when check-in goes live, since attendance wasn't recorded before that. |

## Analytics

Admins get numbers about past events and people from `/analytics/...` (`analytics_service.py`). Only events that are over count, and never cancelled ones or drafts. A no-show had a spot and didn't come. That's the same rule the strike job uses (`app/utilities/no_shows.py`), so removing someone's strike doesn't change the numbers. **Frontend:** the page for one event also needs `GET /events/{id}/roster` for the list of people and `GET /events/{id}/feedback` for the answers. Leave empty filters out of `GET /analytics/people`: an empty `city` or `gender` finds only the people who didn't give one.

Staff can download the lists as CSV files: `/analytics/events/export`, `/analytics/people/export` (same filters) and `/events/{id}/roster/export`. **Frontend:** download them as a blob, or Excel garbles accents. Text that Excel would run as a formula gets a `'` in front (`app/utilities/csv_response.py`), because people choose their own names.

## Using the API from the frontend

- **Times** have no timezone and are Toronto time. Events also accept times with a `Z` or an offset and convert them. Series don't: `10:00:00Z` as a `start_time` is 10:00 in Toronto.
- **Creating an event or series from an event type:** the form has to copy the type's settings and send them, above all `waiver_template_id`. Without it, nobody is asked to accept the waiver. The backend only fills in `notification_body`.
- **Registration questions:** `POST /registrations/` doesn't check that the event's form was answered. Send the answers to `POST /form_submissions/` too.
- **Pages that emails and QR codes link to:** `/confirm/<group id>`, `/check-in?event=<id>&token=<token>` and `/events/<id>`.

## Auth

Logins are handled by Firebase Auth (the dev project is `dmwtd-dev`). The frontend signs people in with the Firebase SDK (`frontend/src/firebase.ts`) and sends their Firebase ID token on every request as `Authorization: Bearer <token>`. The backend checks it in `backend/python/app/dependencies/auth.py` and only needs `FIREBASE_PROJECT_ID` in the root `.env` (no service-account key).

- Right after signing up with Firebase, the frontend calls `POST /auth/register` once to create the profile. People under 16 are rejected (a guardian registers them), and an email or phone number already on a profile gets a 409. `GET /users/me` returns the profile, including `role` (`attendee` or `admin`).
- `DELETE /users/me` deletes the caller's account and their children's profiles, and `DELETE /users/me/children/{id}` deletes one child (`account_deletion_service.py`). Upcoming registrations are cancelled without a strike, and the spots go to the next people. The row stays for analytics, but everything that isn't in `KEPT_COLUMNS` is cleared. Deleted people still count in totals and never show up in lists, so **a new query that lists people has to leave out rows with `deleted_at`**. **Frontend:** Firebase only deletes a login if the person signed in recently. Ask them to log in again first, then call `DELETE /users/me`, then `deleteUser()`. The "are you sure?" screen should say that feedback and signed waivers are kept.
- 401 means the token is missing or invalid. 403 means the account has no profile yet, or isn't allowed to do that.
- Browsing events and event types is public, except draft and scheduled events, which only admins can see. Anyone logged in can register themselves or their children for an event, cancel those registrations, and submit forms for them (feedback only for events that person attended, once per event). Everything else is admin-only.
- Nobody can make themselves an admin through the API. To make your local account one:
  `docker exec -it don-db psql -U postgres -d dmwtd -c "UPDATE users SET role='admin' WHERE email='you@example.com';"`
- To call protected routes from Swagger (`/docs`):
  1. Get an ID token (the API key is `REACT_APP_FIREBASE_API_KEY` from `frontend/.env`). The first time, `accounts:signUp` creates your test account; after that, use `accounts:signInWithPassword` with the same body.
     ```bash
     curl -s "https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=<API_KEY>" \
       -H "Content-Type: application/json" \
       -d '{"email": "you@example.com", "password": "...", "returnSecureToken": true}'
     ```
  2. Copy the `idToken` from the response (it lasts an hour) and paste it into **Authorize** in Swagger.
  3. The first time, call `POST /auth/register`, then make yourself an admin with the command above.
- Tests are logged in as a fake admin by default (`tests/functional/conftest.py`); `tests/functional/test_auth_routes.py` shows how to test as someone else.

## Version Control Guide

- Branch off `main` for all feature work. Use the format `your-name/short-description` (e.g. `pranav/readme-update`)
- Rebase onto `main` to integrate upstream changes (do not merge)
- Commits should be atomic and written in imperative tense (e.g. "Add volunteer registration endpoint")
