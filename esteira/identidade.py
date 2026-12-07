"""Regra de negócio 3: endereço de e-mail corporativo.

Primeiro nome e último sobrenome, em minúsculas, sem acentos, separados por
ponto, seguidos de @nimbus.dev. Código puro: o modelo não inventa e-mail.
"""

import re
import unicodedata

DOMINIO = "nimbus.dev"


class NomeIncompleto(ValueError):
    """O nome não tem ao menos um nome e um sobrenome."""


def _normalizar(parte: str) -> str:
    decomposto = unicodedata.normalize("NFKD", parte.casefold())
    sem_acento = "".join(c for c in decomposto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", sem_acento)


def gerar_email(nome_completo: str) -> str:
    partes = [p for p in (_normalizar(t) for t in nome_completo.split()) if p]
    if len(partes) < 2:
        raise NomeIncompleto(f"nome sem sobrenome: {nome_completo!r}")
    return f"{partes[0]}.{partes[-1]}@{DOMINIO}"
