"""Fumaça com o Gemini real: só interpreta, não provisiona nada.

Roda à mão, com o diretório no ar (uv run nimbus-diretorio) e o .env preenchido:

    uv run python testes_esteira/fumaca_gemini.py

Para cada pedido, imprime o que o modelo extraiu, o resultado da interpretação
(pedido estruturado ou pergunta ao RH) e a latência da chamada ao modelo.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.workflow import Workflow
from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from esteira import config  # noqa: E402
from esteira.agente import criar_agente, modelo_configurado  # noqa: E402
from esteira.diretorio import Diretorio  # noqa: E402
from esteira.fluxo import CAMPOS_EXTRAIDOS, entrada_modelo  # noqa: E402
from esteira.interpretacao import interpretar  # noqa: E402

# Cada caso é o pedido seguido das respostas do RH às perguntas que surgirem.
CASOS = [
    ["Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."],
    [
        "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem.",
        "É do time Jurídico",
        "É do time de Dados",
    ],
    ["Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."],
    ["Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."],
    ["Admissão da Renata Duarte, analista de produto júnior no time de Pagamentos."],
    ["Desligamento do Marcos Vieira, último dia 30/04."],
    ["Desligamento da Priscila Alencar."],
    ["Oi! A Júlia Ramos entra segunda como eng. de dados sr na equipe de Dados."],
    ["Precisamos desligar a Priscila Alencar hoje"],
    ["Admissão do João Lima, engenheiro de dados pleno"],
    ["Admissão da Lia Reis, estagiária de marketing no time de Risco"],
]


async def extrair(runner: Runner, sessoes: InMemorySessionService, entrada: str) -> tuple[dict, float]:
    sessao = await sessoes.create_session(app_name="fumaca", user_id="rh")
    saida = None
    inicio = time.monotonic()
    async for evento in runner.run_async(
        user_id="rh", session_id=sessao.id, new_message=types.Content(role="user", parts=[types.Part(text=entrada)])
    ):
        if evento.author == "extrair" and evento.output is not None:
            saida = evento.output
    latencia = time.monotonic() - inicio
    recebido = saida if isinstance(saida, dict) else {}
    return {campo: recebido.get(campo) for campo in CAMPOS_EXTRAIDOS}, latencia


async def main() -> None:
    # A fumaça não suja a trilha da esteira.
    config.CAMINHO_TRILHA = config.DIR_VAR / "fumaca.db"
    print(f"Modelo: {modelo_configurado()}\n")
    sessoes = InMemorySessionService()
    runner = Runner(app=App(name="fumaca", root_agent=Workflow(name="fumaca", edges=[("START", criar_agente())])),
                    session_service=sessoes)
    latencias = []
    try:
        for numero, turnos in enumerate(CASOS, start=1):
            print(f"=== {numero}. {turnos[0]}")
            conversa = [{"autor": "rh", "texto": turnos[0]}]
            respostas = list(turnos[1:])
            while True:
                extraido, latencia = await extrair(runner, sessoes, entrada_modelo(conversa))
                latencias.append(latencia)
                textos_rh = [c["texto"] for c in conversa if c["autor"] == "rh"]
                resultado = await interpretar(extraido, textos_rh, Diretorio(f"fumaca-{numero}"))
                print(f"  extração ({latencia:.1f} s): {json.dumps(extraido, ensure_ascii=False)}")
                if resultado.completo:
                    print(f"  pedido estruturado: {json.dumps(resultado.pedido_estruturado(), ensure_ascii=False)}")
                    break
                print(f"  pergunta: {resultado.pergunta}")
                if not respostas:
                    break
                resposta = respostas.pop(0)
                print(f"  resposta do RH: {resposta}")
                conversa += [{"autor": "esteira", "texto": resultado.pergunta}, {"autor": "rh", "texto": resposta}]
            print()
    finally:
        await runner.close()
    if latencias:
        print(f"Chamadas ao modelo: {len(latencias)}; latência média {sum(latencias) / len(latencias):.1f} s, "
              f"máxima {max(latencias):.1f} s")


if __name__ == "__main__":
    asyncio.run(main())
