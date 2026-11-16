"""Optional LangSmith tracing. On only when LANGSMITH_API_KEY is set (and
LANGSMITH_TRACING isn't "false"). Traces include full prompts and tool inputs and
outputs, so uploaded document text is sent to LangSmith too."""

import os

from dotenv import dotenv_values


def configure_langsmith(project: str = "eventpilot") -> bool:
    """Export LangSmith settings from .env to the environment, where LangChain reads them.
    Returns True when tracing is on."""
    file_values = dotenv_values(".env")
    key = os.environ.get("LANGSMITH_API_KEY") or file_values.get("LANGSMITH_API_KEY")
    switch = (os.environ.get("LANGSMITH_TRACING") or file_values.get("LANGSMITH_TRACING") or "").lower()
    if not key or switch == "false":
        return False  # write nothing: without a key LangChain doesn't trace anyway
    os.environ["LANGSMITH_API_KEY"] = key
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ.setdefault("LANGSMITH_PROJECT", file_values.get("LANGSMITH_PROJECT") or project)
    return True
