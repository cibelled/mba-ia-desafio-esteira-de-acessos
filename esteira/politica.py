"""Aplicação da política de acessos (dados/politica.json) em código.

O modelo nunca escolhe acesso: a lista de cada pessoa sai daqui, somando os
blocos `todos`, `por_time[time]` e `por_nivel[nivel]`, sem repetir e mantendo
a ordem em que aparecem. O bloco `sensiveis` separa o que exige aprovação.
"""

import json
from pathlib import Path
from typing import Any

from esteira import config

# Cada chave da política corresponde a um sistema da Nimbus.
SISTEMA_POR_CHAVE = {
    "email": "email",
    "times_github": "github",
    "canais": "chat",
    "papeis_nuvem": "nuvem",
}
# O e-mail é um booleano na política; o recurso dele é a própria conta.
RECURSO_EMAIL = "conta"

Acesso = dict[str, str]


class ErroPolitica(ValueError):
    """Time, nível ou bloco que a política não reconhece."""


def carregar_politica(caminho: Path | None = None) -> dict[str, Any]:
    with (caminho or config.CAMINHO_POLITICA).open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _acessos_do_bloco(bloco: dict[str, Any], nome: str) -> list[Acesso]:
    acessos: list[Acesso] = []
    for chave, valor in bloco.items():
        sistema = SISTEMA_POR_CHAVE.get(chave)
        if sistema is None:
            raise ErroPolitica(f"chave desconhecida '{chave}' no bloco {nome} da política")
        if chave == "email":
            if valor:
                acessos.append({"sistema": sistema, "recurso": RECURSO_EMAIL})
            continue
        acessos.extend({"sistema": sistema, "recurso": recurso} for recurso in valor)
    return acessos


def _sem_repetir(acessos: list[Acesso]) -> list[Acesso]:
    vistos: set[tuple[str, str]] = set()
    unicos: list[Acesso] = []
    for acesso in acessos:
        chave = (acesso["sistema"], acesso["recurso"])
        if chave not in vistos:
            vistos.add(chave)
            unicos.append(acesso)
    return unicos


def calcular_acessos(time: str, nivel: str, politica: dict[str, Any] | None = None) -> dict[str, list[Acesso]]:
    """Devolve os acessos do time e do nível, separados em comuns e sensíveis.

    Time ou nível fora da política geram ErroPolitica: nunca uma lista parcial.
    """
    politica = politica if politica is not None else carregar_politica()
    por_time = politica.get("por_time", {})
    por_nivel = politica.get("por_nivel", {})
    if time not in por_time:
        raise ErroPolitica(f"time '{time}' não existe na política; válidos: {', '.join(por_time)}")
    if nivel not in por_nivel:
        raise ErroPolitica(f"nível '{nivel}' não existe na política; válidos: {', '.join(por_nivel)}")

    acessos = _sem_repetir(
        _acessos_do_bloco(politica.get("todos", {}), "todos")
        + _acessos_do_bloco(por_time[time], f"por_time.{time}")
        + _acessos_do_bloco(por_nivel[nivel], f"por_nivel.{nivel}")
    )
    sensiveis = {(a["sistema"], a["recurso"]) for a in _acessos_do_bloco(politica.get("sensiveis", {}), "sensiveis")}
    return {
        "comuns": [a for a in acessos if (a["sistema"], a["recurso"]) not in sensiveis],
        "sensiveis": [a for a in acessos if (a["sistema"], a["recurso"]) in sensiveis],
    }


def times_e_canais_conhecidos(politica: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """Todos os times do GitHub e canais citados em qualquer bloco da política.

    Usado no desligamento, para revogar tudo o que a política poderia ter dado.
    """
    politica = politica if politica is not None else carregar_politica()
    blocos = [
        politica.get("todos", {}),
        *politica.get("por_time", {}).values(),
        *politica.get("por_nivel", {}).values(),
        politica.get("sensiveis", {}),
    ]
    acessos = _sem_repetir([a for bloco in blocos for a in _acessos_do_bloco(bloco, "conhecidos")])
    return {
        "github": [a["recurso"] for a in acessos if a["sistema"] == "github"],
        "chat": [a["recurso"] for a in acessos if a["sistema"] == "chat"],
    }
