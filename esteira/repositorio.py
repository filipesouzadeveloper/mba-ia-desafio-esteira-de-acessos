"""Persistência dos pedidos em SQLite (var/esteira.db).

Guarda, por pedido, a situação, a pendência aberta e o retrato devolvido pela
API. Junto com as sessões do ADK (persistidas pelo `DatabaseSessionService`),
é o que faz o pedido sobreviver a um reinício da API enquanto espera resposta.
"""

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from esteira import config

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    pedido_id    TEXT PRIMARY KEY,
    texto        TEXT NOT NULL,
    situacao     TEXT NOT NULL,
    pendencia    TEXT,
    pedido       TEXT,
    acessos      TEXT NOT NULL,
    criado_em    TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
"""


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _conectar() -> sqlite3.Connection:
    config.CAMINHO_BANCO.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(config.CAMINHO_BANCO)
    conexao.row_factory = sqlite3.Row
    return conexao


def iniciar() -> None:
    with _conectar() as conexao:
        conexao.executescript(ESQUEMA)
        # Um pedido interrompido no meio do processamento (fora de escopo do
        # desafio) não fica num estado que o contrato não conhece.
        conexao.execute("UPDATE pedidos SET situacao = 'falhou' WHERE situacao = 'processando'")


def criar(pedido_id: str, texto: str) -> None:
    momento = agora_iso()
    with _conectar() as conexao:
        conexao.execute(
            "INSERT INTO pedidos VALUES (?, ?, 'processando', NULL, NULL, ?, ?, ?)",
            (pedido_id, texto, json.dumps({"criados": [], "revogados": []}), momento, momento),
        )


def atualizar(
    pedido_id: str,
    *,
    situacao: str,
    pendencia: dict[str, Any] | None,
    pedido: dict[str, Any] | None,
    acessos: dict[str, list[str]],
) -> None:
    with _conectar() as conexao:
        conexao.execute(
            "UPDATE pedidos SET situacao = ?, pendencia = ?, pedido = ?, acessos = ?, atualizado_em = ? WHERE pedido_id = ?",
            (
                situacao,
                json.dumps(pendencia, ensure_ascii=False) if pendencia else None,
                json.dumps(pedido, ensure_ascii=False) if pedido else None,
                json.dumps(acessos, ensure_ascii=False),
                agora_iso(),
                pedido_id,
            ),
        )


def fechar_pendencia(pedido_id: str, pendencia_id: str) -> bool:
    """Fecha a pendência de forma atômica; devolve False se ela não estava aberta.

    É o que garante o 409 na segunda resposta à mesma pendência: só a primeira
    consegue fechar.
    """
    with _conectar() as conexao:
        cursor = conexao.execute(
            "UPDATE pedidos SET pendencia = NULL, situacao = 'processando', atualizado_em = ? "
            "WHERE pedido_id = ? AND json_extract(pendencia, '$.id') = ?",
            (agora_iso(), pedido_id, pendencia_id),
        )
        return cursor.rowcount == 1


def obter(pedido_id: str) -> dict[str, Any] | None:
    with _conectar() as conexao:
        linha = conexao.execute("SELECT * FROM pedidos WHERE pedido_id = ?", (pedido_id,)).fetchone()
    if linha is None:
        return None
    return {
        "pedido_id": linha["pedido_id"],
        "situacao": linha["situacao"],
        "pendencia": json.loads(linha["pendencia"]) if linha["pendencia"] else None,
        "pedido": json.loads(linha["pedido"]) if linha["pedido"] else None,
        "acessos": json.loads(linha["acessos"]),
    }
