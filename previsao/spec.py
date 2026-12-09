"""Leitura do cadastro (JSON) e resolução de referências.

Valores no cadastro podem ser:
  - número                      → valor fixo
  - "{id}"                      → índice, parâmetro ou campo de contrato ({c.<id>.valor|pct|mes})
  - "=<expressão>"              → expressão com {id}, + - * / ( ), MAX, MIN, ROUND
  - "media"                     → (só em regras de linha) a média realizada da própria linha
A mesma expressão vira valor (Python) ou fórmula (Excel), para as duas saídas
nunca divergirem.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

MESES_ABREV = ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"]
_TOKEN = re.compile(r"\{([A-Za-z0-9_.]+)\}")


def carregar(caminho: str | Path) -> dict:
    with open(caminho, encoding="utf-8") as f:
        spec = json.load(f)
    validar(spec)
    return spec


def validar(spec: dict) -> None:
    ids = set()
    for grupo in ("indices", "parametros"):
        for it in spec.get(grupo, []):
            if it["id"] in ids:
                raise ValueError(f"id repetido no cadastro: {it['id']}")
            ids.add(it["id"])
    for c in spec.get("contratos", []):
        ids.update({f"c.{c['id']}.valor", f"c.{c['id']}.pct", f"c.{c['id']}.mes"})
    faltando = set()

    def checar(v):
        if isinstance(v, str):
            for t in _TOKEN.findall(v):
                if t not in ids:
                    faltando.add(t)
        elif isinstance(v, dict):
            for x in v.values():
                checar(x)
        elif isinstance(v, list):
            for x in v:
                checar(x)

    checar({k: v for k, v in spec.items() if k not in ("tabelas_info", "pontos_atencao", "notas")})
    if faltando:
        raise ValueError(f"referências sem cadastro: {sorted(faltando)}")
    nomes = [l["conta"] for g in spec["despesas"] for l in g["linhas"]]
    rep = {n for n in nomes if nomes.count(n) > 1}
    if rep:
        raise ValueError(f"contas repetidas nas despesas: {sorted(rep)}")


def rotulo_mes(m: int, ano: int) -> str:
    return f"{MESES_ABREV[m - 1]}/{str(ano)[-2:]}"


def aplicar_variante(spec: dict, variante: dict) -> dict:
    """Devolve uma cópia do cadastro com as linhas da variante substituídas."""
    novo = copy.deepcopy(spec)
    trocas = variante.get("linhas", {})
    achadas = set()
    for g in novo["despesas"]:
        for i, l in enumerate(g["linhas"]):
            if l["conta"] in trocas:
                g["linhas"][i] = {**l, **trocas[l["conta"]]}
                achadas.add(l["conta"])
    falt = set(trocas) - achadas
    if falt:
        raise ValueError(f"variante '{variante['nome']}': contas não encontradas {sorted(falt)}")
    novo["variantes"] = []
    return novo


# ---------------------------------------------------------------- Python
class Valores:
    """Resolve referências para números (lado Python)."""

    def __init__(self, spec: dict):
        self.spec = spec
        self._defs: dict[str, object] = {}
        for it in spec.get("indices", []):
            self._defs[it["id"]] = it["taxa"]
        for it in spec.get("parametros", []):
            self._defs[it["id"]] = it["valor"]
        for c in spec.get("contratos", []):
            for campo in ("valor", "pct", "mes"):
                self._defs[f"c.{c['id']}.{campo}"] = c.get(campo)
        self._cache: dict[str, object] = {}

    def ref(self, ident: str):
        if ident not in self._cache:
            self._cache[ident] = self.val(self._defs[ident])
        return self._cache[ident]

    def val(self, v, media: float | None = None):
        if v is None or isinstance(v, (int, float)):
            return v
        if not isinstance(v, str):
            raise TypeError(f"valor inválido: {v!r}")
        if v == "media":
            return media
        m = _TOKEN.fullmatch(v)
        if m:
            return self.ref(m.group(1))
        if v.startswith("="):
            expr = v[1:]
            expr = _TOKEN.sub(lambda mm: f"({self.ref(mm.group(1))!r})", expr)
            if media is not None:
                expr = re.sub(r"\bmedia\b", f"({media!r})", expr)
            expr = expr.replace("^", "**")
            return eval(expr, {"__builtins__": {}}, {"MAX": max, "MIN": min, "ROUND": round, "ABS": abs})
        return v  # texto


# ---------------------------------------------------------------- Excel
class Formulas:
    """Resolve referências para trechos de fórmula (lado Excel)."""

    def __init__(self, enderecos: dict[str, str]):
        self.end = enderecos  # id -> "Premissas!$C$9"

    def frag(self, v, media_ref: str | None = None) -> str:
        if v is None:
            return "0"
        if isinstance(v, (int, float)):
            return repr(float(v)) if isinstance(v, float) else str(v)
        if v == "media":
            return media_ref
        m = _TOKEN.fullmatch(v)
        if m:
            return self.end[m.group(1)]
        if v.startswith("="):
            expr = _TOKEN.sub(lambda mm: self.end[mm.group(1)], v[1:])
            if media_ref:
                expr = re.sub(r"\bmedia\b", media_ref, expr)
            return f"({expr})"
        return f'"{v}"'

    def celula(self, v, media_ref: str | None = None):
        """Conteúdo de célula: número fica número (editável); o resto vira fórmula."""
        if v is None:
            return None
        if isinstance(v, (int, float)):
            return v
        return "=" + self.frag(v, media_ref)


def e_entrada(v) -> bool:
    """True quando o valor é digitado (número), não calculado."""
    return isinstance(v, (int, float))
