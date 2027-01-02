# Elara v2 architecture

Elara v2 is a browser voice agent that answers for several clinics. Each clinic is one JSON file plus one SQLite file. Adding a clinic means adding a JSON file: no code change and no new VAPI assistant.

Status: design, against `main` @ `2f5eccd`, corrected after milestones 1 to 3 were built on `v2-voice`. All patients are synthetic. Clinic and doctor names are fictional.

## 1. What the demo has to prove

1. A caller rings Clinic 1 and books a visit by voice.
2. They say "switch me to Clinic 2". A new line opens. Clinic 2 has no record of them.
3. A clinic that did not exist a minute ago is added, and the agent can book for it and refer callers to it.
4. A panel beside the call shows which clinic is on the line, which tools ran, and what was refused.

5. A risky request goes to a person. The agent files it, says the front desk will call back, and staff approve it after the call.
6. When a clinic's calendar is offline, the agent says so and takes a callback request. It never makes up a slot. Other clinics keep working.

The voice is a pipe: text in, text out. The hard part is everything behind it. The demo answers three problems that companies deploying these agents face:

| Problem | What Elara shows |
|---|---|
| Every clinic has different rules, and they live in people's heads | One validated JSON file per clinic, live without a deploy |
| Fixing one clinic can break another | One rule suite that runs against every clinic file on every change (section 15) |
| Mistakes are expensive: wrong patient, double booking, leaked details | Server-side checks, read-back, staff review and safe failure |

This list is our reading of public job posts, not something a company told us. Present it that way in outreach.

## 2. v1 and v2

| | v1 (today) | v2 |
|---|---|---|
| Entry | Web chat, then Elara phones you | Call in the browser |
| Clinics | One, hardcoded in `practice_data.py` | N, one JSON file each |
| Doctors and slots | Hardcoded in `provider_data.py` | Computed from the clinic's JSON |
| Storage | Python dicts, lost on restart | SQLite on a Fly volume, one file per clinic |
| Who picks the clinic | n/a | The server, when the line opens |
| Booking by voice | Books as soon as a slot is picked | Prepare, read back, confirm |
| Risky requests | Agent decides | Staff review after the call |
| Calendar failure | Not handled | Says so, takes a callback request |
| Visibility | Access log | Event per tool call, shown live |

```
Browser (Next.js on Vercel)
  |  1. POST /lines {clinic_id, caller?}  -> line_id + call variables
  |  2. vapi.start(assistantId, {variableValues: {...variables, line_id}})
  |  5. GET /lines/{line_id}/events (SSE) -> side panel, line switching
  |
  +--audio--> VAPI (speech to text, model, text to speech)
                |  3. tool-calls webhook, X-Vapi-Secret
                v
          FastAPI on Fly (1 machine)
            line_id -> clinic_id        <- the server decides, never the model
            tools(clinic, args)         <- clinic is bound before args are read
                |
                |  4. opens exactly one clinic file
                v
          /data/clinics/hudson-ortho.db
          /data/clinics/clearview-derm.db      one file per clinic
          /data/clinics/park-family.db
          /data/platform.db                    lines + events, no patient data
```

## 3. Rules the code must never break

1. **No tool takes a clinic argument for data access.** The clinic comes from the line. `switch_line` takes a clinic name, and all it can do is ask for a new line.
2. **One line opens one clinic file.** Tools receive a `ClinicStore` that is already open. They never build a path.
3. **Switching clinics starts a new call.** If the same call continued, the model would still hold what the caller told Clinic 1 and could repeat it at Clinic 2. A new call has an empty context. This is why switching is a hang-up and a redial, not a prompt change.
4. **Nothing is written without a read-back.** `prepare_*` returns the text to read out and a `draft_id`. `confirm` writes. The server rejects a `confirm` that arrives in the same webhook batch as its `prepare_*`. That is all it can check: a model could still call `confirm` in its next tool round without saying anything. The prompt forbids it, and the scenario suite fails any run with no caller turn between the two.
5. **No match and wrong details get the same answer.** The agent never says "the date of birth is wrong", because that confirms the patient exists. One deliberate exception: `prepare_booking` answers `already_booked` when the name and date of birth match a patient who already has a visit with that doctor, which tells the caller that person is a patient. It is limited as section 4 describes.
6. **The agent only confirms what a tool returned.**
7. **The agent cannot approve anything.** No tool approves a review. Only the staff inbox does.
8. **A pending review is not a booking.** The agent says "the front desk will review this and call you back at the number you gave". It never says "you're booked", and never promises a text or email, because we send neither.
9. **If the calendar cannot be read, no slot is offered.**
10. **No names, dates of birth, phone numbers, codes or transcripts in logs or events.** Events carry initials at most.
11. **Only the latest unconfirmed draft can be written.** `find_slots` deletes the line's unconfirmed drafts, and a new draft from `prepare_booking` or `prepare_change` deletes the older ones, so `confirm` on an old one answers `expired` and writes nothing. Confirmed drafts keep their result, so a repeated `confirm` gives the same answer. This cannot catch a caller who changes their mind when the model calls no tool.

## 4. Privacy policy at the desk

| Caller asks for | Patient has booked, never visited | Patient has visited |
|---|---|---|
| Upcoming visit time and doctor | Name + date of birth must match | Name + date of birth must match |
| Any other patient detail | Refused: there is no record to share | Security code required |
| "Is my friend booked with you?" | Refused, neither confirmed nor denied | Refused, neither confirmed nor denied |

- The security code is 6 digits. It is issued to patients who have visited, and they can share it with family. It is never created or read out during a booking call.
- 3 wrong codes lock that patient's details for 15 minutes. The count is stored, so hanging up does not reset it.
- Until the code ships (section 10), `get_patient_details` always returns `code_required`. The core build is safe without it.
- Booking a new visit for a relative or friend is always allowed (`patient: someone_else`). The rows above cover only telling a caller about another person's existing visits or records.
- A lookup with no readable date of birth, or no name where caller ID is not used, answers `invalid` before anything is searched. It is the same answer whether or not the patient exists, and does not count as a failed lookup. A locked line still answers `locked`.
- 5 failed name and date of birth lookups on one line disable lookups for that line.
- `already_booked` confirms a patient exists, so each one counts toward those 5. A line that has reached 5 takes no new booking from anyone, so the refusal reveals nothing.

**What the panel can and cannot say.** Clinic 2 never learns that a caller is known at Clinic 1. Its code opens one file and finds nothing. So the panel says `searched clearview-derm only: no match`. It must not say "belongs to another clinic", because knowing that would mean the isolation is broken.

## 5. Clinic config

Seed files live in `backend/clinics/<id>.json`. Files added later live in `/data/clinics/<id>.json`. Both directories are read when needed, so a new file is live without a restart.

```json
{
  "id": "little-oaks-pediatrics",
  "name": "Little Oaks Pediatrics",
  "summary": "Checkups and sick visits for children up to 17",
  "timezone": "America/New_York",
  "address": "120 Example Street, Brooklyn, NY",
  "phone": "(212) 555-0144",
  "greeting": "Thanks for calling Little Oaks Pediatrics. How can I help?",
  "hours": {
    "mon": ["09:00", "17:00"],
    "tue": ["09:00", "17:00"],
    "wed": ["09:00", "17:00"],
    "thu": ["09:00", "17:00"],
    "fri": ["09:00", "15:00"]
  },
  "closed_dates": ["2027-01-01", "2027-01-18"],
  "booking": {
    "min_notice_hours": 2,
    "max_days_ahead": 45,
    "patient_age": {"min": 0, "max": 17}
  },
  "review": {
    "age_margin_years": 1,
    "short_notice": true
  },
  "doctors": [
    {
      "id": "okafor",
      "name": "Dr. Ada Okafor",
      "specialty": "Pediatrics",
      "treats": ["checkup", "fever", "cough", "rash", "ear pain", "vaccines"],
      "days": ["mon", "tue", "thu"],
      "times": ["09:00", "09:30", "10:00", "14:00", "14:30"],
      "visit_minutes": 30,
      "accepts_new_patients": true
    }
  ],
  "faq": [
    {"q": "parking", "a": "Street parking only."},
    {"q": "what to bring", "a": "Insurance card and vaccine record."}
  ],
  "handoff": "Please call the front desk during opening hours."
}
```

Validation is Pydantic with `extra="forbid"`. Reject the file, with a readable reason, if:

- `id` is not `^[a-z0-9-]{3,40}$` or does not match the file name (this also blocks path traversal)
- the timezone is unknown
- a doctor works on a day the clinic is closed, or a visit starts before opening or runs past closing
- doctor ids repeat, or a doctor's times overlap given `visit_minutes`
- `treats` is empty
- any text field is over 300 characters, or the finished clinic brief is over 2,000

A bad file is skipped and logged. It never takes the other clinics down. `{%`, `%}` and `}}` are rejected along with `{{`.

A doctor with `accepts_new_patients: false` is not offered by phone to anyone, and the caller is left to the front desk. Offering such a doctor to existing patients only would reveal who is a patient.

Config text reaches the prompt, so treat it as untrusted: length limits, no template braces (`{{`), and tools that enforce the rules whatever the prompt says.

## 6. Storage

Python's built-in `sqlite3`, WAL mode, `foreign_keys=ON`, short transactions. No ORM.

`/data/clinics/<clinic_id>.db`

| Table | Columns |
|---|---|
| `patients` | id, first_name, last_name, dob, phone, visited (0/1), last_visit_note, code_hash, code_failures, locked_until, is_seed, created_at |
| `appointments` | id, patient_id, doctor_id, start_at, reason, status (`booked`, `cancelled`, `done`), is_seed, created_at |
| `drafts` | id, line_id, action, payload_json, batch_id, review_reason, expires_at |
| `reviews` | id, line_id, visitor_id, kind (`booking`, `callback`), reason_code, payload_json, callback_phone, status (`pending`, `approved`, `declined`), decided_at, is_seed, created_at |

```sql
CREATE UNIQUE INDEX one_booking_per_slot
  ON appointments(doctor_id, start_at) WHERE status = 'booked';
CREATE UNIQUE INDEX one_upcoming_per_doctor
  ON appointments(patient_id, doctor_id) WHERE status = 'booked';
```

The first index prevents two callers taking one slot. The second fixes a v1 bug where changing your mind from slot 1 to slot 2 booked both. Mark past visits `done` before checking the second index.

`/data/platform.db`

| Table | Columns |
|---|---|
| `lines` | id, clinic_id, status, vapi_call_id, visitor_id, verified_patient_id, failed_lookups, client_key, started_at, ended_at, outcome, caller_first_name, caller_last_name, caller_phone |
| `faults` | visitor_id, clinic_id, kind, created_at |
| `call_metrics` | line_id, turns, seconds, cost, p50 and p95 for the turn, model, voice, transcriber and endpointing latency, turn latency average, user and assistant interruption counts |
| `events` | id, line_id, clinic_id, kind, tool, status, summary, ms, created_at |

`line_id` is a `secrets.token_urlsafe(24)`. Slots are not stored: they are computed from the config minus booked appointments.

**Outcome.** The first value wins, with one exception. The page calls `/lines/{id}/end` after every call, so `browser_hangup` is only a placeholder: VAPI's `endedReason` replaces it in either order. A report without a usable reason does not. `switched` is never replaced.

Columns added after `platform.db` first existed are added when it is opened. Old rows keep their values and read null in the new ones. `scripts/last_calls.py` prints the last 5 lines with their outcome, length, cost, cost per minute and latencies.

When a line ends, its drafts are deleted and `verified_patient_id` is cleared. Bookings and reviews stay.

Visitor data (`is_seed = 0`) older than 24 hours is deleted at startup and when a line opens. Seed patients use dates relative to today so the demo never goes stale.

## 7. Tools

Every tool runs as `tool(store: ClinicStore, line: Line, args)`. The result always has `status` and `say`, a short sentence the agent can speak.

| Tool | Arguments | Result statuses |
|---|---|---|
| `find_slots` | reason, day?, part_of_day?, doctor? | `ok` (max 3 slots), `review_only`, `none`, `invalid`, `which_visit`, `not_treated_here`, `calendar_unavailable`, `emergency` |
| `prepare_booking` | slot_id, patient (`caller` or `someone_else`), first_name?, last_name?, dob, phone?, reason | `read_back` + draft_id (with `needs_review` true or false), `slot_taken`, `invalid`, `age_not_accepted`, `already_booked`, `calendar_unavailable`, `emergency` |
| `find_my_appointment` | patient, first_name?, last_name?, dob | `ok`, `invalid`, `no_match`, `locked`, `calendar_unavailable` |
| `prepare_change` | action (`reschedule` or `cancel`), slot_id?, doctor? | `read_back` + draft_id, `not_verified`, `slot_taken`, `which_visit`, `invalid`, `calendar_unavailable` |
| `confirm` | draft_id | `done`, `sent_for_review`, `expired`, `too_soon`, `slot_taken`, `already_booked`, `calendar_unavailable` |
| `get_patient_details` | first_name, last_name, dob, code? | `code_required`, `no_match`, `ok` (after extra A) |
| `request_callback` | first_name?, phone?, reason, topic? | `sent_for_review`, `invalid`, `emergency` |
| `suggest_clinic` | need | `ok` (public name and summary only), `none` |
| `switch_line` | clinic_name | `switching`, `unknown_clinic`, `already_here` |

- **Moving a visit needs no reason.** With `reason` and `doctor` empty, `find_slots` uses the doctor of the verified patient's upcoming visit (`which_visit` if there are several). With no verified patient it answers `invalid` and asks what the visit is for, never `not_treated_here`. After verification, a reason with no medical content ("my appointment", "reschedule") counts as empty.
- If the requested day has no matching opening, `find_slots` returns the nearest other openings with `requested_day_full`, keeping the part of day if any opening has it.
- `prepare_change` needs a successful `find_my_appointment` on the same line. With two upcoming visits, `doctor` says which one; without it the answer is `which_visit`.
- The `prepare_booking` read-back spells a spoken first and last name letter by letter and gives a spoken phone number in groups of single digits. A name or number from caller ID is not spelled or read in full. Neither goes into events or logs. A number with fewer than 10 digits is `invalid`, and the answer says how many were heard. The server cannot tell if the model invented a digit: only the read-back and the caller can.
- The agent collects spoken details one per turn (first name, last name with spelling, date of birth, phone), asks for any one at most twice and then offers a callback, lets spelled letters override the word it heard, and on a correction asks only for the wrong detail.
- `confirm` can answer `already_booked` when two lines prepared drafts for the same patient and doctor before either was confirmed.
- `find_slots` and `prepare_booking` scan `reason` for emergency wording (chest pain or pressure, breathing trouble, stroke signs, heavy bleeding, self-harm), and so does `request_callback`. The patterns are in `agent/safety.py`; they match whole words and leave ordinary complaints alone. A list can't cover every wording, so the prompt also tells the agent to say 911 or 988 itself. On a hit they return `emergency` with 911 or 988 wording and book nothing. v1 answers "chest pain" with the office phone number.
- `suggest_clinic` reads the public part of each config. It never opens a clinic database.
- A reschedule moves the row in one transaction, so a failure keeps the old visit.
- Dates of birth arrive as spoken words. v1's `normalize_dob` handles "March 4th 1990" but returns nothing for "march fourth nineteen ninety" or "3 4 90". Extend it.
- Names: trim, case-fold and strip accents, then compare exactly. If there is no match, the agent asks the caller to spell the last name, once. No fuzzy matching: "Smyth" must not open Smith's record.

**What is loaded once and what is fetched live**

| Loaded into the call when the line opens | Fetched by a tool every time |
|---|---|
| Name, address, hours, doctors and what they treat, FAQ, handoff text | Open slots, patient records, appointments, writes |

"Where do I park?" needs no tool call. The brief is built from the clinic's public config, holds no patient data, and disappears with the call. A switch opens a new call with the new clinic's brief. Keep it short: the model reads all of it on every turn, so a longer brief means slower replies.

**Caller ID (simulated).** Names, spelling and numbers were unreliable on real calls. The page has a "Calling as" box (first name, last name, phone) that stands in for what a phone line would know. It is kept in page state, sent with `POST /lines` (again on a switch), cleaned like tool arguments, and stored on the line only. It is erased when the line ends, or after 10 minutes if the line was never closed, and never logged or put in events, not even as initials. The model is given the first name and nothing else.

- `patient: caller` uses the caller ID name and ignores any name the model sends. `someone_else` needs spoken names. With no caller ID, both use spoken names.
- The phone is the caller ID number unless the caller gives a full 10-digit one. A shorter spoken number is dropped, and the read-back says which number will be used.
- `request_callback` defaults to the caller ID name and phone.
- The date of birth is always asked. **Caller ID proves nothing:** it is typed into the page. A lookup still needs an exact name and date of birth, which is the same bar as before.

## 8. Voice layer (VAPI)

**One saved assistant for all clinics.** `scripts/sync_assistant.py` creates or updates it through VAPI's API. The prompt and first message use variables filled at call start: `{{clinic_name}}`, `{{greeting}}`, `{{clinic_brief}}`, `{{today}}`, `{{caller_first_name}}`. `POST /lines` returns those values.

**Assistant settings**

| Setting | Value | Why |
|---|---|---|
| `maxDurationSeconds` | 240 | Protects the credit; one detail per turn needs more time |
| `transcriber` | `assembly-ai` (default): `assemblyai-stt-3-7-realtime-agent`, `mode` `balanced` (`minEndOfTurnSilenceWhenConfident` 128, `maxTurnSilence` 1280), `vadAssistedEndpointingEnabled` false, `keytermsPrompt`, no `language` | AssemblyAI's [Vapi guide](https://www.assemblyai.com/docs/voice-agents/vapi). Names and digits were misheard on real calls |
| `--transcriber deepgram` | `nova-3`, `en`, `endpointing` 300, `numerals`, same terms in `keyterm` | To compare the two on real calls |
| `startSpeakingPlan` with AssemblyAI | `waitSeconds` 0.4, no `smartEndpointingPlan` or `customEndpointingRules` | Either plan would replace or be ignored by AssemblyAI's end-of-turn signal |
| `startSpeakingPlan` with Deepgram | `waitSeconds` 0.6, LiveKit smart endpointing, and two rules on the assistant's last message, first match wins: 0.8 seconds after a read-back, then 2 seconds after a question asking for a name, spelling, date of birth or phone number. Both are RE2, which has no lookahead | Callers pause while spelling or reading digits |
| `serverMessages` | `tool-calls`, `end-of-call-report` | Same as v1 |
| built-in tool | `{"type": "endCall"}` | The agent hangs up after a goodbye |
| `server.credentialId` | VAPI custom credential sending `X-Vapi-Secret` | Keeps the secret out of the assistant JSON |
| recording | off | No need to keep audio |
| model | `gemini-3.1-flash-lite` to start | Cheap. Move to `gemini-3.8-flash` if the scenario suite fails on it |

**Turn-taking with AssemblyAI.** A turn ends after 128 ms of silence when the words read as complete, and after 1280 ms in any case. There is no longer an extra wait after a question for a name or number. If real calls cut callers off while they spell or read digits, raise `maxTurnSilence` (the guide suggests 2000 to 3000 for collecting such details).

**Model and fallback.** `@vapi-ai/web` 3.1.1 does not list the 3.7 agent model. If VAPI answers 400 about the speech model, the script retries once with `universal-3-6-pro`, and it prints the model that was saved. The types have no automatic-fallback field, so none is sent; the guide says VAPI enables `autoFallback` when there is no `fallbackPlan`.

**Keyterms.** At most 100, deduplicated, in this order: clinic names, doctor names, seed patient names, specialties, treated words. They are read when the script runs, so run it again after adding a clinic. The field names were checked against the types in `@vapi-ai/web` 3.1.1; VAPI rejected the first version's regex (it needs RE2); it has not yet accepted the current request.

**Hanging up.** When the caller says goodbye, or no to "anything else?", the agent says one short goodbye and calls `endCall` in the same turn. The prompt forbids it while a read-back is waiting, during a clinic switch, and after an emergency unless the caller says goodbye. Nothing on the server enforces those three. VAPI ends the call itself and the page shows "Call ended"; if the call also reaches our webhook it answers `ok`, not an unknown-tool error.

**Dead tunnel.** Before sending anything, `sync_assistant.py` gets `{PUBLIC_BACKEND_BASE_URL}/api/v1/health` (10 second timeout). Unless the answer is 200 with status `ok`, it prints the address and "backend not reachable, nothing was sent" and exits non-zero. `--dry-run` skips the check.

**Webhook parsing.** VAPI documents each tool call as `{"id", "type", "function": {"name", "arguments"}}`, where `arguments` can be an object or a JSON string. v1 reads `tool_call["name"]` and `tool_call["parameters"]`, which finds nothing in that shape and still returns 200. The v2 parser accepts both shapes and returns an error result for an unknown tool.

**Finding the line.** The browser sends `line_id` inside `variableValues`, because the restricted public key allows no other assistant override (VAPI answers 403). The prompt and first message never use it. Read it from the first of these that has it: `call.assistantOverrides.variableValues`, `call.artifact.variableValues`, `message.artifact.variableValues`, `call.assistantOverrides.metadata`, `call.metadata`. If it is missing, unknown or ended, every tool returns `line_closed`. **This location is unconfirmed:** VAPI's documented tool-call examples show no metadata, `variableValues` or `assistantOverrides` at all. Check it against the first real payload (the server logs the key names once).

**Public key.** In the VAPI dashboard, limit the public key to this assistant and to the site's origins, and turn transient assistants off. Someone determined can still spend credit with it, so keep auto-reload off: the prepaid balance is the hard cap. A signed JWT per call is the next step.

**Switching lines**

```
caller: "switch me to Clearview"
  agent calls switch_line("Clearview")
    server: ends this line, writes event {kind: "switch", to: "clearview-derm"}
    agent says "One moment, connecting you to Clearview Dermatology."
  browser gets the event, waits for the agent to finish (4 s at most)
    vapi.stop() -> ring tone -> POST /lines {clearview-derm} -> vapi.start()
```

## 9. HTTP surface and limits

| Route | Purpose | Limit |
|---|---|---|
| `GET /clinics` | Public list: id, name, summary, specialties | 60/min |
| `POST /lines` | Open a line, return line_id and variables | 12/hour per client, 60/day in total |
| `GET /lines/{id}/events` | SSE, replays then follows | exempt, 1 open stream per line |
| `GET /clinics/{id}/reviews` | Staff inbox: seed reviews plus this visitor's own | 60/min |
| `POST /clinics/{id}/reviews/{review_id}` | Approve or decline | 30/min |
| `POST /clinics/{id}/faults` | Turn `calendar_offline` on or off for this visitor | 30/min |
| `GET /metrics` | Latest measured numbers (section 15) | 60/min |
| `POST /lines/{id}/end` | Browser hung up | 60/min |
| `POST /lines/webhook` | VAPI tools and end of call | exempt, needs `X-Vapi-Secret` |

`visitor_id` is a random token the server issues on the first visit. The browser keeps it in `sessionStorage` and sends it as `X-Visitor-Id`. It stops visitors from seeing each other's reviews and from breaking each other's calendars.

All routes sit under the existing `/api/v1` prefix.

New code goes in `backend/app/clinics/`, `backend/app/lines/` and `backend/app/agent/`. v1 chat moves to `/chat` in the frontend and is otherwise left alone, so its 171 tests keep passing.

**Fly.** SQLite needs a volume or every restart wipes the bookings: `fly volumes create elara_data --region ewr --size 1`, plus

```toml
[[mounts]]
  source = "elara_data"
  destination = "/data"
```

**Cold starts.** Fly stops an idle machine, and waking it adds seconds to the first request. While you are doing outreach, set `min_machines_running = 1`. An uptime monitor helps but is not a guarantee: a ping every 12 hours does nothing, and even one every 5 minutes can land after the machine has stopped.

A volume attaches to one machine, so keep one machine. Fly does not replicate volumes. For synthetic demo data that is fine.

## 10. Build order

| Milestone | Ships | Hours |
|---|---|---|
| 1. Clinics | Config schema, loader, per-clinic SQLite, schedule interface, slots, 3 clinics, `POST /lines` | 2 |
| 2. Tools and tests | 9 tools, staff review, calendar failure, webhook, scenario suite, text harness | 2.5 |
| 3. Voice | Saved assistant, browser call, line switching, call metrics | 2.5 |
| 4. Polish | Call screen, panel, staff inbox, offline switch, numbers, deploy | 2.5 |

Total: about 9.5 hours.

Later, in this order:

- **A. Security code** for patients who have visited
- **B. Add-a-clinic form** with live validation errors
- **C. Orb** driven by the SDK's `volume-level` event
- **D. FHIR adapter**: a second `ScheduleSource` (section 14), for a clinic whose schedule lives in a FHIR sandbox

Until B ships, a clinic is added by JSON file. Do not call this an EHR integration until D ships.

## 11. Cost

VAPI charges $0.05 a minute plus speech and model costs. Published estimates put a typical total at about $0.08 to $0.13 a minute, so $6 to $7 buys roughly 50 to 85 minutes. Check the real figure on the first call in the VAPI dashboard. Unit tests cost nothing, and the text harness uses only Gemini tokens. Keep voice minutes for milestone 3 checks and the demo.

## 12. Known limits

- The model hears off-script questions. It is told to decline them, and it has no tool to answer them with, but a prompt is not a guarantee.
- The read-back rule proves the server returned the details before the write. It cannot prove the agent spoke them. The scenario suite checks that.
- Name and date of birth is weak identity. Real clinics add caller ID or a texted code.
- The calendar outage is simulated by a switch. The handling is real code, but no outside system is connected yet.
- The staff inbox has no login. Each visitor plays staff for their own requests. A real one needs staff accounts.
- No HIPAA claim. That needs signed agreements and retention controls.

## 13. Staff review

The server decides that a request is risky. The model does not. The one exception is `request_callback`, which the model may call when a caller is upset, asks for a person, or needs something no tool covers. Calling it too often costs staff time and does no harm.

| Trigger | Decided by | Example |
|---|---|---|
| Age is just outside the clinic's limit (`age_margin_years`) | Server | A 17-year-old at an adults-only clinic |
| Slot is inside the notice window (`short_notice`) and the clinic is open | Server | "Can you fit me in this afternoon?" |
| Calendar is offline | Server | Caller leaves a callback request |
| Caller is upset or asks for a person | Model | "I need to talk to someone" |

```
prepare_booking -> needs_review: true -> read-back -> caller says yes
  confirm -> writes a row in reviews, NOT in appointments
  agent: "The front desk will review this and call you back at the number you gave."
after the call:
  staff inbox -> Approve -> slot checked again -> appointment written
              -> Decline -> nothing booked
```

- A pending review does not hold the slot. Approving goes through the same unique index as any booking. If the slot has gone, the inbox says so and the review stays pending.
- Approving twice writes one appointment.
- An age far outside the limit is refused, not reviewed. A 40-year-old at a children's clinic gets `age_not_accepted`.
- Emergencies never become reviews. The caller is told to call 911 or 988.
- When a caller asks for a slot inside the notice window, `find_slots` returns `review_only` so the agent can say it needs approval.

## 14. When a connected system fails

Tools reach the calendar only through a `ScheduleSource` interface: `open_slots`, `book`, `move`, `cancel`, `find`. Today there is one implementation, on SQLite. A FHIR one can be added later without changing the tools.

| Failure | Behavior |
|---|---|
| Read times out (2 s) | One retry, then `calendar_unavailable` |
| Write times out | No retry, because the first attempt may have worked. File a review marked `outcome_unknown` |
| Calendar offline | Agent says it cannot check the calendar right now and offers `request_callback` |
| One clinic's calendar is down | Only that clinic is affected. FAQ, routing, switching and callbacks still work there |

The switch on the screen wraps the source in a `FaultySchedule` that raises the same error a real outage would. It applies to one visitor and one clinic.

## 15. Numbers to show

Show a number only after measuring it, with the date, the commit and the sample size beside it. Until then the screen says "not measured yet".

| Number | Source |
|---|---|
| Rule tests passed | pytest, offline |
| Agent scenarios passed | `text_call.py --all --runs 3`, reported as passes out of runs |
| Tool time, p50 and p95 | `events.ms` |
| Reply time per turn, p50 and p95 | `artifact.performanceMetrics` in VAPI's end-of-call report. VAPI documents `turnLatencies` but not the fields inside it; the parser expects `turnLatency` and `turnLatencyAverage` and stores null otherwise. Confirm on the first real call. The per-part fields (`modelLatency`, `voiceLatency`, `transcriberLatency`, `endpointingLatency`) and the interruption counts are named in the `@vapi-ai/web` types; also confirm them |
| Call length | The report has no documented duration field, so `endedAt` minus `startedAt` |
| Cost per minute | VAPI dashboard, or the end-of-call report if it carries cost |
| Time to add a clinic | Stopwatch: from saving the JSON to the first booking |

**The clinic suite.** One set of tests runs against every file in `clinics/`: closed days, notice, ages, double booking, isolation, review triggers and calendar failure. Adding a clinic adds its tests. GitHub Actions runs it on every push, so a change made for one clinic is checked against all of them.

**What was tried.** Keep `docs/EXPERIMENTS.md` with one row per change: what changed, before, after, sample size. Start with these three:

1. Clinic brief loaded at the start, against a `get_clinic_info` tool call for each question
2. `gemini-3.1-flash-lite` against `gemini-3.8-flash`: pass rate and time to reply
3. First request with the machine asleep, against `min_machines_running = 1`

The first two run in text and cost only Gemini tokens. Keep a result that shows no gain. It is still evidence that you measured.
