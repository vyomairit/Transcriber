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
    
    log_dir: str = "logs"
    log_level: str = "INFO"

    whisper_model_size: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_beam_size: int = 5
    vad_filter: bool = True
    
    max_audio_seconds: int = 60*60
    max_upload_mb: int = 100
    
    llm_model: str = "us.amazon.nova-micro-v1:0"
    region_name: str = Field("us-east-1", validation_alias=AliasChoices("region_name", "AWS_DEFAULT_REGION"))
    
    embed_model: str = "amazon.titan-embed-text-v2:0"
    embed_dimensions: Optional[int] = None
    
    llm_context_tokens: Optional[int] = None
    temperature: float = 0.2
    
    enable_rag: bool = True
    chunk_target_chars: int = 1200
    chunk_overlap_chars: int = 150
    retriever_top_k: int = 4
    
    index_idle_minutes: int = 60
    llm_max_output_tokens: int = 4096
    
    history_recent_turns: int = 10
    
    upload_dir: str = "./tmp/uploads"
    db_path: str = "./tmp/jobs.db"
        
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    
    aws_access_key_id: Optional[SecretStr] = None
    aws_secret_access_key: Optional[SecretStr] = None
    aws_session_token: Optional[SecretStr] = None
    
    enable_evaluation: bool = True
    eval_llm_model: Optional[str] = None      
    eval_timeout_seconds: int = 90            
    eval_answer_relevancy_strictness: int = 3

@lru_cache
def get_settings() -> Settings:
    return Settings()