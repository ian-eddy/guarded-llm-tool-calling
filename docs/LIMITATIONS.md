# Limitations

This is a teaching demonstration, **not production code**.

## Grounding
- **Regex extraction is narrow by design.** After normalisation it
  recognises numeric dates (ISO, `M/D`, `M/D/YY(YY)`), month-name dates,
  weekdays (full and abbreviated), today/tomorrow, 12/24-hour times
  (`10:30 AM`, `16:30`, `14h00`, `1030 hrs`), noon/midnight, prices (`$40`,
  `40$`, `40 dollars`, `USD 40`; any currency sign is read as `$`), a list of
  booking verbs, and a list of weaker booking phrases ("your appointment",
  "you have", "see you"…) that count only next to a day or time. It does not
  understand paraphrase ("forty dollars", "ten o'clock", "at 4", "half past
  ten", "next Tuesday").
- **Normalisation is English-only.** Invisible characters are removed and
  look-alike digits, currency signs and punctuation become ASCII. Accents are
  dropped ("café" → "cafe"). Any other non-ASCII character (including
  emoji) makes the draft unverifiable, so a reply in another script, or with
  an emoji, is always replaced.
- **It fails closed on what it recognises.** Negation ("nothing is booked
  yet"), an ambiguous 24-hour reading ("2:00" read as 02:00), "appointments
  are available Tuesday at 10:00 AM" (read as a booking claim) or "I sat" (read
  as Saturday) trigger a safe reply. That is a deliberate trade: false blocks
  cost a less fluent reply; false passes cost a wrong promise.
- **Slash dates are read as US month/day.** Missing years take the clock's year
  (no December→January rollover handling).
- **Pairing is per sentence.** Booking claims are tied to dates/times in the
  same sentence only, and each time is paired with a day written straight after it ("10:00 AM on Wednesday"), otherwise with the closest day before it, otherwise with the first day after it. "I booked it. It is at 10:30" passes if 10:30 was offered. A day with no time of its own is not paired either: "Tuesday at 10:00 AM, Wednesday too." passes even if Wednesday 10:00 is booked (kept as an expected-failure test).
- **Prices are tied to the hold, services are not.** Once a hold exists any
  price must be the held price, so the reply cannot compare it with another
  service's price (the safe reply leaves other quotes out). The service name
  is not checked, so "$65 for an initial assessment" passes beside a $65
  follow-up hold.
- **A hold counts as a booking** for grounding purposes. There is no separate
  confirmation, payment or hold-expiry step.

## Runtime
- Single process, in-memory calendar and sessions; nothing persists.
- No locking or transactions; concurrent holds could race.
- No hold expiry, cancellation or rescheduling. One hold per session and per
  customer.
- Size limits (user text 2,000, draft 2,000, tool arguments 1,000 characters)
  are fixed constants; the transcript itself is never trimmed.
- One tool call per model step (the live adapter uses the first if several
  are returned).

## Model
- `ScriptedModel` is a deterministic stand-in, not an LLM. It shows that the
  guards hold under specific misbehaviours, not how often a real model
  misbehaves.
- `OpenAIModel` is a minimal integration example: no retries, timeouts,
  streaming or cost controls, and it is not covered by tests beyond
  construction and message formatting.

## Domain
- One fictional clinic, one timezone, fixed 30-minute slots for every service,
  Monday–Friday hours, no holidays, no staff or room allocation.
