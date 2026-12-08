# Product brief: AI customer support agent

Status: course prototype with no real customers. Anything marked "proposed" is a plan, not a result.

## The problem

Most support chats are the same five questions: where is my order, can I return this, what do I get as a Gold member, how many points can I use. Customers wait in a queue for answers a system could look up in seconds, and every new chat starts with "who are you again?". Support staff end up spending their day on lookups instead of the cases that need judgment.

## Who it's for

- **Shoppers**, who want a correct answer now without repeating themselves.
- **Support agents**, who should get the hard cases, not the lookups.
- **The support lead**, who owns cost per contact and refund risk.

## Scope

**In v1:** order tracking, refunds, product and policy answers, loyalty discounts, live web lookups, memory of the customer between sessions.

**Out of v1:** payments, inventory, complaint handling and escalation, voice, other languages.

## Product decisions and trade-offs

| Decision | Why | What it costs |
|---|---|---|
| Discount math runs as code in a sandbox, not in the model | Money errors destroy trust, and an early run showed a total that disagreed with its own tool output | More moving parts and a little more latency |
| Orders and refunds are separate tools behind one Gateway | Clear permission boundary, so limits can be added per tool later | More setup |
| Long-term memory per customer | No re-asking, and replies feel personal | Privacy risk if the customer ID isn't verified |
| Tier-only fallback if the sandbox is down | A partial answer beats an error | Result is less complete, and the response is flagged as a fallback |
| Answers about policy come from a knowledge base, not the model's guesses | Policies must match the catalog | Only as good as the catalog |

## How I'd measure it (proposed)

| Metric | Why it matters |
|---|---|
| Resolution without a human | The main efficiency number |
| Discount and refund accuracy | Should be 100%. Audit by comparing each reply with its tool output |
| Wrong-customer memory recall | Zero tolerance |
| Tool error rate, including browser failures | Early warning for things like the missing-library bug |
| Time to first useful answer | Customers leave slow chats |
| Cost per conversation | Includes idle cost of the knowledge base |
| Satisfaction score after the chat | The reality check on everything above |

## Risks and what I'd do

| Risk | Mitigation |
|---|---|
| One caller reads another customer's memory | Real authorization on the Gateway and Runtime, with the customer ID taken from a verified token |
| Agent invents a refund outcome | Money answers come only from tool results, plus tests on every prompt change |
| Surprise cloud bill | Alarms on spend, and a cleanup checklist |
| A dependency changes under me | Pin versions. The browser tool vanished in a minor release |

## Roadmap, ordered by impact against effort

1. **Now:** authorization, and a cap on refund amounts. High risk, modest effort.
2. **Next:** hand-off to a human with a summary of the chat, and a test set of messy real-world messages (typos, mixed requests, attempts to override the prompt).
3. **Later:** real ticketing integration, more languages, proactive delivery updates.

## What building it taught me about the product

- Failures have to be honest. The agent said "connection issues" while the logs said a library was missing. Good logging is part of the product, not an extra.
- Scope is a feature. Deciding what the agent does not do (payments, complaints) made it easier to trust.
- "Works on my machine" doesn't count. The bug only appeared on the cloud runtime, and it was a different chip architecture.
