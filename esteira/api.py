"""API HTTP da esteira de acessos, no contrato exato do enunciado.

    POST /pedidos                          201  abre um pedido
    POST /pedidos/{pedido_id}/respostas    200  responde a pendência (409 se ela não existe)
    GET  /pedidos/{pedido_id}              200  consulta o pedido
    GET  /pedidos/{pedido_id}/trilha       200  trilha de auditoria, em ordem

As rotas com {pedido_id} respondem 404 quando o pedido não existe. As chamadas
que rodam o workflow só devolvem quando o pedido conclui ou pausa esperando
uma resposta humana.
"""

import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from esteira import auditoria, config
from esteira.execucao import Esteira, PedidoNaoEncontrado, PendenciaInexistente, RespostaInvalida

logger = logging.getLogger("esteira.api")


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaPendencia(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    app.state.esteira = Esteira()
    yield
    await app.state.esteira.fechar()


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)


def _esteira() -> Esteira:
    return app.state.esteira


def _erro(status: int, mensagem: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"erro": mensagem})


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    return await _esteira().abrir(corpo.texto)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(pedido_id: str, corpo: RespostaPendencia) -> Any:
    try:
        return await _esteira().responder(pedido_id, corpo.pendencia_id, corpo.resposta)
    except PedidoNaoEncontrado:
        return _erro(404, "pedido não encontrado")
    except PendenciaInexistente:
        return _erro(409, "não existe pendência com esse id nesse pedido")
    except RespostaInvalida as erro:
        return _erro(422, str(erro))


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> Any:
    try:
        return _esteira().consultar(pedido_id)
    except PedidoNaoEncontrado:
        return _erro(404, "pedido não encontrado")


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> Any:
    try:
        _esteira().consultar(pedido_id)
    except PedidoNaoEncontrado:
        return _erro(404, "pedido não encontrado")
    return auditoria.listar(pedido_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(app, host=config.API_HOST, port=config.API_PORTA)


if __name__ == "__main__":
    main()
