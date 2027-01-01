# Elara v2 build prompts

Before you start, put `ARCHITECTURE_V2.md` and `TEST_CASES.md` in the repo root and create a branch:

```
git checkout -b v2-voice
```

Run one prompt per Claude Code session. Check the "done when" list before moving on, then commit with `git add .`

Time boxes: 2 h, 2.5 h, 2.5 h, 2.5 h, about 9.5 hours in total. If you run short, cut the experiments first, then the visual polish. Never cut the tests, the staff inbox or the offline switch.

---

## Milestone 1: clinics

```
Read ARCHITECTURE_V2.md fully, then backend/app/data/provider_data.py,
backend/app/core/limiter.py and backend/app/main.py. Build milestone 1 from
section 10. Do not touch v1 chat code.

Build:
1. backend/app/clinics/config.py: Pydantic models and validation from section 5.
2. backend/app/clinics/registry.py: reads backend/clinics/*.json and
   {DATA_DIR}/clinics/*.json. New files are picked up without a restart. A bad
   file is skipped and logged with its reason.
3. backend/app/clinics/store.py: ClinicStore, one SQLite file per clinic, with
   the tables and both unique indexes from section 6. Only this module may
   build a database path.
4. backend/app/clinics/schedule.py: the ScheduleSource interface from section
   14 and its SQLite implementation. It computes open slots from config minus booked
   appointments. Respect hours, closed_dates, min_notice_hours, max_days_ahead
   and the clinic's timezone.
5. backend/app/lines/: platform.db, Line model, GET /clinics, POST /lines,
   POST /lines/{id}/end, with the limits in section 9.
   Issue and check visitor_id as section 9 describes. Build the clinic brief
   that POST /lines returns from public config only.
6. Three clinic files: hudson-ortho (move over Dr. Chen, Dr. Rivera and
   Dr. Patel from v1, adults only), clearview-derm (Dr. Wilson plus one more doctor),
   park-family (two doctors). Use 555-01xx phone numbers.
7. backend/seed/<clinic_id>.json with 3 synthetic patients per clinic: one
   visited, one booked but never visited, one with a past visit and an upcoming
   one. Add one pending review per clinic. Store dates as day offsets.
8. Deletion of visitor data older than 24 hours.
9. DATA_DIR setting (default ./data, /data on Fly), .env.example, .gitignore,
   and the [[mounts]] block in fly.toml.

Facts about this repo that matter here:
- Every route goes under settings.api_v1_prefix and needs its own slowapi
  decorator. SlowAPIMiddleware skips included routers, and
  tests/test_abuse_protection.py checks for the decorator. Read the comment in
  limiter.py.
- In .gitignore and .dockerignore write /data/ with the leading slash (relative
  to backend/). A plain data/ would also ignore backend/app/data, which is code.
- Dr. Patel's v1 slots start at 08:30 AM, so Hudson must open by 08:30.
  v1 times look like "08:30 AM". The clinic files use 24-hour "08:30".
- The Docker image runs Python 3.11. Do not use sqlite3 features added in 3.12.
- I develop on Windows. Use pathlib, and close every SQLite connection, because
  Windows cannot delete an open file.
- Tests must use a temporary DATA_DIR, never the real one. Extend conftest.py.

Use the standard library sqlite3. The only new dependency allowed is tzdata,
pinned in requirements.txt, because Windows has no timezone database for
zoneinfo.

Tests in backend/tests/v2/: every test in the "Clinics and config" group of
TEST_CASES.md. Write the clinic suite from section 15 so that it is
parametrized over every clinic file. Add a test that copies a fourth clinic file into DATA_DIR while
the app is running and then opens a line to it.

Run the whole suite. The 171 v1 tests must still pass. Show me the output, then
list anything in ARCHITECTURE_V2.md that turned out to be wrong.
```

**Done when**
- `GET /clinics` lists 3 clinics
- Copying a JSON file into `data/clinics/` makes it 4 with no restart
- `data/clinics/` holds one `.db` per clinic
- No slot is offered on a closed date

---

## Milestone 2: tools and tests

```
Read ARCHITECTURE_V2.md sections 3, 4, 7, 8, 13, 14 and 15 and TEST_CASES.md, then
backend/app/clinics/ and backend/app/lines/ from milestone 1, and
backend/app/services/intake_service.py. Build milestone 2.

Build:
1. backend/app/agent/tools.py: the 9 tools in section 7. Each takes
   (store, line, args). None accepts a clinic id. get_patient_details always
   returns code_required for now.
2. backend/app/agent/safety.py: emergency phrases, whole-phrase matching.
3. Extend date of birth parsing to spoken forms: "march fourth nineteen
   ninety", "3 4 90", "oh three oh four nineteen ninety". Keep every existing
   intake test passing. A two-digit year must never give a future date.
4. backend/app/agent/webhook.py: POST /lines/webhook. Check the secret, accept
   both tool-call shapes in section 8, resolve the line, run the tools, and
   return {"results": [{"name", "toolCallId", "result"}]} with result as a JSON
   string. On end-of-call-report, close the line and store the outcome only.
5. Events: one row per tool call with status and milliseconds, no patient data
   beyond initials. GET /lines/{id}/events as SSE, replaying old events first.
6. backend/app/agent/prompt.py: the system prompt with {{clinic_name}},
   {{greeting}}, {{clinic_brief}} and {{today}}. Short spoken sentences. One
   question at a time. Read back name, date of birth, doctor, date and time
   before confirm. Decline anything outside the clinic's scope in one sentence.
   Never say why a lookup failed. For a review, say the front desk will call
   back at the number given. Never say it is booked, never promise a text.
7. backend/scripts/text_call.py: talk to the agent in the terminal, using the
   same prompt, the same tools and Gemini function calling. Flags: --clinic,
   --scenario <id>, --all, --runs <n>, --model <name>. Write results as JSON:
   passes, runs, time to reply, commit, date.
8. backend/app/reviews/: the reviews flow and the two review routes. No tool
   may approve a review.
9. FaultySchedule and POST /clinics/{id}/faults, per visitor and per clinic.
   Timeouts and retries as in the section 14 table.
10. Extend the clinic suite with review triggers and calendar failure. Add
   .github/workflows/tests.yml to run all offline tests on every push.

Tests: every case marked "unit" in TEST_CASES.md except the "Security code"
group, which belongs to extra A. One test each, named after
its id. These call the tools and webhook directly and use no network. Put the
cases marked "agent" (same exception) in backend/tests/scenarios.json for text_call.py. Judge
them by the tool calls made and the database state, not by exact wording.

Write the isolation, review and failure tests first. Include one that checks, by reading function
signatures, that no tool except switch_line accepts a clinic argument, and one
that searches every event summary for the test patients' names, dates of birth
and phone numbers.

Run everything. Then run text_call.py --all if GEMINI_API_KEY is set and give me
a pass/fail table. If an agent case fails, fix the prompt or tool wording. Do
not loosen the test.
```

**Done when**
- All unit cases pass offline, for every clinic file
- A 17-year-old at Hudson creates a review and no appointment
- With the calendar offline, no slot is offered and Clearview still books
- You can book in the terminal: `python scripts/text_call.py --clinic hudson-ortho`
- Agent cases pass, or you have a short list of the ones that do not

---

## Milestone 3: voice

Do these in the VAPI dashboard first:

1. Create a custom credential: Bearer Token type, header name `X-Vapi-Secret`, Bearer prefix off, value = your `VAPI_WEBHOOK_SECRET`. Copy its id.
2. Create a public key limited to `http://localhost:3000` and your Vercel URL, with transient assistants off. Add the assistant to its allowed list once the script has created it.
3. Make sure auto-reload is off.

VAPI has to reach your webhook, so either deploy the backend or run a tunnel.

```
Read ARCHITECTURE_V2.md sections 3, 8 and 9, backend/app/agent/, and
frontend/lib/api.ts. Build milestone 3.

Build:
1. backend/scripts/sync_assistant.py: create or update the one saved VAPI
   assistant from prompt.py and the tool schemas, with the settings in section 8.
   Read VAPI_ASSISTANT_ID and VAPI_CREDENTIAL_ID from the environment. Set the
   server only on the assistant, not on each tool. Print the assistant id and
   never print a secret.
2. frontend: npm install @vapi-ai/web. Read the SDK's own type definitions
   before writing calls to it.
3. frontend/lib/line.ts: a state machine: idle, ringing, live, switching,
   ended, error. It opens the line, starts the call with metadata.line_id and
   variableValues, listens to SSE and handles switching as section 8 describes.
   Always start a new call on a switch. Never reuse the old one.
4. frontend/app/page.tsx: clinic cards, call button, hang up, mute, live
   captions, call timer. Plain styling for now. Move the v1 chat to /chat.
5. Handle: microphone denied, line limit reached, VAPI error, tab closed during
   a call (navigator.sendBeacon to /lines/{id}/end), backend waking from sleep.

6. On end-of-call-report, store turn latency from artifact.performanceMetrics,
   call length and cost in call_metrics if they are present. If a field is
   missing, store null. Never estimate one.

Env: NEXT_PUBLIC_VAPI_PUBLIC_KEY and NEXT_PUBLIC_VAPI_ASSISTANT_ID.

Log the key names, never the values, of the first tool-calls payload so we can
confirm where line_id arrives. Remove that log once confirmed.

Run lint, build and all backend tests. Then give me a manual checklist that uses
at most 5 calls.
```

**Done when**
- You book at Hudson by voice, say "switch me to Clearview", and Clearview finds no record of you
- The row is in `hudson-ortho.db` and `clearview-derm.db` has nothing new
- In the browser's network tab, VAPI's call response does not contain your webhook secret
- You have the real cost per minute from the VAPI dashboard

---

## Milestone 4: polish and deploy

```
Read ARCHITECTURE_V2.md sections 1, 4, 8, 13, 14 and 15, and the current frontend. Build
milestone 4. The audience is an engineer or hiring manager at a healthcare voice
AI startup who gives this 60 seconds.

Build:
1. Layout: clinics on the left, the call in the middle, "Behind the scenes" on
   the right. On a phone the panel goes under the call.
2. Behind the scenes, from the SSE events:
   - the clinic on the line and the one database file it can open
   - each tool call as it happens: name, status, milliseconds
   - refusals in their own style, with the rule that caused them, for example
     "get_patient_details refused: security code required"
   - on a switch, a visible break: "New line. Previous context discarded."
   Follow the wording rule in section 4: never imply Clinic 2 knows about
   Clinic 1's patients.
3. A "Try this" strip with 5 lines to say: book a visit, switch clinic and ask
   about that visit, ask for a patient's details, book for a 17-year-old at
   Hudson, say you have chest pain.
4. Staff inbox: a tab per clinic with pending requests. Each shows the reason in
   plain words, the requested time and the callback number, with Approve and
   Decline. After approval the booking appears in the panel. If the slot has
   gone, say so. Point to the inbox when a call that created a request ends.
5. A "Calendar offline" switch on each clinic card, labelled as a simulated
   outage, with a visible state while it is on.
6. A numbers strip from GET /metrics with sample size, date and commit. Show
   "not measured yet" for anything missing. Never put in a placeholder number.
7. A demo patient card with a name and date of birth to read out, and a note
   that all data is synthetic and visitor bookings are deleted after 24 hours.
8. Empty, loading and error states. Keyboard access. Reduced motion support.
9. Remove the @font-face in globals.css that loads a font from
   kyronmedical.com. next/font already provides Inter.
10. README: what it is, the diagram, how to add a clinic, how to run the tests.
   Claim only what is built. Say plainly that there is no EHR integration yet
   and that the outage is simulated. Link docs/EXPERIMENTS.md.
11. docs/EXPERIMENTS.md with the three experiments from section 15. Run the two
   text ones if GEMINI_API_KEY is set. Leave the cold start one for me with the
   exact commands.

Visual direction: calm and clinical, one accent color, real type hierarchy, no
gradients. The panel should look like a tool an engineer would trust.

Then give me the exact Fly and Vercel commands, including creating the volume in
ewr and the secrets to set. Do not run them.
```

**Done when**
- You trigger a review by voice, hang up, approve it, and the booking appears
- Every number on the screen can be traced to a run
- Someone who has never seen it can book and switch clinics with no help from you
- The live URL works from a phone
- A restart (`fly machine restart`) keeps the bookings

---

## Extra A: security code (later)

```
Read ARCHITECTURE_V2.md section 4 and the "Security code" group in TEST_CASES.md.
Add the 6-digit code for patients with visited = 1. Store an HMAC of the code,
compare in constant time, lock after 3 failures for 15 minutes, and keep the
count in the clinic's database. Have the agent read the digits back before it
tries them. Accept "four oh two", "double seven" and digit pairs. On success
return only the last visit date, doctor and note. A patient who has never
visited gets the same refusal with or without a code. Show the code for one
seed patient on the demo card.
```

## Extra B: add-a-clinic form (later)

```
Read ARCHITECTURE_V2.md section 5. Add POST /clinics using the same validation,
limited to 3 per hour per client and 20 clinics in total. Added clinics are
deleted after 24 hours together with their database. Never overwrite an existing
id. Build a form prefilled with Little Oaks Pediatrics, a JSON tab, and errors
shown next to the field that caused them. After saving, the clinic card appears
and can be called at once.
```

## Extra C: orb (later)

```
Add an orb to the call screen, drawn on canvas with no new dependency. Drive it
from the VAPI SDK's volume-level (agent) and local-volume-level (caller) events,
smoothed. Give listening, thinking, speaking and ringing their own motion. Keep
it still under prefers-reduced-motion.
```
