# Car Alliance: AI email operations and market price monitoring

A case study of two production systems for **Car Alliance**, a car rental company that operates through local partners in several European countries. I built them in a two-person team in autumn 2026.

The client's code, workflows and data stay private. This repository covers how the systems work, how they were tested, what the results are, and a few generic pieces that are safe to share.

| | Email operations | Price monitoring |
|---|---|---|
| **What it does** | Reads the company inbox, understands each email with an LLM, updates bookings in the rental system after human approval, and routes everything else to a person | Tracks competitor prices hourly across 42 rental locations and shows Car Alliance where it wins or loses on price |
| **Stack** | n8n, xAI Grok, Microsoft Graph (Outlook), Renteon booking API, Google Sheets | n8n, Supabase Postgres (pg_cron, PL/pgSQL), Looker Studio |
| **Status** | Shadow production run completed (28 Oct – 10 Nov 2026), go-live waiting on client decisions | In daily use by the client |

---

## 1. Email operations

### Problem

One shared inbox receives everything: customers reporting flight delays, booking changes (pickup time, flight number, driver, phone), document requests, questions, local partners replying, broker and system notifications. Each change means looking up the booking in the rental system, checking office hours at the location, recalculating the price, informing the local partner and confirming with the customer. All of it was done by hand.

### Flow

```mermaid
flowchart TD
    A["New email<br/>(whole thread + attachments via Graph API)"] --> B["Clean to text<br/>quotes, forwards, signatures, noise"]
    B --> C{"LLM intent classifier<br/>versioned prompt"}
    C -->|delay| D["Booking lookup → arrival time →<br/>office hours at arrival → notice"]
    C -->|modification| E["Booking lookup → build diff →<br/>office hours → price recalculation"]
    C -->|documents / Q&A| F["Legacy branch<br/>(not yet reworked)"]
    C -->|no action| G["Categorise, no reply"]
    C -->|unclear / dispute / risky| H["Human"]
    D --> I{"Human approval<br/>(2 h timeout)"}
    E --> I
    I -->|approved| J["Re-read booking → optimistic<br/>concurrency check → save"]
    I -->|rejected / timeout| H
    J --> K["Log row: intent, action, external effect,<br/>versions, latency"]
    H --> K
```

### Design decisions

- **Conservative by default.** Any doubt goes to a human, for example a cancelled booking, a closed office at the new time, a price change, a second driver, or a customer replying to an offer. The goal of v1 is zero wrong automatic actions, not maximum automation.
- **Production booking system is read-only.** Every write runs on the vendor's demo environment, which has the same API in production form. Before saving, the booking is re-read and checked against its row version, because every save creates a new booking version with new internal IDs.
- **One email is one execution.** This makes runs easy to debug, re-run and audit, and every log row is stamped with the classifier and code versions.
- **Prompts are versioned like code** (`p3.5 → p3.9`). Each change gets a new version string and a regression run.
- **Rollout:** `DEV → PROD in shadow → go-live`.
  - DEV has a test mode with simulated approvals.
  - PROD reads the real inbox but sends nothing and moves nothing. Every message it would have sent goes to an internal mailbox marked `[SHADOW]`.
  - The legacy workflow keeps running in parallel until switch-over, and the two are never active at the same time.

### Testing

| Layer | What |
|---|---|
| Gold set | 101 real emails (anonymised) labelled by intent, used to evaluate the classifier |
| Scenario catalogue | 51 multi-message thread scenarios: 15 classification, 16 delays, 20 modifications. Expected values per field and 8 held-out cases |
| Local harness | Runs the real code of the workflow's Code nodes outside n8n: 50/50 scenarios and 40/40 edge cases |
| End-to-end | Full runs against the booking system's demo environment with real saves: 31/43 pass, all 12 failures caused by the demo fixture, no regressions |
| Holdout | 7/8 → prompt fix (`p3.5`) → 10/10 on the regression set. Holdout cases are never used to write prompt examples |

![The email workflow in n8n: ~270 nodes, one branch per intent](docs/images/email-workflow.png)
<sub>The production workflow in n8n (about 270 nodes): intake and classification on the left, one branch per intent, logging on the right.</sub>

### Shadow results (28 Oct – 10 Nov 2026)

| Metric | Value |
|---|---|
| Real emails processed in shadow | 85 |
| Reviewed by a human | 69 |
| Correct decision | **68 (99 %)**, plus 1 partially correct, 0 wrong |
| Handled without a human | 21 |
| Routed to a human | 65 (by design: conservative v1) |
| Average time from receipt to decision | **< 1 minute** |

The low automation rate is a deliberate choice for v1. The next step is to widen what runs automatically, one intent at a time, using the reviewed shadow log as evidence.

### Lessons

- The booking API creates a **new version of the booking on every save**, with new IDs for the booking and all drivers. Nothing can be cached between runs, and every save starts from a fresh read.
- A shared inbox with two systems running in parallel causes races: the legacy workflow can move an email before shadow reads its attachments. The log records this as a separate, transient error type.
- With an execution quota (2,500 per month), architecture is a budgeting problem. The email system, the price monitor and the shadow run all share the same quota.

---

## 2. Market price monitoring

### Problem

Car Alliance sells through a large online marketplace. The client wanted to know, for each location, pickup date, rental length and car group: are we the cheapest, how far are we from the cheapest and from the typical competitor price, and when did prices move?

### Architecture

```mermaid
flowchart LR
    P["pg_cron 00:30<br/>plan_queue()"] --> Q[("search queue<br/>~18k terms,<br/>priority + due time")]
    W["n8n every 60 min<br/>worker"] -->|"claim_batch(230)<br/>FOR UPDATE SKIP LOCKED"| Q
    W --> S["Search + parse offers<br/>keep Car Alliance + top 3"]
    S -->|"ingest()"| C[("current prices")]
    C -->|"trigger: change ≥ 3 %"| L[("price log, 30 days")]
    C --> V["read-only views"]
    L --> V
    N["pg_cron 23:50<br/>lead-time snapshot"] --> T[("lead series, 90 days")]
    T --> V
    V --> D["Looker Studio<br/>4 pages"]
    R["pg_cron 00:15<br/>cleanup + retention"] -.-> C
```

### What's interesting

- **Queue with leases.** Workers claim a batch with `FOR UPDATE SKIP LOCKED` and a lease longer than one worker cycle, so a crashed run is picked up again an hour later and nothing is lost or measured twice. A global pause switch stops all claiming.
- **Measure what matters more often.** The planner refreshes near-term dates every day, dates further out every 2nd or 21st day, and holiday windows more densely. Holidays include Orthodox Easter for the markets that need it. Due times are randomised so that the load is spread out.
- **Store changes, not snapshots.**
  - Current prices are kept in one table.
  - A trigger writes only real changes into the log, using a 3 % noise threshold.
  - A daily snapshot builds a fixed-lead-time series (+2/+7/+14 days), because rolling dates otherwise have no "previous price".
- **Fits a 500 MB free database** thanks to retention per table: 3 days of raw history, 30 days of change log, 90 days of lead series.
- **Read-only role for BI.** The dashboard role can only read views. The base tables are not exposed to it, and anonymous API access to the views is revoked.
- **Polite and self-limiting.** Requests run in a fixed hourly budget with randomised pauses. The worker stops on the first block signal, logs it and alerts.
  - The source has its own terms of use, so its name and the client-side details are deliberately left out of this repository.
- **Health report only when something is wrong.** A daily check emails only if a problem exists: queue backlog, failed searches or blocks.

### Dashboard

![Price comparison by car group: Car Alliance rank, own price, cheapest competitor, top 3 and typical market price](docs/images/price-comparison.png)
<sub>Price comparison for one location and date: Car Alliance rank and price against the cheapest competitor, the top 3 and the typical (median) market price. Location and values are blurred.</sub>

![Season prices: Car Alliance vs typical market price vs cheapest competitor by pick-up date](docs/images/price-season.png)
<sub>Season view: price per day by pick-up date for Car Alliance, the typical market price and the cheapest competitor. Location and price axis are blurred.</sub>

There are four pages. The first is a price list (Car Alliance vs cheapest vs typical price, with Δ since the last change). Price trend has 7-day moving averages and "Car Alliance vs typical". Price changes highlights moves above 5 % and positions lost or gained. Season prices complete the set. A country → location filter works across all pages.

---

## 3. Working with an AI agent on production systems

Both systems were built with Claude Code as a pair programmer, with access to live n8n, Supabase and Google Sheets through MCP. Giving an agent production access only works with hard guardrails, and these are enforced by hooks, not by instructions:

| Guardrail | How |
|---|---|
| The live workflow cannot be modified or executed by the agent | `PreToolUse` hook matches the workflow ID in any n8n write tool and blocks it ([`snippets/agent-guardrails/`](snippets/agent-guardrails/)) |
| Publishing production workflows is human-only | The same hook, with a second list |
| Destructive SQL (`delete`, `drop`, `truncate`, cron) is written by the agent and run by a human | Hook turns these into an explicit approval prompt; the rollback SQL is committed next to the migration |
| Every write to n8n, Supabase, Sheets or Drive asks first | `permissions.ask` in project settings |
| No secrets or personal data in git | Pre-commit hook scans added lines for tokens, keys and any email address that is not on an allowlist |
| Shared memory between two people with separate AI accounts | Repository is the source of truth: `CLAUDE.md` (rules), state file, change log with a rollback for every change, workflow exports for diffing |

---

## Repository

```
snippets/
  agent-guardrails/   Claude Code hooks: protect production workflows, block secrets in commits
  sql/                queue claiming with leases, change detection with a noise threshold
docs/images/          screenshots
```
