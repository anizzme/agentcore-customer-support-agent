"""
Customer Support AI Agent
=========================
Run locally (after filling in config values):
  uv run main.py '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'

Deploy to AgentCore:
  uv run agentcore deploy

Invoke deployed agent:
  uv run agentcore invoke '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'
"""

# ── Imports ───────────────────────────────────────────────────────────────────
from strands import Agent, tool
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.memory import MemoryClient
from strands.models import BedrockModel
from strands.tools.mcp.mcp_client import MCPClient
from mcp.client.streamable_http import streamable_http_client
import argparse, json
import os, asyncio, boto3
from strands.hooks import (
    HookProvider, AfterInvocationEvent, HookRegistry, MessageAddedEvent,
)
import logging
import uuid
from typing import Dict
from bedrock_agentcore.tools.code_interpreter_client import code_session
from strands_tools.browser import AgentCoreBrowser

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("CSAI_Agent")

# ── TODO 1 — App Initialisation ───────────────────────────────────────────────
app = BedrockAgentCoreApp()

# Suppress interactive tool-consent prompts (required in headless deployments).
os.environ["BYPASS_TOOL_CONSENT"] = "true"

# The cloud runtime is missing libatomic.so.1, which the browser tool needs.
# A copy is bundled as native_libs/libatomic.bin (the packager skips *.so
# files), restored to /tmp at start-up and added to the library search path.
try:
    import shutil
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    _LIB_DIR = "/tmp/native_libs"
    os.makedirs(_LIB_DIR, exist_ok=True)
    shutil.copyfile(
        os.path.join(_BASE_DIR, "native_libs", "libatomic.bin"),
        os.path.join(_LIB_DIR, "libatomic.so.1"),
    )
    os.environ["LD_LIBRARY_PATH"] = _LIB_DIR + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")
    logger.warning(f"libatomic ready in {_LIB_DIR}")
except Exception as e:
    logger.warning(f"Could not set up libatomic: {e}; files here: {sorted(os.listdir(_BASE_DIR))}")


# ── TODO 2 — Configuration ────────────────────────────────────────────────────
GATEWAY_URL = "PASTE_GATEWAY_URL_HERE"   # ends with /mcp
KB_ID = "PASTE_KB_ID_HERE"
REGION = "REGION"
MEMORY_ID = "PASTE_MEMORY_ID"


# ── TODO 3 — Model and Clients ────────────────────────────────────────────────
model_id = "global.amazon.nova-2-lite-v1:0"

model = BedrockModel(model_id=model_id)
memory_client = MemoryClient(region_name=REGION)
_bedrock_runtime = boto3.client("bedrock-agent-runtime", region_name=REGION)

# Marker that separates retrieved memories from the customer's real question.
CONTEXT_MARKER = "Customer message:\n"


# ── Small helpers for Strands messages (messages are dictionaries) ───────────
def _message_text(message: Dict) -> str:
    """Return the plain text of a Strands message."""
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    parts = [b["text"] for b in content if isinstance(b, dict) and "text" in b]
    return "\n".join(parts)


def _has_tool_result(message: Dict) -> bool:
    """True when a user message only carries a tool result, not a real question."""
    content = message.get("content", [])
    if isinstance(content, str):
        return False
    return any(isinstance(b, dict) and "toolResult" in b for b in content)


# ── TODO 4 — Namespace Helper ─────────────────────────────────────────────────
def get_namespaces(mem_client: MemoryClient, memory_id: str) -> Dict:
    """Return a dict mapping strategy type -> namespace template string."""
    try:
        strategies = mem_client.get_memory_strategies(memory_id)
        result = {}
        for strategy in strategies:
            templates = strategy.get("namespaceTemplates") or strategy.get("namespaces") or []
            if templates:
                strategy_type = strategy.get("type") or strategy.get("name") or "memory"
                result[strategy_type] = templates[0]
        return result
    except Exception as e:
        logger.error(f"Error fetching memory strategies: {e}")
        return {}


# ── TODO 5 — Memory Hook ──────────────────────────────────────────────────────
class MemoryHook(HookProvider):
    """Long-term memory hook for the customer support agent."""

    def __init__(
        self,
        actor_id: str,
        session_id: str,
        memory_client: MemoryClient,
        memory_id: str,
    ):
        self.actor_id = actor_id
        self.session_id = session_id
        self.memory_client = memory_client
        self.memory_id = memory_id
        self.namespaces = get_namespaces(self.memory_client, self.memory_id)

    def retrieve_customer_context(self, event: MessageAddedEvent):
        """Retrieve relevant memories and prepend them to the user message."""
        messages = event.agent.messages
        if not messages:
            return
        last_msg = messages[-1]

        # Only real user questions (not tool results)
        if last_msg.get("role") != "user" or _has_tool_result(last_msg):
            return

        query = _message_text(last_msg).strip()
        if not query:
            return

        context_lines = []
        for strategy_type, template in self.namespaces.items():
            try:
                namespace = template.format(
                    actorId=self.actor_id, sessionId=self.session_id
                )
                records = self.memory_client.retrieve_memories(
                    memory_id=self.memory_id,
                    namespace=namespace,
                    query=query,
                    top_k=5,
                )
                for record in records:
                    text = record.get("content", {}).get("text")
                    if text:
                        context_lines.append(f"[{strategy_type}] {text}")
            except Exception as e:
                logger.warning(f"Memory retrieval failed for {strategy_type}: {e}")

        if not context_lines:
            return

        prefix = (
            "Known information about this customer from earlier conversations:\n"
            + "\n".join(context_lines)
            + "\n\n"
            + CONTEXT_MARKER
        )
        content = last_msg["content"]
        if isinstance(content, str):
            last_msg["content"] = prefix + content
        else:
            for block in content:
                if isinstance(block, dict) and "text" in block:
                    block["text"] = prefix + block["text"]
                    break

    def save_support_interaction(self, event: AfterInvocationEvent):
        """Save the completed turn to memory after the agent responds."""
        customer_query = ""
        agent_response = ""

        for msg in reversed(event.agent.messages):
            role = msg.get("role")
            if role == "assistant" and not agent_response:
                agent_response = _message_text(msg).strip()
            elif role == "user" and not customer_query and not _has_tool_result(msg):
                customer_query = _message_text(msg).strip()
            if customer_query and agent_response:
                break

        # Remove the memory context we added, so only the real question is saved
        if CONTEXT_MARKER in customer_query:
            customer_query = customer_query.split(CONTEXT_MARKER, 1)[1].strip()

        if customer_query and agent_response:
            try:
                self.memory_client.create_event(
                    memory_id=self.memory_id,
                    actor_id=self.actor_id,
                    session_id=self.session_id,
                    messages=[(customer_query, "USER"), (agent_response, "ASSISTANT")],
                )
            except Exception as e:
                logger.error(f"Failed to save memory interaction: {e}")

    def register_hooks(self, registry: HookRegistry):  # type: ignore
        """Register both memory callbacks."""
        registry.add_callback(MessageAddedEvent, self.retrieve_customer_context)
        registry.add_callback(AfterInvocationEvent, self.save_support_interaction)


# ── TODO 6 — Knowledge Base Tool ─────────────────────────────────────────────
@tool
def search_knowledge_base(query: str) -> str:
    """
    Search the product catalog and support knowledge base.
    Use this for product specifications, return policies, warranty
    information, loyalty program details, and order status definitions.

    Args:
        query: The question or topic to search for

    Returns:
        Relevant information retrieved from the knowledge base
    """
    if not KB_ID or KB_ID.startswith("PASTE") or KB_ID.startswith("<"):
        return "The knowledge base is not configured yet (KB_ID is missing)."
    try:
        response = _bedrock_runtime.retrieve(
            knowledgeBaseId=KB_ID,
            retrievalQuery={"text": query},
        )
        results = response.get("retrievalResults", [])
        if not results:
            return "No information found in the knowledge base for that question."
        chunks = [r["content"]["text"] for r in results if r.get("content", {}).get("text")]
        return "\n\n---\n\n".join(chunks)
    except Exception as e:
        return f"Error querying the knowledge base: {e}"


# ── TODO 7 — Loyalty Discount Tool (Code Interpreter) ────────────────────────
# Tier discounts in percent. VERIFY these against product_catalog.txt.
TIER_DISCOUNT_PCT = {"Silver": 0, "Gold": 10, "Platinum": 15}

# # The sandbox code. It holds the business rules from product_catalog.txt:
#  - 100 points = $1 discount, minimum redemption 500 points
#  - Gold 10% / Platinum 15% tier discount (Silver has none)
#  - Earn 1 / 2 / 5 points per $1 (standard / device / fresh)
_LOYALTY_RULES_CODE = '''
import json

tier_pct = {"Silver": 0, "Gold": 10, "Platinum": 15}.get(tier, 0)
earn_rates = {"standard": 1, "device": 2, "fresh": 5}

# Tier discount comes off the order total
tier_discount_amount = round(order_total * tier_pct / 100, 2)
after_tier = order_total - tier_discount_amount

# 100 points = $1, minimum 500 points, never more than what is left to pay
max_points_by_price = int(after_tier * 100)
points_redeemed = min(loyalty_points, max_points_by_price)
if points_redeemed < 500:
    points_redeemed = 0
points_value = points_redeemed / 100

final_total = round(after_tier - points_value, 2)
points_earned = int(final_total * earn_rates.get(product_category, 1))
remaining_points = loyalty_points - points_redeemed + points_earned

print(json.dumps({
    "points_redeemed": points_redeemed,
    "points_value": round(points_value, 2),
    "tier_discount_pct": tier_pct,
    "tier_discount_amount": tier_discount_amount,
    "final_total": final_total,
    "total_savings": round(order_total - final_total, 2),
    "points_earned": points_earned,
    "remaining_points": remaining_points,
}))
'''

def _read_sandbox_output(response: Dict) -> Dict:
    """Pull the JSON printed by the sandbox out of the Code Interpreter stream."""
    texts = []
    for item in response.get("stream", []):
        result = item.get("result", {})
        structured = result.get("structuredContent", {})
        if isinstance(structured, dict) and structured.get("stdout"):
            texts.append(structured["stdout"])
        for block in result.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text", ""))
    for text in reversed(texts):
        for line in reversed(text.strip().splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                return json.loads(line)
    raise ValueError("No JSON result found in the Code Interpreter output")


@tool
def calculate_loyalty_discount(
    loyalty_points: int,
    tier: str,
    order_total: float,
    product_category: str = "standard",
) -> str:
    """
    Calculate the loyalty discount for a customer order using the
    AgentCore Code Interpreter. Runs exact arithmetic in a secure sandbox.
    Use this whenever a customer asks about loyalty points, tier discounts,
    or the final price of an order.

    Args:
        loyalty_points:   Customer's current points balance
        tier:             Customer tier - Silver, Gold, or Platinum
        order_total:      Order total in USD
        product_category: standard, device, or fresh

    Returns:
        JSON with points_redeemed, tier_discount_pct, final_total, remaining_points
        (and extra details) for the order
    """
    tier = tier.strip().title()
    header = (
        f"loyalty_points = {int(loyalty_points)}\n"
        f"tier = {tier!r}\n"
        f"order_total = {float(order_total)}\n"
        f"product_category = {product_category.strip().lower()!r}\n"
    )
    code = header + _LOYALTY_RULES_CODE

    try:
        with code_session(REGION) as code_client:
            response = code_client.invoke(
                "executeCode",
                {"language": "python", "code": code, "clearContext": True},
            )
            return json.dumps(_read_sandbox_output(response))
    except Exception as e:
        # Fallback: tier-only discount when the Code Interpreter is unavailable
        logger.warning(f"Code Interpreter unavailable, using fallback: {e}")
        pct = TIER_DISCOUNT_PCT.get(tier, 0)
        final_total = round(order_total * (1 - pct / 100), 2)
        return json.dumps({
            "fallback_used": True,
            "points_redeemed": 0,
            "tier_discount_pct": pct,
            "final_total": final_total,
            "remaining_points": loyalty_points,
        })


# ── TODO 8 — Agent Entrypoint ─────────────────────────────────────────────────
SYSTEM_PROMPT = (
    "You are a helpful customer support assistant for an e-commerce platform. "
    "Use the order tracking and refund tools for orders and returns, the "
    "knowledge base for products, policies and loyalty program details, the "
    "loyalty discount calculator for any points or discount math, and the "
    "browser for live web pages. Customer context from earlier conversations "
    "may appear before the customer's message; use it to personalise your reply "
    "(for example their name and communication preferences). "
        "When you report a loyalty discount, always list the points redeemed, "
    "the tier discount percent, the final total and the remaining points. ""Give clear, concise answers based on tool results, and never invent "
    "order data."
)


def _load_gateway_tools(mcp_client: MCPClient) -> list:
    """Load every tool the Gateway exposes (handles paging)."""
    tools = []
    token = ""
    while True:
        kwargs = {"pagination_token": token} if token else {}
        page = mcp_client.list_tools_sync(**kwargs)
        tools.extend(page)
        token = getattr(page, "pagination_token", "")
        if not token:
            break
    return tools


@app.entrypoint
async def invoke(payload, context=""):
    """
    Main handler called by AgentCore for every incoming request.

    Expected payload keys:
      prompt      (str, required) - the customer's message
      customer_id (str, optional) - unique customer identifier
      session_id  (str, optional) - session identifier; generated if absent
    """
    prompt = payload.get("prompt")
    if not prompt:
        return "Error: no prompt was provided."

    customer_id = payload.get("customer_id") or "anonymous"
    session_id = payload.get("session_id") or str(uuid.uuid4())

    memory_hook = MemoryHook(
        actor_id=customer_id,
        session_id=session_id,
        memory_client=memory_client,
        memory_id=MEMORY_ID,
    )

    agentcore_browser = AgentCoreBrowser(region=REGION)
    local_tools = [
        search_knowledge_base,
        calculate_loyalty_discount,
        agentcore_browser.browser,
    ]

    # Connect to the AgentCore Gateway over MCP
    mcp_client = MCPClient(lambda: streamable_http_client(GATEWAY_URL))

    try:
        with mcp_client:
            gateway_tools = _load_gateway_tools(mcp_client)
            agent = Agent(
                model=model,
                tools=local_tools + gateway_tools,
                hooks=[memory_hook],
                system_prompt=SYSTEM_PROMPT,
            )
            result = await agent.invoke_async(prompt)
            return str(result)
    except Exception as e:
        logger.error(f"Agent invocation failed: {e}")
        return f"Sorry, something went wrong while handling your request: {e}"


# ── CLI entry point (do not modify) ──────────────────────────────────────────
def main():
    """Run one invocation from the command line for local testing."""
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", type=str)
    args = parser.parse_args()
    response = asyncio.run(invoke(json.loads(args.payload)))
    print(response)


if __name__ == "__main__":
    app.run()
    # Uncomment the line below and comment app.run() for local CLI testing:
    # main()