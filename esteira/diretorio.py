"""Cliente MCP do diretório da Nimbus.

O diretório só é consultado por aqui, pelo servidor MCP: nunca pelo arquivo.
Cada consulta, inclusive a que falhou, vai para a trilha do pedido na etapa
"consulta_diretorio". Falha de conexão vira FalhaTransitoria, para que o nó
que consulta seja repetido pela política de retentativa do workflow.
"""

from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira import config, trilha
from esteira.sistemas import FalhaPermanente, FalhaTransitoria

ETAPA_CONSULTA = "consulta_diretorio"


async def _chamar(pedido_id: str, ferramenta: str, argumentos: dict[str, Any]) -> dict[str, Any]:
    def registrar(resultado: Any) -> None:
        trilha.registrar(
            pedido_id, ETAPA_CONSULTA, {"ferramenta": ferramenta, "argumentos": argumentos, "resultado": resultado}
        )

    try:
        async with streamable_http_client(config.DIRETORIO_URL) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                resposta = await sessao.call_tool(ferramenta, argumentos)
    except Exception as erro:  # o SDK embrulha erros de conexão em grupos de exceção
        registrar({"erro": "erro_conexao", "detalhe": repr(erro)[:300]})
        raise FalhaTransitoria(f"diretório indisponível em {config.DIRETORIO_URL}: {erro!r}") from erro

    if resposta.isError or resposta.structuredContent is None:
        texto = " ".join(getattr(c, "text", "") for c in resposta.content)
        registrar({"erro": "ferramenta", "detalhe": texto[:300]})
        raise FalhaPermanente(f"diretório: {ferramenta} falhou: {texto}")
    registrar(resposta.structuredContent)
    return resposta.structuredContent


async def listar_times(pedido_id: str) -> list[dict[str, Any]]:
    return (await _chamar(pedido_id, "listar_times", {}))["times"]


async def consultar_time(pedido_id: str, nome_ou_id: str) -> dict[str, Any] | None:
    """O time com id, nome e gestor, ou None se o diretório não o encontra."""
    resultado = await _chamar(pedido_id, "consultar_time", {"nome_ou_id": nome_ou_id})
    return resultado if resultado.get("encontrado") else None


async def listar_cargos(pedido_id: str) -> dict[str, Any]:
    """{"cargos": [{"id", "nome"}], "niveis": [...]}."""
    return await _chamar(pedido_id, "listar_cargos", {})


async def consultar_colaborador(pedido_id: str, nome_ou_email: str) -> dict[str, Any] | None:
    resultado = await _chamar(pedido_id, "consultar_colaborador", {"nome_ou_email": nome_ou_email})
    return resultado if resultado.get("encontrado") else None


class Diretorio:
    """As quatro consultas presas a um pedido, para injetar na interpretação."""

    def __init__(self, pedido_id: str) -> None:
        self.pedido_id = pedido_id

    async def listar_times(self) -> list[dict[str, Any]]:
        return await listar_times(self.pedido_id)

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any] | None:
        return await consultar_time(self.pedido_id, nome_ou_id)

    async def listar_cargos(self) -> dict[str, Any]:
        return await listar_cargos(self.pedido_id)

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any] | None:
        return await consultar_colaborador(self.pedido_id, nome_ou_email)
