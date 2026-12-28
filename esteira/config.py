"""Configuração da esteira, lida do .env da raiz do projeto.

Os caminhos partem da raiz do projeto, e não do diretório atual, para que a
esteira funcione igual de qualquer lugar de onde for chamada.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent

load_dotenv(RAIZ / ".env")

# 127.0.0.1 e não localhost: no Windows, localhost tenta IPv6 antes e cada
# conexão perde cerca de 2 s até cair no IPv4 em que os serviços escutam.
SISTEMAS_URL = os.environ.get("NIMBUS_SISTEMAS_URL") or "http://127.0.0.1:8100"
DIRETORIO_URL = os.environ.get("NIMBUS_DIRETORIO_URL") or "http://127.0.0.1:8765/mcp"
MODELO = os.environ.get("GEMINI_MODEL") or ""

CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
DIR_VAR = RAIZ / "var"
CAMINHO_TRILHA = DIR_VAR / "esteira.db"
CAMINHO_SESSOES = DIR_VAR / "sessoes.db"
