"""Base comum dos clientes dos sistemas da Nimbus: HTTP, retentativa e observação.

Garantia 3 (cada acesso acontece uma vez só) depende de dois cuidados que
ficam aqui e nos módulos de cada sistema:

1. **Retentativa com backoff** para tudo o que é transitório: 503 (indisponível,
   sem efeito), 504 (pode ter gravado), outros 5xx, 429 e falhas de rede/timeout.
   O fluxo insiste até concluir.
2. **Cada tentativa é idempotente**: os módulos de cada sistema só repetem uma
   escrita quando a repetição não pode duplicar (409 do e-mail, PUT do GitHub,
   Idempotency-Key do chat, releitura antes de escrever na nuvem).

Toda chamada HTTP (inclusive as tentativas que falharam) é entregue ao
`observador`, que a trilha de auditoria usa para registrar cada chamada com o
resultado.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from esteira import config

logger = logging.getLogger("esteira.sistemas")

# Status que indicam falha transitória: vale tentar de novo.
STATUS_TRANSITORIOS = {429, 500, 502, 503, 504}

MAX_TENTATIVAS = 40
ESPERA_INICIAL_S = 0.3
ESPERA_MAXIMA_S = 3.0

Acao = Literal["criado", "ja_existia", "removido", "nao_encontrado"]
Observador = Callable[[dict[str, Any]], Awaitable[None]]


class Resultado(BaseModel):
    """Desfecho de uma operação idempotente em um sistema."""

    sistema: str
    recurso: str
    acao: Acao
    tentativas: int = 1


class FalhaTransitoria(Exception):
    """A tentativa falhou de um jeito que permite (e exige) repetir."""


class FalhaPersistente(Exception):
    """O sistema continuou falhando depois de todas as tentativas."""


class ClienteNimbus:
    """Cliente HTTP compartilhado pelos quatro sistemas.

    Use como gerenciador de contexto assíncrono:
    `async with ClienteNimbus(observador=...) as cliente: ...`
    """

    def __init__(self, observador: Observador | None = None, base_url: str | None = None) -> None:
        self._observador = observador
        self._http = httpx.AsyncClient(base_url=base_url or config.NIMBUS_SISTEMAS_URL, timeout=30.0)

    async def __aenter__(self) -> "ClienteNimbus":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.aclose()

    async def chamar(
        self,
        sistema: str,
        metodo: str,
        caminho: str,
        *,
        tentativa: int = 1,
        **kwargs: Any,
    ) -> httpx.Response:
        """Faz uma única chamada HTTP e a entrega ao observador.

        Erros de rede e status transitórios viram `FalhaTransitoria`; os demais
        status são devolvidos para o módulo do sistema interpretar.
        """
        try:
            resposta = await self._http.request(metodo, caminho, **kwargs)
        except httpx.TransportError as erro:
            await self._observar(sistema, metodo, caminho, tentativa, kwargs, None, f"erro de rede: {erro!r}")
            raise FalhaTransitoria(f"{sistema} {metodo} {caminho}: {erro!r}") from erro
        await self._observar(sistema, metodo, caminho, tentativa, kwargs, resposta.status_code, resposta.text[:300])
        if resposta.status_code in STATUS_TRANSITORIOS:
            raise FalhaTransitoria(f"{sistema} {metodo} {caminho}: status {resposta.status_code}")
        return resposta

    async def _observar(
        self,
        sistema: str,
        metodo: str,
        caminho: str,
        tentativa: int,
        requisicao: dict[str, Any],
        status: int | None,
        corpo: str,
    ) -> None:
        nivel = logging.INFO if status is not None and status < 500 else logging.WARNING
        logger.log(nivel, "%s %s %s -> %s (tentativa %d)", sistema, metodo, caminho, status, tentativa)
        if self._observador is not None:
            await self._observador(
                {
                    "sistema": sistema,
                    "metodo": metodo,
                    "caminho": caminho,
                    "tentativa": tentativa,
                    "requisicao": {k: requisicao[k] for k in ("json", "params") if k in requisicao},
                    "status": status,
                    "resposta": corpo,
                }
            )


async def com_retentativa(
    descricao: str,
    tentativa_unica: Callable[[int], Awaitable[Resultado]],
) -> Resultado:
    """Executa `tentativa_unica(n)` até ela concluir, com backoff exponencial.

    `tentativa_unica` recebe o número da tentativa e só deve lançar
    `FalhaTransitoria` quando repetir for seguro (cada módulo garante isso).
    """
    espera = ESPERA_INICIAL_S
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            resultado = await tentativa_unica(tentativa)
            resultado.tentativas = tentativa
            return resultado
        except FalhaTransitoria as erro:
            logger.warning("%s falhou (tentativa %d): %s; repetindo em %.1fs", descricao, tentativa, erro, espera)
            await asyncio.sleep(espera)
            espera = min(espera * 2, ESPERA_MAXIMA_S)
    raise FalhaPersistente(f"{descricao}: sem sucesso após {MAX_TENTATIVAS} tentativas")
