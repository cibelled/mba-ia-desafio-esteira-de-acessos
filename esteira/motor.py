"""Motor da esteira: App + Runner do ADK com sessões persistidas em SQLite.

O id do pedido é o id da sessão do ADK, criado antes da execução para existir
mesmo se ela falhar. Uma pendência é uma chamada adk_request_input sem resposta
na sessão; o id da pendência é o interrupt_id. Como as sessões ficam em
var/sessoes.db, um Runner novo (por exemplo depois de reiniciar a API)
encontra a pendência e retoma o workflow de onde parou.

Cada pedido tem uma trava: executar, responder e consultar o mesmo pedido
esperam a execução em curso. Por isso duas respostas simultâneas à mesma
pendência não rodam juntas: a segunda encontra a pendência já respondida.

Se as tentativas de um nó se esgotam, run_async lança a exceção. O motor a
registra na trilha (etapa erro_execucao) e a deixa subir; a partir daí o
pedido aparece como "falhou".
"""

import asyncio
from pathlib import Path
from typing import Any

from google.adk.apps import App
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from esteira import config, trilha
from esteira.fluxo import SISTEMAS, montar_workflow
from esteira.plugin import PEDIR_ENTRADA, PluginTrilha, nome_do_no
from esteira.sistemas import CRIADO, ETAPA_CHAMADA, REVOGADO

NOME_APP = "esteira"
USUARIO = "rh"
NOS_FINAIS = ("concluir_admissao", "concluir_desligamento")
NOS_DE_SISTEMA = ("conceder_", "sensivel_", "revogar_")
ETAPA_ERRO = "erro_execucao"


class PedidoInexistente(LookupError):
    """Não há sessão com esse id."""


class PendenciaInexistente(LookupError):
    """O pedido não tem pendência aberta com esse id."""


class RespostaInvalida(ValueError):
    """A resposta não tem o formato que o tipo da pendência exige."""


def _pendencias_abertas(eventos: list[Any]) -> list[dict[str, Any]]:
    """Chamadas adk_request_input sem resposta, na ordem em que foram feitas."""
    respondidas = {r.id for e in eventos for r in e.get_function_responses()}
    abertas = []
    for evento in eventos:
        for chamada in evento.get_function_calls():
            if chamada.name == PEDIR_ENTRADA and chamada.id not in respondidas:
                argumentos = chamada.args or {}
                payload = dict(argumentos.get("payload") or {})
                abertas.append(
                    {
                        "id": chamada.id,
                        "tipo": payload.pop("tipo", None),
                        "mensagem": argumentos.get("message"),
                        **payload,
                        "_invocation_id": evento.invocation_id,
                    }
                )
    return abertas


def _saida_final(eventos: list[Any]) -> dict[str, Any] | None:
    for evento in reversed(eventos):
        if nome_do_no(evento) in NOS_FINAIS and isinstance(evento.output, dict):
            return evento.output
    return None


def _acessos_parciais(eventos: list[Any], registros: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """O que já foi feito: saídas dos nós de sistema concluídos e escritas bem-sucedidas da trilha."""
    feitos: dict[str, set[tuple[str, str]]] = {CRIADO: set(), REVOGADO: set()}
    for evento in eventos:
        no = nome_do_no(evento) or ""
        if no.startswith(NOS_DE_SISTEMA) and isinstance(evento.output, dict):
            for r in evento.output.get("resultados", []):
                if r["resultado"] in feitos:
                    feitos[r["resultado"]].add((r["sistema"], r["recurso"]))
    for registro in registros:
        detalhe = registro["detalhe"]
        if registro["etapa"] == ETAPA_CHAMADA and detalhe.get("resultado") in feitos:
            feitos[detalhe["resultado"]].add((detalhe["sistema"], detalhe["recurso"]))

    def ordenar(itens: set[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"sistema": s, "recurso": r} for s, r in sorted(itens, key=lambda a: (SISTEMAS.index(a[0]), a[1]))]

    return {"criados": ordenar(feitos[CRIADO]), "revogados": ordenar(feitos[REVOGADO])}


def validar_resposta(tipo: str | None, resposta: Any) -> None:
    """dado_faltante exige {"texto": "..."} não vazio; aprovacao exige {"aprovado": true|false}."""
    if not isinstance(resposta, dict):
        raise RespostaInvalida("a resposta precisa ser um objeto JSON")
    if tipo == "aprovacao":
        if not isinstance(resposta.get("aprovado"), bool):
            raise RespostaInvalida('a resposta de uma aprovação é {"aprovado": true} ou {"aprovado": false}')
        return
    texto = resposta.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise RespostaInvalida('a resposta de um dado faltante é {"texto": "..."} com texto não vazio')


class Motor:
    def __init__(self, modelo: str | BaseLlm | None = None, caminho_sessoes: Path | None = None) -> None:
        caminho = Path(caminho_sessoes or config.CAMINHO_SESSOES)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self.sessoes = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{caminho.as_posix()}")
        self.app = App(name=NOME_APP, root_agent=montar_workflow(modelo), plugins=[PluginTrilha()])
        self.runner = Runner(app=self.app, session_service=self.sessoes)
        self._travas: dict[str, asyncio.Lock] = {}

    async def fechar(self) -> None:
        await self.runner.close()

    def _trava(self, pedido_id: str) -> asyncio.Lock:
        return self._travas.setdefault(pedido_id, asyncio.Lock())

    async def _sessao(self, pedido_id: str) -> Any:
        sessao = await self.sessoes.get_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        if sessao is None:
            raise PedidoInexistente(pedido_id)
        return sessao

    async def existe(self, pedido_id: str) -> bool:
        try:
            await self._sessao(pedido_id)
            return True
        except PedidoInexistente:
            return False

    async def _rodar(self, pedido_id: str, mensagem: types.Content, invocation_id: str | None = None) -> None:
        try:
            async for _ in self.runner.run_async(
                user_id=USUARIO, session_id=pedido_id, new_message=mensagem, invocation_id=invocation_id
            ):
                pass
        except Exception as erro:
            trilha.registrar(pedido_id, ETAPA_ERRO, {"erro": type(erro).__name__, "mensagem": str(erro)[:500]})
            raise

    async def criar(self, texto: str) -> str:
        """Cria o pedido (a sessão) sem executar nada."""
        sessao = await self.sessoes.create_session(app_name=NOME_APP, user_id=USUARIO)
        return sessao.id

    async def executar(self, pedido_id: str, texto: str) -> None:
        """Roda o pedido até concluir ou até parar esperando uma resposta humana."""
        async with self._trava(pedido_id):
            await self._rodar(pedido_id, types.Content(role="user", parts=[types.Part(text=texto)]))

    async def iniciar(self, texto: str) -> tuple[str, dict[str, Any]]:
        pedido_id = await self.criar(texto)
        await self.executar(pedido_id, texto)
        return pedido_id, await self.consultar(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: Any) -> dict[str, Any]:
        """Valida e entrega a resposta à pendência aberta, retomando o workflow.

        Ordem das verificações: pedido inexistente, pendência que não está
        aberta, formato errado para o tipo. Uma resposta inválida não consome
        a pendência.
        """
        async with self._trava(pedido_id):
            sessao = await self._sessao(pedido_id)
            abertas = [] if self._falhou(pedido_id) else _pendencias_abertas(sessao.events)
            pendencia = next((p for p in abertas if p["id"] == pendencia_id), None)
            if pendencia is None:
                raise PendenciaInexistente(pendencia_id)
            validar_resposta(pendencia["tipo"], resposta)
            mensagem = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=pendencia_id, name=PEDIR_ENTRADA, response=resposta
                        )
                    )
                ],
            )
            await self._rodar(pedido_id, mensagem, invocation_id=pendencia["_invocation_id"])
            return await self._consultar(pedido_id)

    async def consultar(self, pedido_id: str) -> dict[str, Any]:
        """Situação do pedido, depois de esperar a execução em curso."""
        async with self._trava(pedido_id):
            return await self._consultar(pedido_id)

    @staticmethod
    def _falhou(pedido_id: str) -> bool:
        return any(r["etapa"] == ETAPA_ERRO for r in trilha.listar(pedido_id))

    async def _consultar(self, pedido_id: str) -> dict[str, Any]:
        sessao = await self._sessao(pedido_id)
        registros = trilha.listar(pedido_id)
        falhou = any(r["etapa"] == ETAPA_ERRO for r in registros)
        abertas = [] if falhou else _pendencias_abertas(sessao.events)
        final = None if falhou else _saida_final(sessao.events)
        if abertas:
            situacao = "aguardando_resposta"
        elif final is not None:
            situacao = "concluido"
        else:
            # Sem pendência e sem saída final, fora de uma execução (a trava
            # garante isso): a execução morreu no meio.
            situacao = "falhou"
        pendencia = {k: v for k, v in abertas[0].items() if not k.startswith("_")} if abertas else None
        return {
            "pedido_id": pedido_id,
            "situacao": situacao,
            "pendencia": pendencia,
            "pedido": sessao.state.get("pedido"),
            "acessos": final or _acessos_parciais(sessao.events, registros),
        }


_motor: Motor | None = None


def _motor_padrao() -> Motor:
    global _motor
    if _motor is None:
        _motor = Motor()
    return _motor


async def iniciar(texto: str) -> tuple[str, dict[str, Any]]:
    return await _motor_padrao().iniciar(texto)


async def responder(pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
    return await _motor_padrao().responder(pedido_id, pendencia_id, resposta)
