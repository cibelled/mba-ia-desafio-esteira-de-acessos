"""API HTTP da esteira de acessos, no contrato do enunciado.

    POST /pedidos                          {"texto"}                      -> 201
    POST /pedidos/{pedido_id}/respostas    {"pendencia_id", "resposta"}   -> 200 | 404 | 409 | 422
    GET  /pedidos/{pedido_id}                                             -> 200 | 404
    GET  /pedidos/{pedido_id}/trilha                                      -> 200 | 404

As três primeiras devolvem sempre o mesmo objeto: pedido_id, situacao,
pendencia, pedido e acessos. Uma exceção na execução (tentativas esgotadas,
cota do modelo) vai para o log do servidor e para a trilha, e o pedido volta
com situacao "falhou", nunca com 500.
"""

import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from esteira import config, trilha
from esteira.motor import Motor, PedidoInexistente, PendenciaInexistente, RespostaInvalida

HOST = "127.0.0.1"
PORTA = 8000
VARIAVEIS_OBRIGATORIAS = ("GOOGLE_API_KEY", "GEMINI_MODEL")

log = logging.getLogger("esteira.api")


class NovoPedido(BaseModel):
    texto: str


class RespostaPendencia(BaseModel):
    pendencia_id: str
    # Sem tipo aqui de propósito: o formato depende do tipo da pendência e só é
    # validado depois de 404 e 409, e sem conversões ("true" não vira True).
    resposta: Any = None


def criar_app(motor: Motor | None = None) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        app.state.motor = motor if motor is not None else Motor()
        try:
            yield
        finally:
            await app.state.motor.fechar()

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)

    def motor_da(request: Request) -> Motor:
        return request.app.state.motor

    @app.post("/pedidos", status_code=201)
    async def abrir_pedido(corpo: NovoPedido, request: Request) -> dict[str, Any]:
        texto = corpo.texto.strip()
        if not texto:
            raise HTTPException(status_code=422, detail="o texto do pedido não pode ser vazio")
        motor = motor_da(request)
        pedido_id = await motor.criar(texto)
        try:
            await motor.executar(pedido_id, texto)
        except Exception:
            log.exception("pedido %s falhou na execução", pedido_id)
        return await motor.consultar(pedido_id)

    @app.post("/pedidos/{pedido_id}/respostas")
    async def responder(pedido_id: str, corpo: RespostaPendencia, request: Request) -> dict[str, Any]:
        motor = motor_da(request)
        try:
            return await motor.responder(pedido_id, corpo.pendencia_id, corpo.resposta)
        except PedidoInexistente:
            raise HTTPException(status_code=404, detail="pedido não encontrado")
        except PendenciaInexistente:
            raise HTTPException(status_code=409, detail="não existe pendência aberta com esse id nesse pedido")
        except RespostaInvalida as erro:
            raise HTTPException(status_code=422, detail=str(erro))
        except Exception:
            log.exception("pedido %s falhou ao retomar", pedido_id)
        return await motor.consultar(pedido_id)

    @app.get("/pedidos/{pedido_id}")
    async def consultar(pedido_id: str, request: Request) -> dict[str, Any]:
        try:
            return await motor_da(request).consultar(pedido_id)
        except PedidoInexistente:
            raise HTTPException(status_code=404, detail="pedido não encontrado")

    @app.get("/pedidos/{pedido_id}/trilha")
    async def consultar_trilha(pedido_id: str, request: Request) -> list[dict[str, Any]]:
        # Não espera a trava: a trilha pode ser lida durante a execução.
        if not await motor_da(request).existe(pedido_id):
            raise HTTPException(status_code=404, detail="pedido não encontrado")
        return trilha.listar(pedido_id)

    return app


def main() -> None:
    faltando = [nome for nome in VARIAVEIS_OBRIGATORIAS if not os.environ.get(nome)]
    if faltando:
        print(
            f"Defina {' e '.join(faltando)} no arquivo {config.RAIZ / '.env'} (veja .env.example) antes de subir a API.",
            file=sys.stderr,
        )
        sys.exit(1)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(f"Esteira de acessos em http://{HOST}:{PORTA} (modelo {config.MODELO})")
    uvicorn.run(criar_app(), host=HOST, port=PORTA)


if __name__ == "__main__":
    main()
