"""Operações por sistema, chamadas pelos nós paralelos do workflow.

Cada função atende UM sistema (e-mail, GitHub, chat ou nuvem). O workflow roda
as quatro em ramos paralelos (Garantia 4); dentro de um sistema, os recursos
também são atendidos em paralelo. Todas reaproveitam os clientes idempotentes
com retentativa (Garantia 3).
"""

import asyncio

from esteira.politica import Acesso, universo_revogacao
from esteira.sistemas import chat, email, github, nuvem
from esteira.sistemas.base import ClienteNimbus, Resultado, com_retentativa


async def provisionar(cliente: ClienteNimbus, sistema: str, acessos: list[Acesso], email_pessoa: str, pedido_id: str) -> list[Resultado]:
    """Cria, no sistema indicado, os acessos recebidos (sem repetir nenhum)."""
    do_sistema = [a for a in acessos if a.sistema == sistema]
    if not do_sistema:
        return []
    if sistema == "email":
        tarefas = [email.criar_conta(cliente, email_pessoa)]
    elif sistema == "github":
        tarefas = [github.adicionar_membro(cliente, a.recurso, email_pessoa) for a in do_sistema]
    elif sistema == "chat":
        tarefas = [chat.adicionar_membro(cliente, a.recurso, email_pessoa, pedido_id) for a in do_sistema]
    elif sistema == "nuvem":
        tarefas = [nuvem.atribuir_papel(cliente, email_pessoa, a.recurso) for a in do_sistema]
    else:
        raise ValueError(f"sistema desconhecido: {sistema}")
    return list(await asyncio.gather(*tarefas))


async def revogar(cliente: ClienteNimbus, sistema: str, email_pessoa: str) -> list[Resultado]:
    """Remove todo acesso da pessoa no sistema indicado, sem tocar em mais ninguém (Garantia 5)."""
    universo = universo_revogacao()
    if sistema == "email":
        resultado = await email.remover_conta(cliente, email_pessoa)
        return [resultado] if resultado.acao == "removido" else []
    if sistema == "github":
        tarefas = [github.remover_membro(cliente, time, email_pessoa) for time in universo["github"]]
        return [r for r in await asyncio.gather(*tarefas) if r is not None]
    if sistema == "chat":
        tarefas = [chat.remover_membro(cliente, canal, email_pessoa) for canal in universo["chat"]]
        return [r for r in await asyncio.gather(*tarefas) if r is not None]
    if sistema == "nuvem":
        return await _revogar_nuvem(cliente, email_pessoa)
    raise ValueError(f"sistema desconhecido: {sistema}")


async def _revogar_nuvem(cliente: ClienteNimbus, email_pessoa: str) -> list[Resultado]:
    """Remove todas as atribuições da pessoa e relê até a lista ficar vazia.

    A nuvem pode ter papéis fora da política (inclusive sensíveis), então a
    revogação parte da lista real de atribuições daquele e-mail, e não só da política.
    """
    removidos: list[Resultado] = []
    for _ in range(10):
        atribuicoes = await _listar_nuvem_com_retentativa(cliente, email_pessoa)
        if not atribuicoes:
            return removidos
        tarefas = [nuvem.remover_atribuicao(cliente, a["id"], a["papel"]) for a in atribuicoes]
        removidos.extend(await asyncio.gather(*tarefas))
    raise RuntimeError(f"nuvem: atribuições de {email_pessoa} não esvaziaram")


async def _listar_nuvem_com_retentativa(cliente: ClienteNimbus, email_pessoa: str) -> list[dict]:
    encontradas: list[dict] = []

    async def tentativa(n: int) -> Resultado:
        encontradas[:] = await nuvem.listar_atribuicoes(cliente, email_pessoa, n)
        return Resultado(sistema="nuvem", recurso=email_pessoa, acao="ja_existia")

    await com_retentativa(f"listar atribuições de {email_pessoa}", tentativa)
    return encontradas
