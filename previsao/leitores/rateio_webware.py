"""Leitor do "Quadro de Rateio" (consulta de recebimentos do Webware).

Cada linha: unidade, vencimento, pagamento e os valores das colunas do boleto.
Unidades em aberto aparecem sem valores: o tipo delas é deduzido pela emissão
total da cota (Resumo de Emissões do Realizado), que precisa fechar exatamente.
"""
from __future__ import annotations

import itertools
import re
import sys
from collections import Counter

import pdfplumber

from .realizado_webware import NUM, br

UNID = re.compile(r"^(\d+/\d+)\s+(\d{2}/\d{2}/\d{4})(?:\s+(\d{2}/\d{2}/\d{4}))?\s*(.*)$")


def ler(caminho: str, emissao_cota: float | None = None) -> dict:
    with pdfplumber.open(caminho) as pdf:
        texto = "\n".join(pg.extract_text() or "" for pg in pdf.pages)
    ls = [l.strip() for l in texto.splitlines()]
    ref = re.search(r"referente ao (\d{2})/(\d{4})", texto)
    # cabeçalho em duas linhas: "UNIDADE DATA DATA CONDOMÍNIO PROVISÃO ..." / "VENCTO PAGTO NOVEMBRO/2026 13º/FÉRIAS ..."
    i = next(k for k, l in enumerate(ls) if l.startswith("UNIDADE"))
    cab1 = ls[i].split()[3:]
    cab2 = ls[i + 1].split()[2:]
    colunas = _colunas(cab1, cab2)

    unidades = []
    for l in ls:
        m = UNID.match(l)
        if not m:
            continue
        vals = [br(p) for p in m.group(4).split() if NUM.match(p)]
        unidades.append({"unidade": m.group(1), "pago": bool(m.group(3)), "valores": vals})
    tot = next(([br(p) for p in l.split() if NUM.match(p)] for l in ls if l.startswith("TOTAL GERAL")), None)

    # colunas fixas: as primeiras (cota, provisão, fundo, ...) vêm sempre; as eventuais (correio) só em algumas
    pagas = [u for u in unidades if u["valores"]]
    n_fixas = min(len(u["valores"]) for u in pagas) - 1          # menos o TOTAL
    fixas = colunas[:n_fixas]
    # tipos de unidade pela cota (1ª coluna): cada combinação de valores fixos é um tipo
    combos = Counter(tuple(u["valores"][:n_fixas]) for u in pagas)
    for u in pagas:
        u["combo"] = tuple(u["valores"][:n_fixas])
    abertas = [u for u in unidades if not u["valores"]]

    tipos = sorted(combos, key=lambda c: c[0])
    cont = {c: combos[c] for c in tipos}
    if abertas:
        if emissao_cota is None:
            raise ValueError("Há unidades em aberto no rateio: informe a emissão da cota para deduzir o tipo delas.")
        falta = emissao_cota - sum(c[0] * n for c, n in cont.items())
        sol = [d for d in itertools.product(range(len(abertas) + 1), repeat=len(tipos))
               if sum(d) == len(abertas) and abs(sum(t[0] * k for t, k in zip(tipos, d)) - falta) < 0.005]
        if len(sol) != 1:
            raise ValueError(f"Não deu para deduzir o tipo das {len(abertas)} unidades em aberto (soluções: {sol}).")
        for t, k in zip(tipos, sol[0]):
            cont[t] += k
    letras = "ABCDEFGH"
    res_tipos = [{"nome": f"Unidade tipo {letras[k]}", "unidades": cont[t], "cota": t[0],
                  "itens": {fixas[j]: t[j] for j in range(1, n_fixas)}} for k, t in enumerate(tipos)]
    emissao = sum(t["cota"] * t["unidades"] for t in res_tipos)
    if emissao_cota is not None and abs(emissao - emissao_cota) > 0.005:
        raise ValueError(f"Rateio: unidades × cota = {emissao:,.2f} ≠ emissão {emissao_cota:,.2f}")
    return {
        "referencia": (int(ref.group(1)), int(ref.group(2))) if ref else None,
        "colunas": colunas, "tipos": res_tipos, "unidades": len(unidades),
        "em_aberto": [u["unidade"] for u in abertas], "recebido": tot, "emissao_cota": emissao,
    }


def _colunas(c1: list[str], c2: list[str]) -> list[str]:
    """Junta as duas linhas do cabeçalho (ex.: FUNDO RESERVA / NOVEMBRO/2026 → 'FUNDO RESERVA')."""
    t1 = " ".join(c1)
    # nomes conhecidos do Webware; o que não for reconhecido fica com o texto bruto
    conhecidos = [("CONDOMÍNIO", "Cota condominial"), ("PROVISÃO", "Provisão 13º/Férias"),
                  ("FUNDO RESERVA", "Fundo de Reserva"), ("REPARAÇÃO", "Reparação da Fachada"),
                  ("DESPESA DE", "Despesa de correio"), ("TOTAL DA", "Total da unidade")]
    pos = sorted((t1.find(k), rot) for k, rot in conhecidos if k in t1)
    nomes = [rot for _, rot in pos]
    parc = re.search(r"(\d+)/(\d+)", " ".join(c2))
    if parc and "Reparação da Fachada" in nomes:
        k = nomes.index("Reparação da Fachada")
        nomes[k] = f"Reparação da Fachada {parc.group(1)}/{parc.group(2)}"
    return nomes


if __name__ == "__main__":
    import json
    sys.stdout.reconfigure(encoding="utf-8")
    r = ler(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else None)
    print(json.dumps(r, ensure_ascii=False, indent=1))
