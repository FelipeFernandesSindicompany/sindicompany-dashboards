"""Leitor do "Demonstrativo do Realizado" (sistema Webware — Habitacional e outras).

Devolve, para cada conta do condomínio (ORDINARIA, FUNDO DE RESERVA, ...):
  - despesas: grupos > contas (código, nome, 12 valores, média, total)
  - receitas: nome > 12 valores
  - posicao: Saldo Anterior / Receitas / ... / Saldo Final (12 valores)
  - emissoes: PREVISTO / REALIZADO / INADIMPLÊNCIA do Resumo de Emissões
e confere tudo contra os totais impressos no próprio PDF (lança erro se não fechar).
"""
from __future__ import annotations

import re
import sys

import pdfplumber

NUM = re.compile(r"^-?\d{1,3}(?:\.\d{3})*,\d{2}$")
PCT = re.compile(r"^-?\d{1,3}(?:\.\d{3})*,\d{2}%$")
MES = re.compile(r"^[A-Z]{3}/\d{4}$")
CAB = ("DESPESAS", "RECEITAS", "POSIÇÃO FINANCEIRA", "RESUMO DE EMISSÕES", "SALDOS DE TODAS AS CONTAS")


def br(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def _tokens(linha: str):
    """Separa o rótulo (texto antes do 1º número) dos números e percentuais."""
    partes = linha.split()
    i = 0
    while i < len(partes) and not (NUM.match(partes[i]) or PCT.match(partes[i])):
        i += 1
    rot = " ".join(partes[:i])
    nums = [br(p) for p in partes[i:] if NUM.match(p)]
    pcts = [br(p[:-1]) / 100 for p in partes[i:] if PCT.match(p)]
    return rot, nums, pcts


def _linhas(caminho):
    with pdfplumber.open(caminho) as pdf:
        for pg in pdf.pages:
            ls = (pg.extract_text() or "").splitlines()
            # cabeçalho de página: "Demonstrativo do Realizado" / "Condomínio: ..." ; rodapé "Emitido em ..."
            for l in ls:
                l = l.strip()
                if not l or l.startswith("Demonstrativo do Realizado") or l.startswith("Emitido em"):
                    continue
                yield l


def _nomes_contas(linhas: list[str]) -> list[str]:
    """Nomes das contas do condomínio, lidos do bloco final SALDOS DE TODAS AS CONTAS."""
    try:
        i = next(k for k, l in enumerate(linhas) if l.startswith("SALDOS DE TODAS AS CONTAS"))
    except StopIteration:
        return []
    nomes: list[str] = []
    pend = ""
    for l in linhas[i + 1:]:
        if l.startswith("SALDOS DE TODAS AS CONTAS") or l.startswith("Condomínio:"):
            continue
        if l.startswith("SALDO TOTAL GERAL"):
            break
        rot, nums, _ = _tokens(l)
        if nums:
            nomes.append((pend + " " + rot).strip() if pend else rot)
            pend = ""
        elif nomes and not pend and not rot.isupper():
            nomes[-1] += rot
        else:
            # rótulo quebrado em duas linhas: "PROVISAO P/" + números ... "13o.SALARIO/FERIAS"
            if nomes and nomes[-1].endswith("/"):
                nomes[-1] += rot
            else:
                pend = (pend + " " + rot).strip()
    return nomes


def ler(caminho: str) -> dict:
    linhas = list(_linhas(caminho))
    condominio = next((l.split(":", 1)[1].strip() for l in linhas if l.startswith("Condomínio:")), "")
    nomes = _nomes_contas(linhas)
    chave = {re.sub(r"\s+", "", n): n for n in nomes}

    meses: list[str] = []
    contas: dict[str, dict] = {}
    cur = None          # conta (seção) atual
    bloco = None        # DESPESAS / RECEITAS / POSIÇÃO FINANCEIRA / RESUMO DE EMISSÕES
    sub = None          # PREVISTO / REALIZADO (no resumo de emissões)
    grupo = None
    ult = None          # última conta de despesa lida (para rótulo quebrado)
    apos_subtotal = True

    topo = False        # a linha logo após "Condomínio:" é o nome da conta (cabeçalho de página)
    for l in linhas:
        if l.startswith("Condomínio:"):
            topo = True
            continue
        era_topo, topo = topo, False
        rot, nums, pcts = _tokens(l)
        sem_esp = re.sub(r"\s+", "", l)
        if not nums and sem_esp in chave and (era_topo or chave[sem_esp] != cur or bloco != "DESPESAS"):
            nome = chave[sem_esp]
            if nome != cur:
                cur = nome
                contas.setdefault(cur, {"despesas": [], "receitas": {}, "posicao": {}, "emissoes": {},
                                        "total_despesas": None, "total_receitas": None})
                bloco, grupo, ult, sub, apos_subtotal = None, None, None, None, True
            continue
        cab = next((c for c in CAB if l.startswith(c + " ") and MES.match(l[len(c) + 1:].split()[0] or "")), None)
        if cab:
            if not meses:
                meses = [p for p in l.split() if MES.match(p)]
            if cab == "SALDOS DE TODAS AS CONTAS":
                cur, bloco = None, None
                continue
            if bloco != cab:
                bloco, sub, apos_subtotal, ult = cab, None, True, None
            continue
        if cur is None or bloco is None:
            continue
        c = contas[cur]

        if bloco == "DESPESAS":
            if l.startswith("TOTAL DAS DESPESAS"):
                c["total_despesas"] = {"meses": nums[:12], "media": nums[12], "total": nums[13]}
                continue
            m = re.match(r"^(\d{4,5})(\S.*)$", rot)
            if m and len(nums) >= 14:
                ult = {"codigo": m.group(1), "conta": m.group(2).strip(), "valores": nums[:12],
                       "media": nums[12], "total": nums[13]}
                grupo["linhas"].append(ult)
                apos_subtotal = False
                continue
            if not rot and len(nums) >= 14:      # subtotal do grupo
                grupo["subtotal"] = {"meses": nums[:12], "media": nums[12], "total": nums[13]}
                ult, apos_subtotal = None, True
                continue
            if not nums:
                if ult is not None and not apos_subtotal:
                    # rótulo quebrado: o PDF corta em ~24 caracteres (no meio da palavra quando ela é longa)
                    ult["conta"] += ("" if len(ult["conta"]) >= 24 else " ") + l
                    ult = None
                elif not (grupo and grupo["grupo"] == l and grupo["subtotal"] is None):
                    # (o mesmo grupo repetido no topo da página seguinte continua o anterior)
                    grupo = {"grupo": l, "linhas": [], "subtotal": None}
                    c["despesas"].append(grupo)
                continue
        elif bloco == "RECEITAS":
            if l.startswith("TOTAL DAS RECEITAS"):
                c["total_receitas"] = {"meses": nums[:12], "media": nums[12], "total": nums[13]}
            elif l in ("PREVISTO", "REALIZADO"):
                continue
            elif len(nums) >= 14:
                nome = rot
                k = 2
                while nome in c["receitas"]:
                    nome = f"{rot} ({k})"
                    k += 1
                c["receitas"][nome] = {"valores": nums[:12], "media": nums[12], "total": nums[13]}
        elif bloco == "POSIÇÃO FINANCEIRA":
            if l in ("PREVISTO", "REALIZADO"):
                continue
            if len(nums) >= 12:
                c["posicao"][rot] = nums[:12]
        elif bloco == "RESUMO DE EMISSÕES":
            if l in ("PREVISTO", "REALIZADO"):
                sub = l
                c["emissoes"].setdefault(sub, {})
                continue
            if rot == "INADIMPLÊNCIA":
                c["emissoes"]["INADIMPLÊNCIA"] = nums[:12]
            elif sub and len(nums) >= 12:
                c["emissoes"][sub][rot or "TOTAL"] = nums[:12]

    for c in contas.values():
        c["despesas"] = [g for g in c["despesas"] if g["linhas"]]
    res = {"condominio": condominio, "meses": meses, "contas": contas, "ordem": nomes}
    conferir(res)
    return res


def conferir(r: dict) -> None:
    """Soma das contas = subtotal do grupo = TOTAL DAS DESPESAS; Saldo final fecha."""
    erros = []
    for nome, c in r["contas"].items():
        tot = [0.0] * 12
        for g in c["despesas"]:
            s = [sum(l["valores"][i] for l in g["linhas"]) for i in range(12)]
            if g["subtotal"] and any(abs(a - b) > 0.011 for a, b in zip(s, g["subtotal"]["meses"])):
                erros.append(f"{nome} · {g['grupo']}: soma das contas ≠ subtotal")
            for l in g["linhas"]:
                if abs(sum(l["valores"]) - l["total"]) > 0.011:
                    erros.append(f"{nome} · {l['conta']}: soma dos meses ≠ total")
            tot = [a + b for a, b in zip(tot, s)]
        if c["total_despesas"] and any(abs(a - b) > 0.011 for a, b in zip(tot, c["total_despesas"]["meses"])):
            erros.append(f"{nome}: soma dos grupos ≠ TOTAL DAS DESPESAS")
        if c["total_receitas"]:
            s = [sum(x["valores"][i] for x in c["receitas"].values()) for i in range(12)]
            if any(abs(a - b) > 0.011 for a, b in zip(s, c["total_receitas"]["meses"])):
                erros.append(f"{nome}: soma das receitas ≠ TOTAL DAS RECEITAS")
    if erros:
        raise ValueError("Leitura do Realizado não fechou:\n  " + "\n  ".join(erros))


if __name__ == "__main__":
    import json
    sys.stdout.reconfigure(encoding="utf-8")
    r = ler(sys.argv[1])
    print(r["condominio"], r["meses"][0], "→", r["meses"][-1], "| contas:", r["ordem"])
    for nome, c in r["contas"].items():
        nl = sum(len(g["linhas"]) for g in c["despesas"])
        td = c["total_despesas"]["media"] if c["total_despesas"] else 0
        print(f"  {nome}: {len(c['despesas'])} grupos, {nl} contas de despesa (média {td:,.2f}), "
              f"{len(c['receitas'])} receitas, saldo final {c['posicao'].get('Saldo Final', [None])[-1]}")
    if len(sys.argv) > 2:
        json.dump(r, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
