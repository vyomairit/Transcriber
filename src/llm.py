from langchain_aws import ChatBedrockConverse
from .config import Settings

def aws_client_kwargs(settings: Settings) -> dict:
    """Region and credentials shared by every Bedrock client (chat and embeddings)."""
    return {
        "region_name": settings.region_name,
        "aws_access_key_id": settings.aws_access_key_id,
        "aws_secret_access_key": settings.aws_secret_access_key,
        "aws_session_token": settings.aws_session_token,
    }
    
def bedrock_llm(settings: Settings) -> ChatBedrockConverse:
    return ChatBedrockConverse(
        model=settings.llm_model,
        temperature=settings.temperature,
        max_tokens=settings.llm_max_output_tokens,
        **aws_client_kwargs(settings)
    )
    
# Context windows (tokens) of common Bedrock models
_CONTEXT_WINDOWS = (
    ("amazon.nova-micro", 128_000),
    ("amazon.nova-lite", 300_000),
    ("amazon.nova-pro", 300_000),
    ("amazon.nova-premier", 1_000_000),
)

# Unknown model: assume a modest window so long transcripts fall back to map-reduce
_DEFAULT_CONTEXT_WINDOW = 32_000

def context_window(settings: Settings) -> int:
    if settings.llm_context_tokens:
        return settings.llm_context_tokens
    model = settings.llm_model.lower()
    
    for key, tokens in _CONTEXT_WINDOWS:
        if key in model:
            return tokens
    return _DEFAULT_CONTEXT_WINDOW

def estimate_tokens(text: str) -> int:
    return len(text) // 4 + 1

_PROMPT_SLACK_TOKENS = 1_000

def prompt_budget(settings: Settings) -> int:
        return max(2_000, context_window(settings) - settings.llm_max_output_tokens - _PROMPT_SLACK_TOKENS) 