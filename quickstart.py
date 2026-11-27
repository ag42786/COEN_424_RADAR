"""Smoke test for the SDK + tool wiring.

Uses check_registration because it is the one tool that needs no API key, so a
failure here is always the SDK, the key, or the network - never a missing
third-party credential. For the real thing, see agent.py.
"""

import anthropic
from dotenv import load_dotenv

from tools import check_registration

load_dotenv()

client = anthropic.Anthropic()

runner = client.beta.messages.tool_runner(
    model="claude-sonnet-5",
    max_tokens=2000,
    tools=[check_registration],
    messages=[
        {
            "role": "user",
            "content": "Is example.com registered, and how old is it?",
        }
    ],
)

for message in runner:
    for block in message.content:
        if block.type == "tool_use":
            print(f"[tool] {block.name}({block.input})")
        elif block.type == "text" and block.text.strip():
            print(block.text.strip())
