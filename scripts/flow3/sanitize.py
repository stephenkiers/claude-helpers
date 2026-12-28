"""Text rewrites that must run before issue text leaves this machine. A leaf module: it imports nothing from flow3,
so human_steps and the steps can both use it without an import cycle."""

import re


def sanitize_body(text: str) -> str:
    """
    Sanitize text by removing @mentions and closing keywords so they won't be evaluated by the provider.
    This prevents inadvertent issue closing or mentions when the body is shared in an issue.

    - Neutralizes @mentions by replacing @ with [at]
    - Removes closing keywords (fixes, closes, resolves, etc.) followed by issue number (#digit)
    """
    if not text:
        return text
    # Neutralize @mentions by replacing @ with [at]
    text = re.sub(r"@(\w+)", r"[at]\1", text)
    # Remove closing keywords: fixes, closes, resolves followed by #number
    text = re.sub(r"(?i)\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)\s+#\d+", "", text)
    return text
