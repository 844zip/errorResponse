"""환경변수 설정. 실제 값은 저장소 루트의 .env (Git 제외)에 둔다."""
import os
import re
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def env(name, default=""):
    return os.environ.get(name) or default


OPENAI_API_KEY = env("OPENAI_API_KEY")
OPENAI_MODEL = env("OPENAI_MODEL", "gpt-4.1-mini")
LLM_MODE = env("LLM_MODE", "auto")  # auto | openai | mock
DATA_MODE = env("DATA_MODE", "snapshot")  # snapshot | live
MAX_TOOL_CALLS = int(env("MAX_TOOL_CALLS_PER_AGENT", "5"))
MAX_EXTRA = int(env("MAX_EXTRA_INVESTIGATIONS", "2"))
MAX_LLM_CALLS = int(env("MAX_LLM_CALLS_PER_RUN", "30"))
MAX_COST = float(env("MAX_COST_USD_PER_RUN", "0.50"))
INPUT_PRICE = float(env("LLM_INPUT_COST_PER_1M", "0.40"))
OUTPUT_PRICE = float(env("LLM_OUTPUT_COST_PER_1M", "1.60"))


def llm_mode():
    if LLM_MODE == "auto":
        return "openai" if OPENAI_API_KEY else "mock"
    return LLM_MODE


def redact(text):
    """오류 메시지에 섞인 API 키 조각을 가린다."""
    return re.sub(r"sk-[\w*\-]+", "sk-***", str(text))
