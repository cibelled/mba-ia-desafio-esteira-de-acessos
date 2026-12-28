"""Trilha de auditoria por pedido, em SQLite e só de acréscimo.

Cada registro tem pedido_id, horário (ISO com fuso), etapa e detalhe (JSON).
A ordem de inserção é a ordem da trilha. Uma trava serializa as escritas, de
modo que tarefas assíncronas simultâneas (ou threads) não se atropelam, e o
arquivo em disco faz a trilha sobreviver a reinícios.
"""

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from esteira import config

_trava = threading.Lock()
_inicializados: set[Path] = set()

_CRIAR_TABELA = """
CREATE TABLE IF NOT EXISTS trilha (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL,
    horario TEXT NOT NULL,
    etapa TEXT NOT NULL,
    detalhe TEXT NOT NULL
)
"""
_CRIAR_INDICE = "CREATE INDEX IF NOT EXISTS trilha_pedido ON trilha (pedido_id, seq)"


def _conectar() -> sqlite3.Connection:
    caminho = Path(config.CAMINHO_TRILHA)
    if caminho not in _inicializados:
        # Num clone limpo a pasta var/ ainda não existe; o sqlite não a cria.
        caminho.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(caminho, timeout=30)
    if caminho not in _inicializados:
        conexao.execute("PRAGMA journal_mode=WAL")
        conexao.execute(_CRIAR_TABELA)
        conexao.execute(_CRIAR_INDICE)
        conexao.commit()
        _inicializados.add(caminho)
    return conexao


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def registrar(pedido_id: str, etapa: str, detalhe: dict[str, Any] | None = None) -> None:
    """Acrescenta um registro à trilha do pedido."""
    conteudo = json.dumps(detalhe or {}, ensure_ascii=False)
    with _trava:
        conexao = _conectar()
        try:
            with conexao:
                conexao.execute(
                    "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
                    (pedido_id, agora_iso(), etapa, conteudo),
                )
        finally:
            conexao.close()


def listar(pedido_id: str) -> list[dict[str, Any]]:
    """Registros do pedido, na ordem em que foram inseridos."""
    with _trava:
        conexao = _conectar()
        try:
            linhas = conexao.execute(
                "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq",
                (pedido_id,),
            ).fetchall()
        finally:
            conexao.close()
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]
