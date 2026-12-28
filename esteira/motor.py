"""Motor da esteira: App + Runner do ADK com sessões persistidas em SQLite.

O id do pedido é o id da sessão do ADK. Uma pendência é uma chamada
adk_request_input sem resposta na sessão; o id da pendência é o interrupt_id.
Como as sessões ficam em var/sessoes.db, um Runner novo (por exemplo depois de
reiniciar a API) encontra a pendência e retoma o workflow de onde parou.

Se as tentativas de um nó se esgotam, run_async lança a exceção e ela sobe
daqui sem tratamento: quem chama decide o que fazer com ela.
"""

from pathlib import Path
from typing import Any

from google.adk.apps import App
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from esteira import config
from esteira.fluxo import montar_workflow
from esteira.plugin import PEDIR_ENTRADA, PluginTrilha, nome_do_no

NOME_APP = "esteira"
USUARIO = "rh"
NOS_FINAIS = ("concluir_admissao", "concluir_desligamento")


class PedidoInexistente(LookupError):
    """Não há sessão com esse id."""


class PendenciaInexistente(LookupError):
    """O pedido não tem pendência aberta com esse id."""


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


class Motor:
    def __init__(self, modelo: str | BaseLlm | None = None, caminho_sessoes: Path | None = None) -> None:
        caminho = Path(caminho_sessoes or config.CAMINHO_SESSOES)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self.sessoes = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{caminho.as_posix()}")
        self.app = App(name=NOME_APP, root_agent=montar_workflow(modelo), plugins=[PluginTrilha()])
        self.runner = Runner(app=self.app, session_service=self.sessoes)

    async def fechar(self) -> None:
        await self.runner.close()

    async def _sessao(self, pedido_id: str) -> Any:
        sessao = await self.sessoes.get_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        if sessao is None:
            raise PedidoInexistente(pedido_id)
        return sessao

    async def _rodar(self, pedido_id: str, mensagem: types.Content, invocation_id: str | None = None) -> None:
        async for _ in self.runner.run_async(
            user_id=USUARIO, session_id=pedido_id, new_message=mensagem, invocation_id=invocation_id
        ):
            pass

    async def iniciar(self, texto: str) -> tuple[str, dict[str, Any]]:
        """Abre um pedido e roda até concluir ou até parar esperando uma resposta humana."""
        sessao = await self.sessoes.create_session(app_name=NOME_APP, user_id=USUARIO)
        await self._rodar(sessao.id, types.Content(role="user", parts=[types.Part(text=texto)]))
        return sessao.id, await self.consultar(sessao.id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
        """Responde a pendência aberta e retoma o workflow."""
        sessao = await self._sessao(pedido_id)
        pendencia = next((p for p in _pendencias_abertas(sessao.events) if p["id"] == pendencia_id), None)
        if pendencia is None:
            raise PendenciaInexistente(pendencia_id)
        mensagem = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(id=pendencia_id, name=PEDIR_ENTRADA, response=resposta)
                )
            ],
        )
        await self._rodar(pedido_id, mensagem, invocation_id=pendencia["_invocation_id"])
        return await self.consultar(pedido_id)

    async def consultar(self, pedido_id: str) -> dict[str, Any]:
        """Situação do pedido: a pendência aberta ou os acessos finais."""
        sessao = await self._sessao(pedido_id)
        abertas = _pendencias_abertas(sessao.events)
        final = _saida_final(sessao.events)
        if abertas:
            situacao = "aguardando_resposta"
        elif final is not None:
            situacao = "concluido"
        else:
            situacao = "em_andamento"
        pendencia = None
        if abertas:
            pendencia = {k: v for k, v in abertas[0].items() if not k.startswith("_")}
        return {
            "pedido_id": pedido_id,
            "situacao": situacao,
            "pendencia": pendencia,
            "pedido": sessao.state.get("pedido"),
            "acessos": final or {"criados": [], "revogados": []},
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
