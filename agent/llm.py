from langchain_core.language_models import BaseChatModel

from agent.config import AgentSettings


def get_chat_model(settings: AgentSettings) -> BaseChatModel:
    """Build the chat model from LLM_PROVIDER / LLM_MODEL. Keys come from .env, never code.

    No temperature for Claude: current Claude models (Sonnet 5.5, Haiku 5.5, ...) reject
    non-default sampling params with a 400, so the spec's "temperature 0" isn't possible.
    Plan consistency comes from schema-constrained output + validate_plan instead.
    Thinking is on by default on these models and shares the max_tokens budget.
    """
    if settings.llm_provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        if settings.anthropic_api_key is None:
            raise RuntimeError("ANTHROPIC_API_KEY is not set in .env")
        return ChatAnthropic(
            model=settings.llm_model,
            api_key=settings.anthropic_api_key,
            max_tokens=16000,
        )

    from langchain_openai import ChatOpenAI

    if settings.openai_api_key is None:
        raise RuntimeError("OPENAI_API_KEY is not set in .env")
    return ChatOpenAI(model=settings.llm_model, api_key=settings.openai_api_key, temperature=0)
