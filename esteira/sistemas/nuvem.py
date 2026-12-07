"""Nuvem: cada POST cria uma atribuição nova e NÃO há chave de idempotência.

Idempotência por releitura: antes de CADA tentativa de escrita, lista as
atribuições da pessoa (`GET /nuvem/papeis?email=`) e só faz o POST se o papel
ainda não existe. Se uma tentativa gravou e respondeu 504 (ou caiu a conexão),
a releitura seguinte encontra a atribuição e não escreve de novo. Assim nenhuma
chamada do registro chega a ter efeito "duplicado" (criar e limpar depois não vale).
"""

from urllib.parse import quote

from esteira.sistemas.base import ClienteNimbus, Resultado, com_retentativa

SISTEMA = "nuvem"


async def listar_atribuicoes(cliente: ClienteNimbus, email: str, tentativa: int = 1) -> list[dict]:
    resposta = await cliente.chamar(SISTEMA, "GET", "/nuvem/papeis", params={"email": email}, tentativa=tentativa)
    resposta.raise_for_status()
    return resposta.json()["atribuicoes"]


async def atribuir_papel(cliente: ClienteNimbus, email: str, papel: str) -> Resultado:
    escreveu_antes = False

    async def tentativa(n: int) -> Resultado:
        nonlocal escreveu_antes
        atribuicoes = await listar_atribuicoes(cliente, email, n)
        if any(a["papel"] == papel for a in atribuicoes):
            return Resultado(sistema=SISTEMA, recurso=papel, acao="criado" if escreveu_antes else "ja_existia")
        escreveu_antes = True
        resposta = await cliente.chamar(
            SISTEMA, "POST", "/nuvem/papeis", json={"email": email, "papel": papel}, tentativa=n
        )
        if resposta.status_code == 201:
            return Resultado(sistema=SISTEMA, recurso=papel, acao="criado")
        raise RuntimeError(f"nuvem: resposta inesperada {resposta.status_code} {resposta.text}")

    return await com_retentativa(f"atribuir {papel} a {email}", tentativa)


async def remover_atribuicao(cliente: ClienteNimbus, id_atribuicao: str, papel: str) -> Resultado:
    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(SISTEMA, "DELETE", f"/nuvem/papeis/{quote(id_atribuicao)}", tentativa=n)
        if resposta.status_code in (204, 404):
            # 404 = já removida (por exemplo, por uma tentativa nossa que respondeu 504).
            return Resultado(sistema=SISTEMA, recurso=papel, acao="removido")
        raise RuntimeError(f"nuvem: resposta inesperada {resposta.status_code} {resposta.text}")

    return await com_retentativa(f"remover atribuição {id_atribuicao}", tentativa)

