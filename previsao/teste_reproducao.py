"""Confere o motor contra os números das planilhas feitas à mão (bloco "referencias_teste" do cadastro).

    python -m previsao.teste_reproducao            # todos os cadastros de config/previsao
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import motor, spec as specmod

RAIZ = Path(__file__).resolve().parent.parent


def conferir(sp: dict) -> list[str]:
    ref = sp.get("referencias_teste") or {}
    erros = []

    def cmp(rot, calc, esp, tol):
        if abs(calc - esp) > tol:
            erros.append(f"{rot}: calculado {calc:.6f} x planilha {esp:.6f}")

    def bloco(res, ref, prefixo=""):
        if "total_ano" in ref:
            cmp(f"{prefixo}despesa do ano", res["total_ano"], ref["total_ano"], 0.01)
        for cid, v in ref.get("reajuste", {}).items():
            cmp(f"{prefixo}reajuste {cid}", res["cenarios"][cid]["reajuste"], v, 0.0005)
        for cid, v in ref.get("resultado", {}).items():
            cmp(f"{prefixo}resultado {cid}", res["cenarios"][cid]["resultado"], v, 0.01)
        for tipo, por_cen in ref.get("boletos", {}).items():
            for cid, v in por_cen.items():
                cmp(f"{prefixo}boleto {tipo} {cid}", res["boletos"]["tipos"][tipo]["cenarios"][cid]["periodos"][0], v, 0.01)  # planilhas antigas arredondavam o boleto

    bloco(motor.calcular(sp), ref)
    for var in sp.get("variantes", []):
        rv = ref.get("variantes", {}).get(var["nome"])
        if rv:
            bloco(motor.calcular(specmod.aplicar_variante(sp, var)), rv, f"[{var['nome']}] ")
    return erros


def main() -> int:
    falhas = 0
    for p in sorted((RAIZ / "config" / "previsao").glob("*.json")):
        if "referencias_teste" not in p.read_text(encoding="utf-8"):   # só cadastros com números de referência
            continue
        sp = specmod.carregar(p)
        if not sp.get("referencias_teste"):
            continue
        erros = conferir(sp)
        print(f"{'OK ' if not erros else 'ERRO'} {p.name}")
        for e in erros:
            print("     -", e)
        falhas += bool(erros)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
