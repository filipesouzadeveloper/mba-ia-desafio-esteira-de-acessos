"""E-mail corporativo: POST responde 201 ou 409 (já existe); DELETE responde 204 ou 404.

Idempotência: o próprio sistema recusa duplicado. Se uma tentativa gravou e
respondeu 504, a repetição recebe 409, que tratamos como sucesso. Nunca há
duas contas para o mesmo endereço.
"""

from urllib.parse import quote

from esteira.sistemas.base import ClienteNimbus, FalhaTransitoria, Resultado, com_retentativa

SISTEMA = "email"


async def criar_conta(cliente: ClienteNimbus, email: str) -> Resultado:
    houve_falha_ambigua = False

    async def tentativa(n: int) -> Resultado:
        nonlocal houve_falha_ambigua
        try:
            resposta = await cliente.chamar(SISTEMA, "POST", "/email/contas", json={"email": email}, tentativa=n)
        except FalhaTransitoria:
            houve_falha_ambigua = True
            raise
        if resposta.status_code == 201:
            return Resultado(sistema=SISTEMA, recurso=email, acao="criado")
        if resposta.status_code == 409:
            # 409 depois de uma falha nossa = a tentativa anterior gravou.
            return Resultado(sistema=SISTEMA, recurso=email, acao="criado" if houve_falha_ambigua else "ja_existia")
        raise RuntimeError(f"e-mail: resposta inesperada {resposta.status_code} {resposta.text}")

    return await com_retentativa(f"criar conta {email}", tentativa)


async def remover_conta(cliente: ClienteNimbus, email: str) -> Resultado:
    houve_falha_ambigua = False

    async def tentativa(n: int) -> Resultado:
        nonlocal houve_falha_ambigua
        try:
            resposta = await cliente.chamar(SISTEMA, "DELETE", f"/email/contas/{quote(email)}", tentativa=n)
        except FalhaTransitoria:
            houve_falha_ambigua = True
            raise
        if resposta.status_code == 204:
            return Resultado(sistema=SISTEMA, recurso=email, acao="removido")
        if resposta.status_code == 404:
            return Resultado(sistema=SISTEMA, recurso=email, acao="removido" if houve_falha_ambigua else "nao_encontrado")
        raise RuntimeError(f"e-mail: resposta inesperada {resposta.status_code} {resposta.text}")

    return await com_retentativa(f"remover conta {email}", tentativa)
