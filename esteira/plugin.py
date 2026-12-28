"""PluginTrilha: leva para a trilha o que só aparece nos eventos do ADK.

Cada etapa da trilha tem um único lugar que a registra:

| etapa               | quem registra                                   |
|---------------------|-------------------------------------------------|
| pedido_recebido     | fluxo.preparar                                  |
| consulta_diretorio  | diretorio._chamar (cada chamada MCP)            |
| extracao            | fluxo.conferir (o que o modelo copiou)          |
| pedido_estruturado  | fluxo.conferir (ids do diretório)               |
| politica_aplicada   | fluxo.aplicar_politica                          |
| chamada_sistema     | sistemas._chamar (cada chamada HTTP)            |
| pergunta            | este plugin: evento adk_request_input (RequestInput) |
| resposta_rh         | este plugin: resposta a uma pergunta dado_faltante  |
| decisao_gestor      | este plugin: resposta a uma pergunta de aprovação   |
| no_concluido        | este plugin: evento com saída de um nó          |
| erro_modelo         | este plugin: tentativa do nó extrair que falhou |
| erro_execucao       | este plugin: exceção que encerrou a execução    |

Os nós registram o que eles mesmos calculam; o plugin registra a conversa com
as pessoas e o andamento do grafo. Por isso `no_concluido` não repete a saída
de nós cujo resultado já foi registrado pelo próprio nó (extrair, conferir,
preparar, juntar_resposta, aplicar_politica) nem a dos nós que pausam (a
resposta já está em resposta_rh ou decisao_gestor).
"""

from typing import Any

from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from esteira import trilha

PEDIR_ENTRADA = "adk_request_input"
NO_DO_MODELO = "extrair"
SEM_SAIDA_NA_TRILHA = {
    "preparar", "extrair", "conferir", "juntar_resposta", "aplicar_politica",
    "perguntar_rh", "pedir_aprovacao", "juncao_admissao", "juncao_desligamento",
}


def nome_do_no(evento: Any) -> str | None:
    """'esteira@1/conceder_email@1' -> 'conceder_email'."""
    caminho = evento.node_info.path if evento.node_info else None
    if not caminho:
        return None
    return caminho.split("/")[-1].split("@")[0]


def pergunta_original(eventos: list[Any], pendencia_id: str) -> dict[str, Any] | None:
    """Os argumentos do adk_request_input que abriu a pendência."""
    for evento in eventos:
        for chamada in evento.get_function_calls():
            if chamada.name == PEDIR_ENTRADA and chamada.id == pendencia_id:
                return dict(chamada.args or {})
    return None


class PluginTrilha(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="trilha")

    async def on_event_callback(self, *, invocation_context: Any, event: Any) -> None:
        pedido_id = invocation_context.session.id
        for chamada in event.get_function_calls():
            if chamada.name == PEDIR_ENTRADA:
                argumentos = chamada.args or {}
                payload = argumentos.get("payload") or {}
                trilha.registrar(
                    pedido_id,
                    "pergunta",
                    {"pendencia_id": chamada.id, "mensagem": argumentos.get("message"), **payload},
                )

        no = nome_do_no(event)
        if event.error_code:
            if no == NO_DO_MODELO:
                trilha.registrar(
                    pedido_id, "erro_modelo", {"erro": event.error_code, "mensagem": event.error_message}
                )
            return
        if no and event.output is not None:
            detalhe: dict[str, Any] = {"no": no}
            if no not in SEM_SAIDA_NA_TRILHA:
                detalhe["saida"] = event.output
            trilha.registrar(pedido_id, "no_concluido", detalhe)
        return None

    async def on_user_message_callback(self, *, invocation_context: Any, user_message: types.Content) -> None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            resposta = parte.function_response
            if resposta is None or resposta.name != PEDIR_ENTRADA:
                continue
            pergunta = pergunta_original(invocation_context.session.events, resposta.id) or {}
            payload = pergunta.get("payload") or {}
            conteudo = dict(resposta.response or {})
            if payload.get("tipo") == "aprovacao":
                trilha.registrar(
                    pedido_id,
                    "decisao_gestor",
                    {
                        "pendencia_id": resposta.id,
                        "gestor": payload.get("gestor"),
                        "aprovado": conteudo.get("aprovado") is True,
                        "resposta": conteudo,
                    },
                )
            else:
                trilha.registrar(pedido_id, "resposta_rh", {"pendencia_id": resposta.id, "resposta": conteudo})
        return None

    async def on_run_error_callback(self, *, invocation_context: Any, error: Exception) -> None:
        trilha.registrar(
            invocation_context.session.id, "erro_execucao", {"erro": type(error).__name__, "mensagem": str(error)}
        )
