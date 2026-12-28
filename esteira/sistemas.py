"""Clientes dos quatro sistemas da Nimbus: e-mail, GitHub, chat e nuvem.

Cada função faz uma única passada sobre os recursos e lança FalhaTransitoria
ou FalhaPermanente quando algo dá errado. Não há laço de repetição aqui: quem
repete é a política de retentativa do nó do workflow. Por isso cada função é
segura para ser chamada de novo depois de uma falha:

- antes de cada escrita há uma consulta (GET); conceder não escreve o que já
  existe e revogar não escreve o que já não existe;
- dentro de um mesmo sistema, uma escrita por vez;
- o chat recebe Idempotency-Key estável; a nuvem, que não tem chave, depende
  só da consulta por e-mail antes de cada tentativa.

Toda chamada HTTP, inclusive as que falharam, vai para a trilha do pedido na
etapa "chamada_sistema". A trilha também resolve o caso "gravou e respondeu
erro": se este pedido já tentou escrever o recurso e a consulta mostra o efeito,
o resultado é criado (ou revogado), e não ja_existia (ou nao_existia).
"""

import asyncio
import weakref
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from esteira import config, trilha
from esteira.politica import times_e_canais_conhecidos

ETAPA_CHAMADA = "chamada_sistema"
TIMEOUT_SEGUNDOS = 30.0

CRIADO = "criado"
JA_EXISTIA = "ja_existia"
REVOGADO = "revogado"
NAO_EXISTIA = "nao_existia"
CONSULTADO = "consultado"

METODOS_CONCEDER = ("POST", "PUT")
METODOS_REVOGAR = ("DELETE",)

Resultado = dict[str, str]
# Mapa de status esperado para o resultado registrado na trilha. O valor pode
# ser fixo ou calculado a partir da resposta (o GitHub diz no corpo se já era membro).
Esperados = dict[int, str | Callable[[httpx.Response], str]]


class FalhaSistema(Exception):
    """Falha ao falar com um sistema da Nimbus."""


class FalhaTransitoria(FalhaSistema):
    """5xx, timeout ou erro de conexão: vale tentar de novo."""


class FalhaPermanente(FalhaSistema):
    """Resposta 4xx inesperada: tentar de novo não resolve."""


# Uma trava por sistema e por laço de eventos, para uma escrita por vez em cada sistema.
_travas: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


def _trava(sistema: str) -> asyncio.Lock:
    por_sistema = _travas.setdefault(asyncio.get_running_loop(), {})
    return por_sistema.setdefault(sistema, asyncio.Lock())


def _cliente() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=config.SISTEMAS_URL, timeout=TIMEOUT_SEGUNDOS)


def _segmento(valor: str) -> str:
    return quote(valor, safe="@")


async def _chamar(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    sistema: str,
    email: str,
    metodo: str,
    caminho: str,
    recurso: str,
    esperados: Esperados,
    extra: dict[str, Any] | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """Faz uma chamada HTTP, registra na trilha e traduz a falha em exceção."""
    detalhe: dict[str, Any] = {"sistema": sistema, "metodo": metodo, "recurso": recurso, "email": email}
    detalhe.update(extra or {})

    def registrar(status: int | None, resultado: str) -> None:
        trilha.registrar(pedido_id, ETAPA_CHAMADA, {**detalhe, "status": status, "resultado": resultado})

    try:
        resposta = await cliente.request(metodo, caminho, **kwargs)
    except httpx.TimeoutException as erro:
        registrar(None, "timeout")
        raise FalhaTransitoria(f"{sistema}: tempo esgotado em {metodo} {caminho}") from erro
    except httpx.TransportError as erro:
        registrar(None, "erro_conexao")
        raise FalhaTransitoria(f"{sistema}: erro de conexão em {metodo} {caminho}: {erro}") from erro

    status = resposta.status_code
    if status in esperados:
        resultado = esperados[status]
        registrar(status, resultado if isinstance(resultado, str) else resultado(resposta))
        return resposta
    if status >= 500:
        registrar(status, "falha_transitoria")
        raise FalhaTransitoria(f"{sistema}: {metodo} {caminho} respondeu {status}")
    registrar(status, "falha_permanente")
    raise FalhaPermanente(f"{sistema}: {metodo} {caminho} respondeu {status}: {resposta.text}")


def _recursos_tentados(pedido_id: str, sistema: str, email: str, metodos: tuple[str, ...]) -> list[str]:
    """Recursos que este pedido já tentou escrever no sistema, segundo a trilha, em ordem."""
    recursos: list[str] = []
    for registro in trilha.listar(pedido_id):
        if registro["etapa"] != ETAPA_CHAMADA:
            continue
        d = registro["detalhe"]
        if d["sistema"] == sistema and d["email"] == email and d["metodo"] in metodos and d["recurso"] not in recursos:
            recursos.append(d["recurso"])
    return recursos


def _ja_tentou(pedido_id: str, sistema: str, email: str, recurso: str, metodos: tuple[str, ...]) -> bool:
    """Diz se este pedido já tentou escrever o recurso, segundo a trilha."""
    return recurso in _recursos_tentados(pedido_id, sistema, email, metodos)


def _resultado(sistema: str, recurso: str, resultado: str) -> Resultado:
    return {"sistema": sistema, "recurso": recurso, "resultado": resultado}


async def _conceder_por_recurso(
    pedido_id: str,
    sistema: str,
    email: str,
    recursos: list[str],
    existe: Callable[[httpx.AsyncClient, str], Awaitable[bool]],
    escrever: Callable[[httpx.AsyncClient, str], Awaitable[bool]],
) -> list[Resultado]:
    """Para cada recurso: consulta; se não existe, escreve. `escrever` diz se criou."""
    resultados = []
    async with _trava(sistema), _cliente() as cliente:
        for recurso in recursos:
            tentou_antes = _ja_tentou(pedido_id, sistema, email, recurso, METODOS_CONCEDER)
            if await existe(cliente, recurso):
                resultado = CRIADO if tentou_antes else JA_EXISTIA
            else:
                criou = await escrever(cliente, recurso)
                resultado = CRIADO if criou or tentou_antes else JA_EXISTIA
            resultados.append(_resultado(sistema, recurso, resultado))
    return resultados


async def _revogar_por_recurso(
    pedido_id: str,
    sistema: str,
    email: str,
    recursos: list[str],
    existe: Callable[[httpx.AsyncClient, str], Awaitable[bool]],
    remover: Callable[[httpx.AsyncClient, str], Awaitable[bool]],
) -> list[Resultado]:
    """Para cada recurso: consulta; se existe, remove. `remover` diz se removeu."""
    resultados = []
    async with _trava(sistema), _cliente() as cliente:
        for recurso in recursos:
            tentou_antes = _ja_tentou(pedido_id, sistema, email, recurso, METODOS_REVOGAR)
            if await existe(cliente, recurso):
                removeu = await remover(cliente, recurso)
                resultado = REVOGADO if removeu or tentou_antes else NAO_EXISTIA
            else:
                resultado = REVOGADO if tentou_antes else NAO_EXISTIA
            resultados.append(_resultado(sistema, recurso, resultado))
    return resultados


# E-mail: 409 no POST é conta existente; 404 no DELETE é conta já removida.


def _funcoes_email(pedido_id: str, email: str):
    async def existe(cliente: httpx.AsyncClient, recurso: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "email", email, "GET", "/email/contas", recurso, {200: CONSULTADO}
        )
        return email in resposta.json()["contas"]

    async def criar(cliente: httpx.AsyncClient, recurso: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "email", email, "POST", "/email/contas", recurso,
            {201: CRIADO, 409: JA_EXISTIA}, json={"email": email},
        )
        return resposta.status_code == 201

    async def remover(cliente: httpx.AsyncClient, recurso: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "email", email, "DELETE", f"/email/contas/{_segmento(email)}", recurso,
            {204: REVOGADO, 404: NAO_EXISTIA},
        )
        return resposta.status_code == 204

    return existe, criar, remover


async def conceder_email(pedido_id: str, email: str, recursos: list[str]) -> list[Resultado]:
    existe, criar, _ = _funcoes_email(pedido_id, email)
    return await _conceder_por_recurso(pedido_id, "email", email, recursos, existe, criar)


async def revogar_email(pedido_id: str, email: str, recursos: list[str]) -> list[Resultado]:
    existe, _, remover = _funcoes_email(pedido_id, email)
    return await _revogar_por_recurso(pedido_id, "email", email, recursos, existe, remover)


# GitHub: PUT e DELETE idempotentes; o recurso é o time.


def _funcoes_github(pedido_id: str, email: str):
    def caminho_membro(time: str) -> str:
        return f"/github/times/{_segmento(time)}/membros/{_segmento(email)}"

    async def existe(cliente: httpx.AsyncClient, time: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "github", email, "GET", f"/github/times/{_segmento(time)}/membros", time,
            {200: CONSULTADO},
        )
        return email in resposta.json()["membros"]

    async def adicionar(cliente: httpx.AsyncClient, time: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "github", email, "PUT", caminho_membro(time), time,
            {200: lambda r: JA_EXISTIA if r.json().get("ja_era_membro") else CRIADO},
        )
        return not resposta.json().get("ja_era_membro")

    async def remover(cliente: httpx.AsyncClient, time: str) -> bool:
        await _chamar(cliente, pedido_id, "github", email, "DELETE", caminho_membro(time), time, {204: REVOGADO})
        return True

    return existe, adicionar, remover


async def conceder_github(pedido_id: str, email: str, recursos: list[str]) -> list[Resultado]:
    existe, adicionar, _ = _funcoes_github(pedido_id, email)
    return await _conceder_por_recurso(pedido_id, "github", email, recursos, existe, adicionar)


async def revogar_github(pedido_id: str, email: str, recursos: list[str] | None = None) -> list[Resultado]:
    """Sem recursos, percorre todos os times do GitHub citados na política."""
    existe, _, remover = _funcoes_github(pedido_id, email)
    times = recursos if recursos is not None else times_e_canais_conhecidos()["github"]
    return await _revogar_por_recurso(pedido_id, "github", email, times, existe, remover)


# Chat: o POST duplica sem chave, então vai sempre com Idempotency-Key estável.


def _funcoes_chat(pedido_id: str, email: str):
    def caminho_membros(canal: str) -> str:
        return f"/chat/canais/{_segmento(canal)}/membros"

    async def existe(cliente: httpx.AsyncClient, canal: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "chat", email, "GET", caminho_membros(canal), canal, {200: CONSULTADO}
        )
        return any(r["email"] == email for r in resposta.json()["registros"])

    async def adicionar(cliente: httpx.AsyncClient, canal: str) -> bool:
        resposta = await _chamar(
            cliente, pedido_id, "chat", email, "POST", caminho_membros(canal), canal,
            {201: CRIADO, 200: JA_EXISTIA},
            json={"email": email}, headers={"Idempotency-Key": f"{pedido_id}:{canal}:{email}"},
        )
        return resposta.status_code == 201

    async def remover(cliente: httpx.AsyncClient, canal: str) -> bool:
        await _chamar(
            cliente, pedido_id, "chat", email, "DELETE", f"{caminho_membros(canal)}/{_segmento(email)}", canal,
            {204: REVOGADO},
        )
        return True

    return existe, adicionar, remover


async def conceder_chat(pedido_id: str, email: str, recursos: list[str]) -> list[Resultado]:
    existe, adicionar, _ = _funcoes_chat(pedido_id, email)
    return await _conceder_por_recurso(pedido_id, "chat", email, recursos, existe, adicionar)


async def revogar_chat(pedido_id: str, email: str, recursos: list[str] | None = None) -> list[Resultado]:
    """Sem recursos, percorre todos os canais citados na política."""
    existe, _, remover = _funcoes_chat(pedido_id, email)
    canais = recursos if recursos is not None else times_e_canais_conhecidos()["chat"]
    return await _revogar_por_recurso(pedido_id, "chat", email, canais, existe, remover)


# Nuvem: sem chave de idempotência; a proteção é o GET por e-mail antes de cada tentativa.


async def _atribuicoes_nuvem(cliente: httpx.AsyncClient, pedido_id: str, email: str, recurso: str) -> list[dict]:
    resposta = await _chamar(
        cliente, pedido_id, "nuvem", email, "GET", "/nuvem/papeis", recurso, {200: CONSULTADO},
        params={"email": email},
    )
    return [a for a in resposta.json()["atribuicoes"] if a["email"] == email]


async def conceder_nuvem(pedido_id: str, email: str, recursos: list[str]) -> list[Resultado]:
    async def existe(cliente: httpx.AsyncClient, papel: str) -> bool:
        atribuicoes = await _atribuicoes_nuvem(cliente, pedido_id, email, papel)
        return any(a["papel"] == papel for a in atribuicoes)

    async def atribuir(cliente: httpx.AsyncClient, papel: str) -> bool:
        await _chamar(
            cliente, pedido_id, "nuvem", email, "POST", "/nuvem/papeis", papel, {201: CRIADO},
            json={"email": email, "papel": papel},
        )
        return True

    return await _conceder_por_recurso(pedido_id, "nuvem", email, recursos, existe, atribuir)


async def revogar_nuvem(pedido_id: str, email: str, recursos: list[str] | None = None) -> list[Resultado]:
    """Remove por id todas as atribuições do e-mail, inclusive papéis fora da política.

    `recursos` só acrescenta ao retorno papéis esperados que já não existiam.
    """
    papeis: list[str] = list(recursos or [])
    # Papéis que uma passada anterior já removeu (e respondeu erro) não aparecem
    # mais na consulta, mas continuam no retorno.
    for papel in _recursos_tentados(pedido_id, "nuvem", email, METODOS_REVOGAR):
        if papel not in papeis:
            papeis.append(papel)
    removidos: set[str] = set()
    async with _trava("nuvem"), _cliente() as cliente:
        # Uma consulta antes de cada remoção; termina quando o e-mail não tem mais atribuições.
        while atribuicoes := await _atribuicoes_nuvem(cliente, pedido_id, email, "*"):
            for atribuicao in atribuicoes:
                if atribuicao["papel"] not in papeis:
                    papeis.append(atribuicao["papel"])
            atribuicao = atribuicoes[0]
            if atribuicao["id"] in removidos:
                raise FalhaPermanente(f"nuvem: atribuição {atribuicao['id']} continua listada depois de removida")
            await _chamar(
                cliente, pedido_id, "nuvem", email, "DELETE", f"/nuvem/papeis/{_segmento(atribuicao['id'])}",
                atribuicao["papel"], {204: REVOGADO, 404: NAO_EXISTIA}, extra={"id": atribuicao["id"]},
            )
            removidos.add(atribuicao["id"])

    # Aqui o e-mail já não tem atribuição: o papel foi revogado se este pedido tentou
    # removê-lo (nesta passada ou numa anterior que gravou e respondeu erro).
    return [
        _resultado("nuvem", papel, REVOGADO if _ja_tentou(pedido_id, "nuvem", email, papel, METODOS_REVOGAR)
                   else NAO_EXISTIA)
        for papel in papeis
    ]


CONCEDER = {
    "email": conceder_email,
    "github": conceder_github,
    "chat": conceder_chat,
    "nuvem": conceder_nuvem,
}

REVOGAR = {
    "email": revogar_email,
    "github": revogar_github,
    "chat": revogar_chat,
    "nuvem": revogar_nuvem,
}
