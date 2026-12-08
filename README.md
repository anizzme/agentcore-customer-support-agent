# A support agent that remembers your name and doesn't improvise your refund

An AI customer support agent running on **Amazon Bedrock AgentCore**, built with the **Strands Agents SDK**. It tracks orders, issues refunds, answers policy questions from a knowledge base, does loyalty math in a sandbox, browses live web pages, and remembers who you are the next time you show up.

I built it as a project while pursuing AWS Agentic Engineer nanodegree at Udacity. Then I spent a good chunk of it fighting the browser tool. That story is below, because it's the most useful part.

Companion project: [a support bot that knows when to hand off](https://github.com/anizzme/bedrock-agentcore-chatbot), where I focused on routing, guardrails and evaluation.

Want the product side? See [PRODUCT.md](PRODUCT.md): the problem, who it's for, the trade-offs, how I'd measure it, and a prioritized roadmap.

## What it can do

| Job | How |
|---|---|
| Track orders | AgentCore **Gateway** turns a REST API (behind a Lambda) into MCP tools: `get_order`, `get_customer`, `get_customer_orders` |
| Process refunds | A second Gateway target exposes a Lambda directly as an MCP tool |
| Answer product and policy questions | `search_knowledge_base` calls the Bedrock **Retrieve API** on a Managed Knowledge Base built from a product catalog |
| Remember customers | A `MemoryHook` pulls long-term memories before each reply and saves the turn afterwards (**AgentCore Memory**: semantic facts + preferences) |
| Do loyalty math | `calculate_loyalty_discount` writes a small Python program and runs it in the **Code Interpreter** sandbox. A tier-only fallback covers the sandbox being down |
| Read the live web | **AgentCore Browser** tool |

## How the pieces fit

```mermaid
flowchart LR
    U[Customer] --> R[AgentCore Runtime<br/>Strands agent + Nova Lite]
    R --> G[AgentCore Gateway<br/>MCP]
    G --> A[API Gateway REST API] --> L1[Lambda: order-tracker]
    G --> L2[Lambda: refund-processor]
    R --> KB[(Managed Knowledge Base)]
    R <--> M[(AgentCore Memory)]
    R --> CI[Code Interpreter sandbox]
    R --> B[AgentCore Browser]
```

## Six tests, six passes

| # | Ask | What came back |
|---|---|---|
| 1 | Track order ORD-001 | Status, UPS, tracking number, delivery date, straight from the Gateway tool |
| 2 | Return a Kindle (ORD-002) | Refund ID, APPROVED, 3-5 business days |
| 3 | Platinum tier benefits | Answer pulled from the Knowledge Base: free same-day shipping, 15% off, priority support |
| 4 | Introduce myself in session A, ask in session B | It remembered my name and that I like short answers |
| 5 | Gold member, 4,250 points, $150 order | Points redeemed, 10% tier discount, $92.50 final, remaining points |
| 6 | "What's the title of udacity.com?" | The real title, fetched live |

## The bug that ate my evening

Test 6, the browser, failed in the cloud, and the agent's only comment was "connection issues". It was not a connection issue.

1. The runtime logs showed the Playwright driver couldn't load `libatomic.so.1`. One small missing file.
2. I bundled a copy from my workspace. Same error.
3. I read the driver's binary header. The AgentCore runtime is **ARM**; my workspace was Intel. The loader quietly ignores a library built for the wrong chip.
4. I fetched the arm64 build, bundled it as `native_libs/libatomic.bin` (the packager skips `*.so` files, so I renamed it), copied it to `/tmp` at start-up and pointed `LD_LIBRARY_PATH` at it.
5. The browser tool also needs `strands-agents-tools<0.9.0`, because newer versions removed it.

Lesson I'm keeping: when an agent says "technical difficulties", read the logs. The model is politely vague about its own failures.

## Decisions worth a second look

- **Math runs as code.** In an early run the agent's total didn't match its own tool output ($95 in the text, 99 points earned). Rules now live in a sandboxed script: 100 points = $1, 500-point minimum, Gold 10%, Platinum 15%. The catalog doesn't say whether the tier discount or the points come first, so I take the tier discount off the order total, then the points.
- **Memory stays clean.** Recalled memories are added to the user message behind a marker, and the marker block is stripped before the turn is saved, so the agent doesn't re-memorise its own memories.

## What I'd change before real customers touch it

- The Gateway has no inbound authorizer and the agent trusts the `customer_id` in the request. That's fine for a lab, but in production it means one caller could read another customer's memory (namespaces are built from that ID). I'd use OAuth/JWT and take the ID from the verified token.
- Alarms on tool errors, plus a cap on refund amounts.
- Pinned dependencies. The browser tool disappearing in a minor version is exactly why.

## Run it yourself

1. Create the AWS resources: two Lambdas, a REST API, an AgentCore Gateway with two targets, a Managed Knowledge Base, an AgentCore Memory.
2. Put the Gateway URL, Knowledge Base ID and Memory ID at the top of `main.py`.
3. Add the arm64 `libatomic` library as `native_libs/libatomic.bin`.
4. Deploy and test:

```bash
uv sync --python 3.13
uv run agentcore configure --entrypoint main.py --name cs_support_agent \
  --deployment-type direct_code_deploy --runtime PYTHON_3_13 --disable-memory
uv run agentcore deploy
uv run setup_permissions.py
uv run agentcore invoke '{"prompt": "Can you track order ORD-001?", "customer_id": "CUST-123", "session_id": "t1"}'
```

Delete the cloud resources when you're done. The Knowledge Base will happily keep billing you.
