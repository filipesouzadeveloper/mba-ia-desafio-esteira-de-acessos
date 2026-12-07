"""Chat: cada POST cria um registro novo, mas aceita o cabeçalho Idempotency-Key.

Idempotência:
- antes de escrever, lê o canal; se a pessoa já está lá, não escreve;
- toda tentativa usa a MESMA chave determinística (pedido + canal + e-mail).
  503 não aplica nada; 504 aplica e a repetição com a mesma chave devolve 200
  com o registro anterior, sem criar outro. Nenhuma chamada duplica.
DELETE remove todos os registros daquele e-mail no canal.
"""

from urllib.parse import quote

from esteira.sistemas.base import ClienteNimbus, Resultado, com_retentativa

SISTEMA = "chat"


def chave_idempotencia(pedido_id: str, canal: str, email: str) -> str:
    return f"{pedido_id}:{canal}:{email}"


async def listar_registros(cliente: ClienteNimbus, canal: str) -> list[dict]:
    registros: list[dict] = []

    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(SISTEMA, "GET", f"/chat/canais/{quote(canal)}/membros", tentativa=n)
        resposta.raise_for_status()
        registros.extend(resposta.json()["registros"])
        return Resultado(sistema=SISTEMA, recurso=canal, acao="ja_existia")

    await com_retentativa(f"listar canal {canal}", tentativa)
    return registros


async def adicionar_membro(cliente: ClienteNimbus, canal: str, email: str, pedido_id: str) -> Resultado:
    if any(r["email"] == email for r in await listar_registros(cliente, canal)):
        return Resultado(sistema=SISTEMA, recurso=canal, acao="ja_existia")

    chave = chave_idempotencia(pedido_id, canal, email)

    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(
            SISTEMA,
            "POST",
            f"/chat/canais/{quote(canal)}/membros",
            json={"email": email},
            headers={"Idempotency-Key": chave},
            tentativa=n,
        )
        if resposta.status_code in (200, 201):
            # 200 = a chave já tinha sido usada por uma tentativa nossa que gravou.
            return Resultado(sistema=SISTEMA, recurso=canal, acao="criado")
        raise RuntimeError(f"chat: resposta inesperada {resposta.status_code} {resposta.text}")

    return await com_retentativa(f"adicionar {email} ao canal {canal}", tentativa)


async def remover_membro(cliente: ClienteNimbus, canal: str, email: str) -> Resultado | None:
    """Remove todos os registros da pessoa no canal; devolve None se não havia nenhum."""
    if not any(r["email"] == email for r in await listar_registros(cliente, canal)):
        return None

    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(
            SISTEMA, "DELETE", f"/chat/canais/{quote(canal)}/membros/{quote(email)}", tentativa=n
        )
        resposta.raise_for_status()
        return Resultado(sistema=SISTEMA, recurso=canal, acao="removido")

    return await com_retentativa(f"remover {email} do canal {canal}", tentativa)

