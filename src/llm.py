from langchain_aws import ChatBedrockConverse

from .config import Settings


def aws_client_kwargs(settings: Settings) -> dict:
    """Region and credentials shared by every Bedrock client (chat and embeddings).

    pydantic-settings reads .env into Settings but does NOT export it to os.environ,
    so boto3 would never see keys that live only in .env. Pass them explicitly; when
    unset, boto3 falls back to its default chain (env vars, ~/.aws, IAM role).
    """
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
        **aws_client_kwargs(settings),
    )


# Context windows (tokens) of common Bedrock models, matched by substring so
# cross-region inference profiles like "us.amazon.nova-micro-v1:0" work too.
# First match wins, so more specific keys come first.
_CONTEXT_WINDOWS = (
    ("amazon.nova-micro", 128_000),
    ("amazon.nova-lite", 300_000),
    ("amazon.nova-pro", 300_000),
    ("amazon.nova-premier", 1_000_000),
    ("anthropic.claude", 200_000),
    ("meta.llama3", 128_000),
)
# Unknown model: assume a modest window so long transcripts fall back to map-reduce
# rather than overflowing the model.
_DEFAULT_CONTEXT_WINDOW = 32_000


def context_window(settings: Settings) -> int:
    """Context window of the configured Bedrock model, in tokens.

    LLM_CONTEXT_TOKENS overrides the lookup, e.g. for a model not listed above.
    """
    if settings.llm_context_tokens:
        return settings.llm_context_tokens
    model = settings.llm_model.lower()
    for key, tokens in _CONTEXT_WINDOWS:
        if key in model:
            return tokens
    return _DEFAULT_CONTEXT_WINDOW
