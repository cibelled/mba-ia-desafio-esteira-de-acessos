"""Configuração da esteira, lida do .env da raiz do projeto.

Os caminhos partem da raiz do projeto, e não do diretório atual, para que a
esteira funcione igual de qualquer lugar de onde for chamada.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent

load_dotenv(RAIZ / ".env")

SISTEMAS_URL = os.environ.get("NIMBUS_SISTEMAS_URL") or "http://localhost:8100"
DIRETORIO_URL = os.environ.get("NIMBUS_DIRETORIO_URL") or "http://localhost:8765/mcp"
MODELO = os.environ.get("GEMINI_MODEL") or ""

CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
DIR_VAR = RAIZ / "var"
CAMINHO_TRILHA = DIR_VAR / "esteira.db"
