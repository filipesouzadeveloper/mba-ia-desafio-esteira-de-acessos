"""Configuração da esteira, lida do ambiente (arquivo .env na raiz do projeto)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# O ADK/google-genai usa a chave do Google AI Studio, e não o Vertex AI.
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
NIMBUS_SISTEMAS_URL = os.environ.get("NIMBUS_SISTEMAS_URL", "http://127.0.0.1:8100").rstrip("/")
NIMBUS_DIRETORIO_URL = os.environ.get("NIMBUS_DIRETORIO_URL", "http://127.0.0.1:8765/mcp")
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
PASTA_VAR = RAIZ / "var"
# Pedidos e trilha de auditoria.
CAMINHO_BANCO = Path(os.environ.get("ESTEIRA_BANCO", PASTA_VAR / "esteira.db"))
# Sessões e eventos do ADK (DatabaseSessionService), em arquivo separado.
CAMINHO_SESSOES = Path(os.environ.get("ESTEIRA_SESSOES", PASTA_VAR / "sessoes.db"))
API_HOST = os.environ.get("ESTEIRA_HOST", "127.0.0.1")
API_PORTA = int(os.environ.get("ESTEIRA_PORTA", "8000"))
