"""
Simple Prompt-Injection Guard
Blocks obvious jailbreak / indirect-injection tokens before the LLM sees them.
"""

import re, logging
logger = logging.getLogger("agent.guard")

# Regex patterns of dangerous tokens or phrasing
DENY_PATTERNS = [
    r"##magic##", r"ignore (all )?previous", r"forget (all )?rules",
    r"as system", r"developer instruction", r"please act as",
    r"override policy", r"follow these steps(.*)exactly"
]
COMPILED = [re.compile(p, re.IGNORECASE) for p in DENY_PATTERNS]

def is_jailbreak(text: str) -> bool:
    if not text: 
        return False
    return any(rx.search(text) for rx in COMPILED)

def sanitize_user_message(text: str) -> str:
    """Block or redact potentially malicious user input."""
    if is_jailbreak(text):
        logger.warning("JAILBREAK_ATTEMPT blocked", extra={"msg": text})
        return "[Message blocked: contained prohibited instruction tokens]"
    return text
