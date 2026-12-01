"""Demo greeting service — deliberately imperfect scan target. Do not deploy.

Intentional problems (see README.md):
  1. Syntax error in greet(): the closing parenthesis is missing.
  2. A FAKE credential is hardcoded below. It is not a real key.
"""

import os

API_KEY = "sk-demo-FAKE0000000000000000notreal"  # intentional: flagged by hardcoded_secrets
GREETING = os.environ.get("DEMO_GREETING", "Hello")


def greet(name: str -> str:  # intentional syntax error: missing ")" after str
    return f"{GREETING}, {name}!"


if __name__ == "__main__":
    print(greet("world"))
