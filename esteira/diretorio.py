"""Cliente do diretório da Nimbus, consultado SEMPRE pelo servidor MCP.

O diretório (times, gestores, cargos, níveis e colaboradores) só é acessado
pelas ferramentas MCP `listar_times`, `consultar_time`, `listar_cargos` e
`consultar_colaborador` em `NIMBUS_DIRETORIO_URL`. Este código nunca lê
`dados/diretorio.json`. Cada consulta fica registrada pelo próprio servidor em
`var/diretorio-consultas.log`.
"""

import json
import logging
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from esteira import config

logger = logging.getLogger("esteira.diretorio")


class DiretorioIndisponivel(RuntimeError):
    """O servidor MCP do diretório não respondeu ou devolveu erro."""


async def _chamar(ferramenta: str, argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
    argumentos = argumentos or {}
    try:
        async with streamablehttp_client(config.NIMBUS_DIRETORIO_URL) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                resultado = await sessao.call_tool(ferramenta, argumentos)
    except Exception as erro:  # noqa: BLE001 - qualquer falha de transporte vira erro do diretório
        raise DiretorioIndisponivel(f"diretório MCP: {ferramenta} falhou: {erro!r}") from erro
    if resultado.isError:
        raise DiretorioIndisponivel(f"diretório MCP: {ferramenta} devolveu erro: {resultado.content}")
    logger.info("MCP %s %s", ferramenta, argumentos)
    if isinstance(resultado.structuredContent, dict):
        return resultado.structuredContent
    texto = "".join(getattr(parte, "text", "") for parte in resultado.content)
    return json.loads(texto)


async def listar_times() -> list[dict[str, Any]]:
    return (await _chamar("listar_times"))["times"]


async def consultar_time(nome_ou_id: str) -> dict[str, Any] | None:
    resposta = await _chamar("consultar_time", {"nome_ou_id": nome_ou_id})
    return resposta if resposta.get("encontrado") else None


async def listar_cargos() -> tuple[list[dict[str, Any]], list[str]]:
    """Devolve (cargos, níveis válidos)."""
    resposta = await _chamar("listar_cargos")
    return resposta["cargos"], resposta["niveis"]


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any] | None:
    resposta = await _chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})
    return resposta if resposta.get("encontrado") else None
