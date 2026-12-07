"""GitHub interno: PUT e DELETE de membro são idempotentes por natureza.

PUT responde sempre 200 com `ja_era_membro`; DELETE responde sempre 204.
Repetir qualquer um deles nunca duplica, então basta insistir em 503/504.
"""

from urllib.parse import quote

from esteira.sistemas.base import ClienteNimbus, Resultado, com_retentativa

SISTEMA = "github"


def _caminho(time: str, email: str) -> str:
    return f"/github/times/{quote(time)}/membros/{quote(email)}"


async def listar_membros(cliente: ClienteNimbus, time: str) -> list[str]:
    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(SISTEMA, "GET", f"/github/times/{quote(time)}/membros", tentativa=n)
        resposta.raise_for_status()
        membros.extend(resposta.json()["membros"])
        return Resultado(sistema=SISTEMA, recurso=time, acao="ja_existia")

    membros: list[str] = []
    await com_retentativa(f"listar membros do time {time}", tentativa)
    return membros


async def adicionar_membro(cliente: ClienteNimbus, time: str, email: str) -> Resultado:
    houve_falha = False

    async def tentativa(n: int) -> Resultado:
        nonlocal houve_falha
        try:
            resposta = await cliente.chamar(SISTEMA, "PUT", _caminho(time, email), tentativa=n)
        except Exception:
            houve_falha = True
            raise
        resposta.raise_for_status()
        ja_era = resposta.json().get("ja_era_membro", False) and not houve_falha
        return Resultado(sistema=SISTEMA, recurso=time, acao="ja_existia" if ja_era else "criado")

    return await com_retentativa(f"adicionar {email} ao time {time}", tentativa)


async def remover_membro(cliente: ClienteNimbus, time: str, email: str) -> Resultado | None:
    """Remove a pessoa do time se ela estiver lá; devolve None se não estava."""
    if email not in await listar_membros(cliente, time):
        return None

    async def tentativa(n: int) -> Resultado:
        resposta = await cliente.chamar(SISTEMA, "DELETE", _caminho(time, email), tentativa=n)
        resposta.raise_for_status()
        return Resultado(sistema=SISTEMA, recurso=time, acao="removido")

    return await com_retentativa(f"remover {email} do time {time}", tentativa)
