from functools import lru_cache
from typing import Optional

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
    
    whisper_model_size: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_beam_size: int = 5
    vad_filter: bool = True
    
    max_audio_seconds: int = 40*60
    max_upload_mb: int = 40
    
    llm_model: str = "us.amazon.nova-micro-v1:0"
    region_name: str = Field("us-east-1", validation_alias=AliasChoices("region_name", "AWS_DEFAULT_REGION"))
    # Bedrock embedding model; Titan Text Embeddings V2 outputs 1024/512/256 dims (default 1024).
    embed_model: str = "amazon.titan-embed-text-v2:0"
    embed_dimensions: Optional[int] = None
    # Context window of llm_model in tokens; None = look it up from the model id (src/llm.py).
    llm_context_tokens: Optional[int] = None
    temperature: float = 0.2
    
    enable_rag: bool = True
    chunk_target_chars: int = 1200
    chunk_overlap_chars: int = 150
    retriever_top_k: int = 4

    # Drop a job's in-memory embeddings after this long unused (0 = only on clear/shutdown).
    index_idle_minutes: int = 60

    # Reply length cap; also reserved out of the context window when budgeting prompts.
    llm_max_output_tokens: int = 4096
    # When a prompt exceeds the window, older chat turns are summarized and this many of the
    # most recent messages stay verbatim (see src/context.py).
    history_recent_turns: int = 4
    
    upload_dir: str = "./tmp/uploads"
    
    db_path: str = "./tmp/jobs.db"

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    
    # Live RAGAS evaluation of answers (GET /evaluations/{ask_id}); scored by Bedrock.
    enable_evaluation: bool = True
    eval_llm_model: Optional[str] = None      # judge model; None = llm_model
    eval_timeout_seconds: int = 90            # per metric
    eval_answer_relevancy_strictness: int = 3  # questions generated per answer (more = steadier, costlier)

    # Optional: when unset, boto3's default credential chain is used (env, ~/.aws, IAM role).
    aws_access_key_id: Optional[SecretStr] = None
    aws_secret_access_key: Optional[SecretStr] = None
    aws_session_token: Optional[SecretStr] = None
    
@lru_cache
def get_settings() -> Settings:
    return Settings()