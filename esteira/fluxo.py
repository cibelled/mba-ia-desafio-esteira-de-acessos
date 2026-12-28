"""O workflow da esteira de acessos no Google ADK.

START → preparar → extrair → conferir → rotas:
  faltando     → perguntar_rh → juntar_resposta → extrair (laço)
  admissao     → aplicar_politica
  desligamento → preparar_revogacao

aplicar_politica → em paralelo: conceder_email, conceder_github, conceder_chat,
                   conceder_nuvem e pedir_aprovacao
pedir_aprovacao → decidir → em paralelo: sensivel_email, sensivel_github,
                  sensivel_chat, sensivel_nuvem
os 8 nós de concessão → juncao_admissao → concluir_admissao

preparar_revogacao → em paralelo: revogar_email, revogar_github, revogar_chat,
                     revogar_nuvem → juncao_desligamento → concluir_desligamento

O modelo só aparece em `extrair`. Daí em diante tudo é código: conferir resolve
os trechos contra o diretório (MCP), aplicar_politica é o único lugar de onde
saem os acessos de uma admissão, e cada sistema tem o seu nó, com a sua
política de retentativa, para que os quatro andem em paralelo.
"""

import json
from typing import Any

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.models.base_llm import BaseLlm
from google.adk.workflow import JoinNode, RetryConfig, Workflow, node

from esteira import trilha
from esteira.agente import criar_agente
from esteira.diretorio import Diretorio
from esteira.interpretacao import interpretar
from esteira.politica import RECURSO_EMAIL, calcular_acessos, times_e_canais_conhecidos
from esteira.sistemas import CONCEDER, REVOGAR, FalhaTransitoria

SISTEMAS = ("email", "github", "chat", "nuvem")
CAMPOS_EXTRAIDOS = ("tipo", "pessoa", "time", "cargo", "nivel")

# Só FalhaTransitoria é repetida; FalhaPermanente e erros de programação sobem na hora.
RETRY_SISTEMAS = RetryConfig(max_attempts=30, initial_delay=0.5, max_delay=5.0, exceptions=[FalhaTransitoria])


def entrada_modelo(conversa: list[dict[str, str]]) -> str:
    """O texto que o agente lê: o pedido e, depois, cada pergunta da esteira e resposta do RH."""
    linhas = [f"Pedido do RH:\n{conversa[0]['texto']}"]
    for item in conversa[1:]:
        rotulo = "Pergunta da esteira" if item["autor"] == "esteira" else "Resposta do RH"
        linhas.append(f"{rotulo}: {item['texto']}")
    return "\n\n".join(linhas)


def _agrupar(acessos: list[dict[str, str]]) -> dict[str, list[str]]:
    grupos: dict[str, list[str]] = {}
    for acesso in acessos:
        grupos.setdefault(acesso["sistema"], []).append(acesso["recurso"])
    return grupos


def _texto_da_resposta(resposta: Any) -> str:
    if isinstance(resposta, dict):
        texto = resposta.get("texto")
        if isinstance(texto, str):
            return texto
    if isinstance(resposta, str):
        return resposta
    return json.dumps(resposta, ensure_ascii=False)


# Entrada e interpretação


async def preparar(ctx: Context, node_input: str) -> str:
    # node_input: str faz o ADK entregar o texto da mensagem, e não um types.Content.
    texto = node_input.strip()
    conversa = [{"autor": "rh", "texto": texto}]
    ctx.state["conversa"] = conversa
    ctx.state["textos_rh"] = [texto]
    trilha.registrar(ctx.session.id, "pedido_recebido", {"texto": texto})
    return entrada_modelo(conversa)


async def conferir(ctx: Context, node_input: Any) -> Event:
    pedido_id = ctx.session.id
    # Campos nulos somem do dicionário que o agente entrega: só .get().
    recebido = node_input if isinstance(node_input, dict) else {}
    extraido = {campo: recebido.get(campo) for campo in CAMPOS_EXTRAIDOS}
    resultado = await interpretar(extraido, list(ctx.state.get("textos_rh", [])), Diretorio(pedido_id))
    # Registrado depois das consultas, para uma retentativa não repetir o registro.
    trilha.registrar(pedido_id, "extracao", extraido)

    pedido = resultado.pedido_estruturado()
    if not resultado.completo:
        # O que já foi resolvido fica visível na consulta, com null no que falta.
        ctx.state["pedido"] = pedido if any(v is not None for v in pedido.values()) else None
        ctx.state["pergunta"] = resultado.pergunta
        return Event(output={"faltas": resultado.faltas}, route="faltando")

    ctx.state["pedido"] = pedido
    ctx.state["email"] = resultado.email
    ctx.state["gestor"] = resultado.time["gestor"] if resultado.time else None
    trilha.registrar(pedido_id, "pedido_estruturado", pedido)
    return Event(output=pedido, route=pedido["tipo"])


async def perguntar_rh(ctx: Context) -> RequestInput:
    return RequestInput(message=ctx.state["pergunta"], payload={"tipo": "dado_faltante"})


async def juntar_resposta(ctx: Context, node_input: Any) -> str:
    resposta = _texto_da_resposta(node_input)
    conversa = list(ctx.state["conversa"]) + [
        {"autor": "esteira", "texto": ctx.state["pergunta"]},
        {"autor": "rh", "texto": resposta},
    ]
    ctx.state["conversa"] = conversa
    ctx.state["textos_rh"] = list(ctx.state["textos_rh"]) + [resposta]
    return entrada_modelo(conversa)


# Admissão


async def aplicar_politica(ctx: Context) -> dict[str, Any]:
    """O único lugar de onde saem os acessos de uma admissão: a política, em código."""
    pedido = ctx.state["pedido"]
    acessos = calcular_acessos(pedido["time"], pedido["nivel"])
    comuns, sensiveis = _agrupar(acessos["comuns"]), _agrupar(acessos["sensiveis"])
    ctx.state["comuns"] = comuns
    ctx.state["sensiveis"] = sensiveis
    trilha.registrar(ctx.session.id, "politica_aplicada", {"comuns": comuns, "sensiveis": sensiveis})
    return {"comuns": comuns, "sensiveis": sensiveis}


async def pedir_aprovacao(ctx: Context) -> RequestInput | dict[str, Any]:
    sensiveis = [
        {"sistema": sistema, "recurso": recurso}
        for sistema, recursos in ctx.state["sensiveis"].items()
        for recurso in recursos
    ]
    if not sensiveis:
        return {"aprovado": None}
    gestor = ctx.state["gestor"]
    descricao = ", ".join(f"{a['sistema']}: {a['recurso']}" for a in sensiveis)
    return RequestInput(
        message=f"{gestor['nome']}, você aprova para {ctx.state['pedido']['pessoa']} os acessos sensíveis {descricao}?",
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos": sensiveis},
    )


async def decidir(ctx: Context, node_input: Any) -> dict[str, Any]:
    # Só um True explícito libera os sensíveis; recusa, resposta estranha ou
    # ausência de sensíveis deixam a lista vazia, e os nós sensivel_* não chamam nada.
    aprovado = isinstance(node_input, dict) and node_input.get("aprovado") is True
    ctx.state["sensiveis_liberados"] = ctx.state["sensiveis"] if aprovado else {}
    return {"aprovado": aprovado}


def _no_conceder(nome: str, sistema: str, chave_estado: str):
    funcao = CONCEDER[sistema]

    async def executar(ctx: Context) -> dict[str, Any]:
        recursos = (ctx.state.get(chave_estado) or {}).get(sistema, [])
        if not recursos:
            return {"sistema": sistema, "resultados": []}
        resultados = await funcao(ctx.session.id, ctx.state["email"], recursos)
        return {"sistema": sistema, "resultados": resultados}

    return node(executar, name=nome, retry_config=RETRY_SISTEMAS)


def _no_revogar(sistema: str):
    funcao = REVOGAR[sistema]

    async def executar(ctx: Context) -> dict[str, Any]:
        recursos = ctx.state["revogar"].get(sistema)
        resultados = await funcao(ctx.session.id, ctx.state["email"], recursos)
        return {"sistema": sistema, "resultados": resultados}

    return node(executar, name=f"revogar_{sistema}", retry_config=RETRY_SISTEMAS)


def _resultados(saidas: Any, aceito: str) -> list[dict[str, str]]:
    itens = []
    for saida in (saidas or {}).values():
        for r in (saida or {}).get("resultados", []):
            if r["resultado"] == aceito:
                itens.append({"sistema": r["sistema"], "recurso": r["recurso"]})
    return sorted(itens, key=lambda a: (SISTEMAS.index(a["sistema"]), a["recurso"]))


async def concluir_admissao(node_input: Any) -> dict[str, Any]:
    return {"criados": _resultados(node_input, "criado"), "revogados": []}


# Desligamento


async def preparar_revogacao(ctx: Context) -> dict[str, Any]:
    """Revoga tudo o que a política poderia ter dado; a nuvem remove todas as atribuições do e-mail."""
    conhecidos = times_e_canais_conhecidos()
    revogar = {
        "email": [RECURSO_EMAIL],
        "github": conhecidos["github"],
        "chat": conhecidos["chat"],
        "nuvem": None,
    }
    ctx.state["revogar"] = revogar
    return revogar


async def concluir_desligamento(node_input: Any) -> dict[str, Any]:
    return {"criados": [], "revogados": _resultados(node_input, "revogado")}


def montar_workflow(modelo: str | BaseLlm | None = None) -> Workflow:
    extrair = criar_agente(modelo)
    no_conferir = node(conferir, retry_config=RETRY_SISTEMAS)

    conceder = tuple(_no_conceder(f"conceder_{s}", s, "comuns") for s in SISTEMAS)
    sensivel = tuple(_no_conceder(f"sensivel_{s}", s, "sensiveis_liberados") for s in SISTEMAS)
    revogar = tuple(_no_revogar(s) for s in SISTEMAS)
    juncao_admissao = JoinNode(name="juncao_admissao")
    juncao_desligamento = JoinNode(name="juncao_desligamento")

    return Workflow(
        name="esteira",
        edges=[
            ("START", preparar, extrair, no_conferir),
            (
                no_conferir,
                {"faltando": perguntar_rh, "admissao": aplicar_politica, "desligamento": preparar_revogacao},
            ),
            (perguntar_rh, juntar_resposta, extrair),
            (aplicar_politica, (*conceder, pedir_aprovacao)),
            (pedir_aprovacao, decidir, sensivel),
            ((*conceder, *sensivel), juncao_admissao, concluir_admissao),
            (preparar_revogacao, revogar, juncao_desligamento, concluir_desligamento),
        ],
    )
