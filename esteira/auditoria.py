"""Trilha de auditoria por pedido (SQLite em var/esteira.db, sobrevive a reinícios).

Toda mudança de acesso precisa se explicar depois. A trilha junta duas fontes:

1. **`AuditoriaPlugin`** (plugin do ADK, `on_event_callback`): enxerga os eventos
   do workflow — conclusão de cada nó com sua saída e rota, as pausas
   (`adk_request_input`: perguntas ao RH e pedido de aprovação) e erros.
2. **Registros explícitos** no código, para o que o plugin não enxerga como
   saída de nó: o pedido estruturado que o agente extraiu (gravado no nó
   `validar_pedido`), as respostas recebidas pela API, a decisão do gestor e
   **cada chamada HTTP aos sistemas com o resultado** (via observador dos clientes).

Cada item tem `horario`, `etapa` e `detalhe`.
"""

import hashlib
import json
import logging
import sqlite3
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins import BasePlugin

from esteira import config
from esteira.repositorio import agora_iso
from esteira.sistemas.base import Observador

logger = logging.getLogger("esteira.auditoria")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS trilha (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL,
    horario   TEXT NOT NULL,
    etapa     TEXT NOT NULL,
    detalhe   TEXT NOT NULL,
    chave     TEXT,
    UNIQUE (pedido_id, chave)
);
CREATE INDEX IF NOT EXISTS trilha_pedido ON trilha (pedido_id, seq);
"""

NOME_PAUSA = "adk_request_input"


def _conectar() -> sqlite3.Connection:
    config.CAMINHO_BANCO.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(config.CAMINHO_BANCO)


def iniciar() -> None:
    with _conectar() as conexao:
        conexao.executescript(ESQUEMA)


def registrar(pedido_id: str, etapa: str, detalhe: dict[str, Any], chave: str | None = None) -> None:
    """Acrescenta um item à trilha. Com `chave`, o mesmo fato não é gravado duas vezes."""
    with _conectar() as conexao:
        conexao.execute(
            "INSERT OR IGNORE INTO trilha (pedido_id, horario, etapa, detalhe, chave) VALUES (?, ?, ?, ?, ?)",
            (pedido_id, agora_iso(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str), chave),
        )


def listar(pedido_id: str) -> list[dict[str, Any]]:
    with _conectar() as conexao:
        linhas = conexao.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        ).fetchall()
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]


def observador_de(pedido_id: str) -> Observador:
    """Observador para os clientes dos sistemas: cada chamada HTTP vira um item da trilha."""

    async def observar(chamada: dict[str, Any]) -> None:
        registrar(pedido_id, "chamada_sistema", chamada)

    return observar


def _resumo(valor: Any) -> str:
    return hashlib.sha1(json.dumps(valor, sort_keys=True, default=str).encode()).hexdigest()


class AuditoriaPlugin(BasePlugin):
    """Plugin do ADK que registra na trilha os eventos do workflow."""

    def __init__(self) -> None:
        super().__init__(name="auditoria")

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        try:
            self._registrar_evento(invocation_context.session.id, event)
        except Exception:  # noqa: BLE001 - auditoria nunca derruba o fluxo
            logger.exception("falha ao registrar evento na trilha")
        return None

    def _registrar_evento(self, pedido_id: str, event: Event) -> None:
        for chamada in event.get_function_calls() or []:
            if chamada.name == NOME_PAUSA and chamada.id:
                args = chamada.args or {}
                payload = args.get("payload") or {}
                etapa = "pedido_aprovacao" if payload.get("tipo") == "aprovacao" else "pergunta_rh"
                registrar(
                    pedido_id,
                    etapa,
                    {"pendencia_id": chamada.id, "mensagem": args.get("message"), **payload},
                    chave=f"pausa:{chamada.id}",
                )
        no = event.node_info.path if event.node_info else None
        if event.output is not None and no:
            detalhe: dict[str, Any] = {"no": no, "saida": event.output}
            if event.actions and event.actions.route is not None:
                detalhe["rota"] = event.actions.route
            # A chave evita repetir a mesma saída quando o ADK reemite nós já concluídos na retomada.
            registrar(pedido_id, "no_concluido", detalhe, chave=f"no:{no}:{_resumo(event.output)}")
        if event.error_code:
            registrar(pedido_id, "erro", {"no": no, "codigo": event.error_code, "mensagem": event.error_message})
