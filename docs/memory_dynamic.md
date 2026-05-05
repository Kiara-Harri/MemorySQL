# Memory Retrieval Discipline — Spec Addendum

> A focused spec covering three features for the agent memory project:
> 1. Procedural memory budget overflow handling (dedup → propose eviction → refuse silent dropping)
> 2. Expanded recall tool description (specifically including pre-action retrieval for failure-prone tool selection)
> 3. Retrieval observability — making the agent's "should I check memory?" decision visible to users
>
> This document is a *companion* to the main `plan.md`. It expands three sections of that plan with the detail Claude Code needs to build them correctly. Reading both together gives the full picture.

---

## 1. Why these three features matter

The main plan establishes the *architecture* — three memory types (semantic, episodic, procedural), pgvector retrieval, consolidation, the `recall` tool, the `get_procedural_context` preload. What the main plan doesn't fully specify is the *behavioural discipline*: how the system handles memory-related edge cases, how the agent decides when to recall, and how the user can see what the agent is doing.

These three features close those gaps. They turn the system from "stores and retrieves memories" into "stores, retrieves, and exhibits good judgement about *when* and *why*" — which is what separates a credible memory system from a bag of pgvector tricks.

The features all tie to the project's central insight: **the agent should behave differently because of consolidation, and that difference should be visible**. Users can't trust what they can't see; agents can't be tested on what isn't observable.

---

## 2. Background: the failure modes these features prevent

Three concrete failure modes from the agent-memory literature (sources: arXiv 2603.24639 ERL, arXiv 2603.02473 Diagnosing Retrieval, arXiv 2505.16067 Empirical Memory Study, Mem0 GitHub Issue #4573 — the 97.8% junk audit, Letta's LoCoMo benchmarking).

**Failure mode 1 — Silent rule drift.** A system that *silently* evicts procedural rules under budget pressure changes the agent's behaviour without the user knowing. A rule like "always show SQL before executing" disappears, and the agent starts running queries directly. The user notices something feels off but can't pinpoint why. This is among the worst possible behaviours for a memory system because it erodes user trust permanently. Fix: **never silently change the agent's rules**. Procedural memory is the agent's behaviour contract; budget management has to be visible to the user.

**Failure mode 2 — The agent doesn't know to check.** This is the one your PDF example surfaces. An agent uses `pdfplumber.extract_text()` on a scanned PDF, gets garbled output, fails. Memory of the past failure exists but the agent never thought to check before tool selection — its training pushed it toward the default behaviour. The Towards Data Science guide and the ERL paper both flag this as the most common retrieval failure mode: *not retrieving when retrieval would help*. Fix: **explicit pre-action retrieval triggers in the tool description**, naming failure-prone domains (file processing, API calls, data extraction) as cases where the agent must check memory before selecting a tool.

**Failure mode 3 — Black-box retrieval.** Even when the agent does retrieve correctly, the user can't see it happening. The agent's response just appears, and there's no way to know whether memory was consulted, what was retrieved, or why the answer was the way it was. This is fine in production but disastrous for debugging, demos, and trust-building. Fix: **make retrieval decisions visible** — log them, surface them in the agent's response wording.

---

## 3. Feature 1 — Procedural memory budget overflow handling

### 3.1 The problem

Procedural memory is preloaded into the agent's system prompt at session start (per the main plan). It has a token budget — say 2,000 tokens / 50 rules — to prevent context bloat. Eventually a user's procedural memory will hit that budget. What happens then?

The naive answer is "evict the oldest rule" or "evict the lowest-confidence rule" silently. This is exactly Failure mode 1. The system must not silently change the agent's behaviour.

### 3.2 The handling chain

When a new procedural rule would push the procedural memory over budget, the system follows this order:

#### Step 1 — Try deduplication first

Run a pairwise similarity check across all procedural rules for this user:

```sql
WITH rule_pairs AS (
  SELECT a.id AS id_a, b.id AS id_b,
         1 - (a.embedding <=> b.embedding) AS similarity
  FROM memories a
  JOIN memories b ON a.user_id = b.user_id AND a.id < b.id
  WHERE a.user_id = $1
    AND a.memory_type = 'procedural'
    AND b.memory_type = 'procedural'
)
SELECT * FROM rule_pairs WHERE similarity > 0.92;
```

The `0.92` threshold is **higher than the consolidation threshold of 0.85** because procedural rules are short and similar wordings are common. We want to merge only near-identical rules, not merely related ones.

For each pair found:
- Call an LLM to verify they express the same underlying rule
- If yes: merge them into one rule with `confidence = sum_of_source_confidences`, mark sources via `consolidated_into_id`
- If no: leave them alone (related but distinct rules)

After the dedup pass, recheck budget. If we're now under budget, the new rule can be added. Done.

#### Step 2 — If still over budget, propose eviction to the user

If dedup didn't free enough space, the system **does not silently evict**. Instead, it surfaces a decision to the user:

```
Procedural memory at budget (1,987 / 2,000 tokens, 49 / 50 rules).
Adding "Prefer FastAPI over Flask for new APIs" requires removing one rule.

Lowest-priority candidates for removal:
  1. "Use single quotes in JavaScript code"
     confidence=1, last used 47 days ago, 23 tokens
  2. "Show file paths as relative to project root"
     confidence=1, last used 31 days ago, 18 tokens
  3. "Format dates as YYYY-MM-DD"
     confidence=2, last used 19 days ago, 21 tokens

Reply with a number to evict that rule, or "skip" to not add the new rule.
```

The candidates are ranked by a composite score: low confidence + low recency. The user picks one or declines.

This is the deliberate choice that prevents Failure mode 1. Rules are the agent's behavior contract; the user has to consent to changing it.

#### Step 3 — If user declines, refuse to add the new rule

If the user replies "skip" or doesn't pick one, the new rule is **not added**. The system replies honestly:

```
New rule not added — your procedural budget is full and you've kept all
existing rules. To add this rule later, either evict an existing rule or
increase your procedural budget in settings.
```

Honest failure is better than silent corruption. The user knows where they stand; the agent's behaviour contract stays unchanged.

### 3.3 Configuration

Both budget parameters are configurable from day one (avoiding the magic-number trap that the Phase 2.5 reviewer would flag):

```python
memory = MemorySystem(
    procedural_token_budget=2000,    # hard cap on tokens
    procedural_count_cap=50,          # soft cap on rule count
    procedural_dedup_threshold=0.92,  # cosine similarity for dedup
)
```

Defaults are reasonable starting points, documented in README with a note that they're tunable. A calibration experiment would tune the dedup threshold for a given embedding model.

### 3.4 Success criteria

- Adding a procedural rule when budget allows: succeeds, no user prompt
- Adding when dedup can resolve the overflow: succeeds silently with a note in `LEARNINGS.md` / log ("dedup merged rule X into rule Y to free space")
- Adding when dedup cannot resolve: user is prompted with ranked candidates
- User declines eviction: new rule is not added, system explains why
- The action is logged in `audit_log` (v1.5) with action `procedural_rule_evicted` or `procedural_rule_rejected_full_budget`
- Tests: budget overflow with dedup-resolvable case, budget overflow with user-eviction case, budget overflow with user-declines case

---

## 4. Feature 2 — Expanded recall tool description

### 4.1 The problem

The `recall_memory` tool is what the agent calls to fetch semantic and episodic memories during a turn. Its description is the *primary* signal the agent uses to decide whether to call it. Anthropic's documentation is unusually direct on this: *"This is the primary signal Claude uses to determine when to invoke a tool."*

A short, generic description like *"Search the user's memory"* gives the agent no useful guidance about when to call vs. when not to. The result: agent retrieves too rarely (Failure mode 2 — the PDF case) or too aggressively (context bloat).

### 4.2 The five-trigger rule

Based on cross-source research (ERL paper, Anthropic tool-writing guidance, Letta's autonomous-search benchmarks), the recall tool should specify **five explicit positive triggers and four explicit negative triggers**.

The positive triggers are derived from how memory actually helps an agent:

1. **The user references prior context** — language signals like "as I mentioned," "remember when," "what did I say about…," "the one we discussed." This is the obvious case.
2. **The question is personal or preference-dependent** — "what's my preference," "what should I do given my situation," recommendations that depend on the specific user.
3. **The agent is about to select a tool, especially in failure-prone domains** — file processing (PDFs, images, audio), API calls, data extraction, format conversion. **This is the trigger that catches the PDF problem.** Past failures are stored as heuristics ("for scan-shaped PDFs, prefer pdf2image+OCR over pdfplumber"); the agent must check before tool selection.
4. **The agent is about to make a recommendation or decision** that could be wrong without prior context — anything involving "should I…?" or "what about…?" where the user-specific answer differs from the general one.
5. **The user corrects or expresses frustration** — "no, do it like X," "that's not what I wanted." There may be procedural memory the agent missed; checking again with the correction context can recover it.

The negative triggers prevent over-retrieval:

1. **General knowledge questions** — math, definitions, facts that don't depend on the user.
2. **Pure reasoning tasks** — logic puzzles, algorithm questions, anything that doesn't reference user-specific context.
3. **Greetings and clarifications** — "hi," "what did you mean by X?" — no recall needed.
4. **Already retrieved this turn** — don't re-retrieve in the same turn unless the query changed substantively.

### 4.3 The full tool definition

This goes into the agent's tool schema. Every word is load-bearing:

```python
{
  "name": "recall_memory",
  "description": (
    "Search the user's stored facts, past events, and learned heuristics. "
    "Returns scored results (cosine similarity 0-1). "
    "Quality gate: only use results above 0.7 similarity unless none exist.\n\n"
    
    "CALL THIS TOOL when:\n"
    "1. The user references prior context — 'as I mentioned', 'remember when', "
    "   'what did I say about...', 'the one we discussed'.\n"
    "2. The question is personal or preference-dependent — 'what's my "
    "   preference', 'what should I do given my situation', recommendations "
    "   that depend on the user.\n"
    "3. You're about to select a tool, especially for failure-prone tasks — "
    "   file processing (PDFs, images, audio), API calls, data extraction, "
    "   format conversion. Past failures are stored as heuristics like 'for "
    "   scan-shaped PDFs, prefer X over Y'. Always check before tool "
    "   selection in these domains.\n"
    "4. You're about to make a recommendation or decision that could be wrong "
    "   without prior context.\n"
    "5. The user corrects you, expresses frustration, or says 'no, do it like "
    "   X' — there may be procedural memory about their preferences you "
    "   missed.\n\n"
    
    "DO NOT call this tool when:\n"
    "- General knowledge questions (math, definitions, facts that don't "
    "  depend on the user).\n"
    "- Pure reasoning tasks that don't reference user-specific context.\n"
    "- The user just greeted you or asked a clarifying question about your "
    "  previous response.\n"
    "- You already retrieved relevant memories this turn — don't re-retrieve "
    "  unless the query changed substantively.\n\n"
    
    "QUALITY GATE: if all returned memories score below 0.7 similarity, "
    "treat them as 'nothing relevant' and proceed without them. Don't "
    "force-fit low-relevance memories into your reasoning."
  ),
  "parameters": {
    "type": "object",
    "properties": {
      "query": {
        "type": "string",
        "description": "What to recall, in natural language"
      },
      "top_k": {
        "type": "integer",
        "default": 5,
        "description": "Maximum number of memories to return"
      },
      "memory_types": {
        "type": "array",
        "items": {"enum": ["semantic", "episodic"]},
        "default": ["semantic", "episodic"],
        "description": "Filter to specific memory types. Procedural memories are preloaded and not searchable here."
      }
    },
    "required": ["query"]
  }
}
```

Note the exclusion of `procedural` from `memory_types` — procedural memory is preloaded into the system prompt, not tool-recalled. Including it would conflict with that architecture.

### 4.4 The PDF example, traced end-to-end

To make trigger #3 concrete:

**Scenario.** User uploads a scanned PDF and asks: *"Extract the text from this document for me."*

**Without trigger #3.** Agent matches "extract text from PDF" to its training, calls `pdfplumber.extract_text()`, gets garbled output. The episodic memory of the previous failure exists but was never retrieved because nothing in the user's question signalled "check memory."

**With trigger #3.** Agent reasons: *"I'm about to select a tool for PDF text extraction. This is a failure-prone domain. I should check memory before tool selection."* Calls `recall_memory(query="PDF text extraction tool selection")`. Retrieves the procedural heuristic *"for scan-shaped PDFs, prefer pdf2image+OCR over pdfplumber"*. Acts on it.

The trigger is the difference between an agent that repeats its mistakes and one that learns from them. This is exactly the v2 *failure-driven memory* feature in the main plan — Feature 2 makes that v2 feature *usable* by ensuring the agent actually retrieves the lessons.

### 4.5 Success criteria

- Tool description committed to repo, exact text matches the spec above
- Tested with at least one positive case per trigger (5 tests)
- Tested with at least one negative case per non-trigger (4 tests)
- One end-to-end test: PDF scenario, agent retrieves heuristic before tool selection, picks correct tool
- Tool description versioned — if the description changes, the version is bumped and the change documented in `LEARNINGS.md`

---

## 5. Feature 3 — Retrieval observability

### 5.1 The problem

Even with a well-written tool description, the user can't see whether the agent is actually following it. Two retrieval calls or none at all? High-relevance hits or low? Was the answer informed by memory or made up?

This is fine when everything works — but it makes debugging impossible, demos unconvincing, and trust-building slow. The user sees the output and has to guess at the process.

The solution is two complementary observability mechanisms. The user said yes to options 1 and 2 (decision logs + explicit reasoning in the response).

### 5.2 Sub-feature A — Decision logs

Every turn, the system writes a structured log entry covering the agent's retrieval decision. The log captures three cases:

**Case 1: Agent called recall, got useful results.**
```
[turn 7] recall_memory called
  query: "user backend stack preferences"
  results: 1 above threshold
    1. "User prefers Python over JavaScript for backend" (semantic, score=0.91, confidence=3)
  decision: used in response
```

**Case 2: Agent called recall, got nothing useful.**
```
[turn 8] recall_memory called
  query: "user opinion on TypeScript vs Flow"
  results: 0 above 0.7 threshold (3 candidates were 0.42, 0.38, 0.31)
  decision: ignored — proceeded without memory
```

**Case 3: Agent did not call recall.**
```
[turn 9] no recall — answered from general knowledge
  user message: "what's the capital of France?"
  reason: matches negative trigger (general knowledge question)
```

These logs go to:
- `stdout` during demos and dev (visible in terminal)
- A `retrieval_log` table in v1.5 if persistence is wanted (separate from `audit_log` because retrieval is high-frequency and auditing it adds noise)
- The agent's reasoning trace in tool-use traces (already captured by Anthropic SDK / framework)

For the Demo 2 recording specifically, the logs print inline so the viewer sees the agent's decisions as they happen. *"You can see the agent decide not to recall here, then decide to recall here, then use the result here."*

### 5.3 Sub-feature B — Explicit reasoning in the response

The agent's response wording reflects the retrieval decision. Three patterns, all controlled by system prompt rules:

**Pattern 1 — High-confidence semantic memory used.** The agent leads with explicit acknowledgement:

> *"I remember that you prefer Python — based on that, I'd recommend FastAPI..."*

This pattern is already in the main plan's Demo 2 Act 4. It's the strongest signal that memory drove the answer.

**Pattern 2 — Episodic memory used.** Slightly different framing because episodes have timestamps:

> *"Last time we tried this, pdfplumber failed on a similar scanned PDF — switching to OCR. ..."*

The temporal anchor ("last time") signals episodic recall to the user.

**Pattern 3 — No relevant memory found.** The agent explicitly says so:

> *"I don't have anything relevant in memory for this — answering from general knowledge: ..."*

This is the underrated one. Saying "I don't remember anything specific about this" tells the user *the system did check, and there was nothing*. Without this, a user can't tell the difference between "no memory" and "didn't bother to look."

### 5.4 The system prompt rules

These three patterns are enforced by lines in the agent's system prompt:

```
When using a high-confidence semantic memory (confidence >= 3), lead the
response with "I remember that..." so the user knows their stored
preference drove the answer.

When using an episodic memory, lead with a temporal anchor like "Last
time...", "Previously...", or "On [date]..." so the user knows you're
drawing on past events.

When recall_memory was called and returned no relevant results (all below
0.7), explicitly say "I don't have anything relevant in memory for this"
or similar before answering from general knowledge. This tells the user
the system checked and found nothing — important for transparency.

When recall_memory was not called (general knowledge question, greeting,
etc.), no acknowledgement is needed. Just answer normally.
```

These rules are part of the library's recommended system prompt, included in the `INTEGRATION.md` examples, but not enforced by the library — the user can override them. The library's job is to make the right behaviour easy and document why it matters.

### 5.5 Why these two sub-features together

Decision logs answer *what happened mechanically* (was memory consulted, what scored, what was used). Response reasoning answers *what the user experienced* (does the agent acknowledge memory's role in its answer).

Both matter but they serve different audiences. Logs are for developers debugging and reviewers evaluating the system. Response reasoning is for end-users building trust with the agent. The full observability story needs both.

### 5.6 What we're explicitly NOT building (the third option)

Option 3 from the research — side-by-side comparison (with/without retrieval) for the same query — is **not in this spec**. It's a useful demo technique for Demo 2 Act 4 specifically (already in the main plan), but it's not a permanent system feature; it's a one-off demo construct. Mentioning it here just to be explicit it was considered and deliberately scoped out.

### 5.7 Success criteria

- Decision log format committed to repo with one example per case (call+used, call+ignored, no call)
- Logs print to stdout in dev mode, with a flag to disable for production
- v1.5: `retrieval_log` table in schema (optional) — not required for v1
- System prompt rules documented in `INTEGRATION.md`
- Tests: each response pattern (semantic, episodic, no-recall, general-knowledge) produces the expected response prefix
- Demo 2 Act 4 recording shows the logs printing alongside the agent's response wording, demonstrating both observability mechanisms in action

---

## 6. How these features compose

The three features are independent in implementation but reinforce each other in effect:

**Feature 1 (budget overflow)** ensures procedural rules — which govern agent behaviour at every turn — never change without the user knowing. This protects the *trust contract*.

**Feature 2 (recall tool description)** ensures the agent retrieves at the right moments, including the failure-prone tool-selection cases that simpler heuristics miss. This makes retrieval *correct*.

**Feature 3 (observability)** ensures both of the above are *visible* — the user can see what the agent did and why. Without observability, features 1 and 2 are invisible plumbing; with it, they're a credibility argument.

The composition: **trust contract + correct retrieval + visibility** = a memory system that exhibits good judgement and demonstrates it.

---

## 7. Open decisions worth surfacing

Three decisions worth resolving with the user before Claude Code builds these:

1. **Eviction prompt UX.** The procedural overflow prompt in Section 3.2 Step 2 is a CLI-style text exchange. For library mode, this means the calling application has to surface this prompt to the user — but how? Three options: (a) library throws a `BudgetExceededError` with candidates; calling app handles UX; (b) library provides an async generator that yields the prompt and waits for response; (c) library provides a default callback the user can override. Worth picking before Phase 1.

2. **Retrieval log persistence.** Decision logs print to stdout in v1. Should v1.5 add a `retrieval_log` table for persistent debugging? Real cost: another table, another write per recall call. Real value: post-hoc analysis of "why did the agent answer this way three weeks ago?" Worth deciding when v1.5 is scoped.

3. **System prompt rule strictness.** The "I remember that..." prefix rule is a soft convention enforced by the system prompt. Should there be a hard library-level enforcement that wraps responses? Probably not — agents need flexibility — but worth being deliberate that the library is strict on the *retrieval* side and soft on the *response wording* side.

---

## 8. What this changes in the canonical plan

These features should be merged into `plan.md` at:

- **Section 5 (schema)** — add the `procedural_token_budget`, `procedural_count_cap`, `procedural_dedup_threshold` configuration; add the budget overflow handling chain to the procedural memory description.
- **Section 7 (library API surface)** — replace the existing recall tool description with the expanded one from Section 4.3 of this doc.
- **Section 8 Phase 7** — add observability success criteria: decision logs printing in dev, response patterns documented, integration examples updated.
- **Section 9 Demo 2** — note that Act 4's recording captures decision logs alongside response wording.
- **Section 10 success criteria table** — Phase 7 polish gate now requires observability mechanisms in place.

These are bounded edits, ~10 minutes of changes to plan.md.

---

*This addendum is the spec for three specific behavioural-discipline features. The main plan.md remains the canonical project document; this is a focused expansion of three sections within it.*