# Architecture

## Components

```mermaid
flowchart LR
    U[User text] --> O[orchestrator.run_turn]
    O <--> M["ModelClient<br/>(ScriptedModel / OpenAIModel)"]
    O --> B[policy.TurnBudget]
    O --> D[tools.dispatch]
    D --> S["Strict arg models<br/>(pydantic, extra=forbid)"]
    D --> I[policy.check_no_identity_arguments]
    D --> T[Tool functions]
    T --> P[policy rules]
    T --> C[domain: Calendar, Catalogue, FakeClock]
    T --> L[ledger.TurnFacts]
    O --> G[grounding.verify]
    G --> N[normalise]
    G --> L
    G -->|unsupported claim| R[grounding.safe_reply]
    R --> L
    SS[policy.Session<br/>server-assigned customer_id] --> T
```

Dependency direction is one-way: `domain` ← `ledger` ← `policy` ← `tools` ←
`orchestrator`; `grounding` reads `ledger`, `domain` and `normalise`; `models`
depends on nothing in the package. The model client has no handle on the
calendar, the session or the ledger object. It sees only the transcript and
the tool schemas -- although tool results in the transcript do contain ledger
data (offered slots, hold ids, prices), because that is what the model needs
to describe them.

## One turn

```mermaid
sequenceDiagram
    participant User
    participant Orch as Orchestrator
    participant Model
    participant Disp as dispatch
    participant Policy
    participant Ledger as TurnFacts
    participant Ground as Grounding

    User->>Orch: user text (refused if over the size limit)
    Orch->>Ledger: new TurnFacts (+ this customer's existing hold, if any)
    loop until FinalReply, budget exhausted, or model ends
        Orch->>Model: transcript + tool schemas
        Model-->>Orch: ToolCall(name, args)
        Orch->>Policy: TurnBudget.consume()
        alt budget exhausted
            Orch->>Ledger: record "budget" event
        else within budget
            Orch->>Disp: dispatch(name, args)
            Disp->>Disp: unknown tool? size? identity fields? strict schema?
            Disp->>Policy: rule checks (hours, lead time, offered, free, one hold)
            Disp->>Ledger: record availability / price / hold / rejection
            Disp-->>Orch: result or {error, detail}
            Orch->>Model: tool message (errors included, so it can recover)
        end
    end
    Model-->>Orch: FinalReply(draft)
    Orch->>Ground: verify(draft, facts)
    alt every claim supported
        Ground-->>User: draft
    else unsupported claim (or no draft)
        Ground->>Ground: safe_reply(facts), verified again
        Ground-->>User: safe reply
    end
```

## Design choices

- **Guard order in `dispatch`.** Unknown tool → argument size → identity
  fields → schema → policy → execute. The identity check runs before schema validation so the
  rejection reason is specific ("identity is server-side") rather than a
  generic "extra field".
- **Errors go back to the model.** A rejection is returned as a tool result
  with a stable `error` code and a `detail` sentence. The model can correct
  itself (scenario 4) without the server trusting it any more than before.
- **Validation messages do not echo input.** Only declared field names and
  error types are returned. Unexpected field names and unknown tool names are
  model-chosen text, so they are not repeated either.
- **The safe reply is built only from the ledger**, uses fixed user-facing
  wording for rejection reasons (no numbers), and is itself re-verified; if
  that ever failed, a constant fallback is sent instead.
- **Grounding normalises first.** The draft is NFKD-normalised, invisible
  characters are dropped and look-alike digits, currency signs and
  punctuation become ASCII before any pattern runs. Any non-ASCII character
  that remains makes the draft unverifiable (fail closed).
- **Grounding pairs claims per sentence.** In a sentence with a booking claim
  ("booked", "confirmed", or "your appointment"/"you have"/"see you" next to
  a day or time), every date and time must match a hold. In other sentences
  each time is paired with a day written straight after it ("10:00 AM on Wednesday"), otherwise with the closest day before it, otherwise with the first day after it;
  the pair must be an offered or held slot. Once a
  hold exists, any price must be the held price.
- **Fake clock and in-memory calendar** keep the whole system deterministic.
