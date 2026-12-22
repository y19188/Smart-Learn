"""UTF-8 INI 配置；环境变量优先于文件，路径不依赖工作目录。"""
import configparser
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class MySQLSettings(BaseModel):
    host: str = 'localhost'
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = 'root'
    password: SecretStr = SecretStr('')
    database: str = 'subjects_kg'
    pool_size: int = Field(default=10, ge=1, le=32)
    connection_timeout: int = Field(default=5, gt=0)


class RedisSettings(BaseModel):
    host: str = 'localhost'
    port: int = Field(default=6379, ge=1, le=65535)
    password: SecretStr = SecretStr('')
    db: int = Field(default=0, ge=0)
    timeout_seconds: float = Field(default=5, gt=0)


class LLMSettings(BaseModel):
    model: str = 'deepseek-v4.1-flash-1017'
    dashscope_base_url: str = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    api_key: SecretStr = SecretStr('')
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_tokens: int = Field(default=1500, gt=0)
    timeout_seconds: float = Field(default=60, gt=0)
    max_retries: int = Field(default=2, ge=0)


class RetrievalSettings(BaseModel):
    method: str = 'keyword'
    data_dir: str = 'documents/data'
    keyword_index_path: str = 'data/keyword_index.sqlite3'
    keyword_min_score: float = Field(default=0, ge=0)
    parent_chunk_size: int = Field(default=1200, gt=0)
    child_chunk_size: int = Field(default=300, gt=0)
    chunk_overlap: int = Field(default=50, ge=0)
    retrieval_k: int = Field(default=10, gt=0)
    candidate_m: int = Field(default=3, gt=0)

    @model_validator(mode='after')
    def check_ranges(self):
        if self.method != 'keyword':
            raise ValueError('当前后端只支持 keyword 关键词检索')
        if not self.chunk_overlap < self.child_chunk_size < self.parent_chunk_size:
            raise ValueError('要求 overlap < child_chunk_size < parent_chunk_size')
        if self.candidate_m > self.retrieval_k:
            raise ValueError('candidate_m 不能大于 retrieval_k')
        return self


class AppSettings(BaseModel):
    valid_sources: list[str] = Field(default_factory=lambda: ['ai', 'java', 'test', 'ops', 'bigdata'])
    customer_service_phone: str = '10086'
    max_question_chars: int = Field(default=2000, gt=0, le=2000)
    history_turns: int = Field(default=6, ge=1, le=20)
    rate_limit_per_minute: int = Field(default=20, gt=0)


class LoggerSettings(BaseModel):
    log_file: str = 'logs/app.log'


class Settings(BaseModel):
    mysql: MySQLSettings = Field(default_factory=MySQLSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    app: AppSettings = Field(default_factory=AppSettings)
    logger: LoggerSettings = Field(default_factory=LoggerSettings)


def load_settings(path: str | Path | None = None) -> Settings:
    config_path = Path(path or os.getenv('APP_CONFIG_FILE') or PROJECT_ROOT / 'documents/config.ini')
    parser = configparser.ConfigParser(interpolation=None)
    with config_path.open(encoding='utf-8-sig') as stream:
        parser.read_file(stream)
    data = {}
    aliases = {
        ('llm', 'api_key'): 'DASHSCOPE_API_KEY',
        ('llm', 'dashscope_base_url'): 'DASHSCOPE_BASE_URL',
        ('logger', 'log_file'): 'APP_LOG_FILE',
    }
    for section, field in Settings.model_fields.items():
        model = field.annotation
        values = dict(parser[section]) if parser.has_section(section) else {}
        for name in model.model_fields:
            env_name = aliases.get((section, name), f'{section}_{name}'.upper())
            if env_name in os.environ:
                values[name] = os.environ[env_name]
        if section == 'app' and 'valid_sources' in values:
            values['valid_sources'] = json.loads(values['valid_sources'])
        data[section] = model.model_validate(values)
    return Settings(**data)
