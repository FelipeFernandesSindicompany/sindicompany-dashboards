"""Gera a planilha de Previsão Orçamentária a partir do cadastro JSON.

    python -m previsao.gerar config/previsao/duo_interlagos_2027.json
    python -m previsao.gerar config/previsao/alvorada_2027.json --sem-recalculo

Depois de gerar, o Excel recalcula e salva o arquivo (para os valores aparecerem
também em visualizadores que não calculam fórmulas) e o resultado é conferido
contra o motor Python: qualquer diferença é listada.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from openpyxl import load_workbook

from . import excel, motor, spec as specmod

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "output" / "previsao"


def recalcular(caminho: Path) -> None:
    """Abre no Excel (COM), recalcula tudo e salva."""
    ps = (
        "$ErrorActionPreference='Stop';"
        "$x=New-Object -ComObject Excel.Application;$x.Visible=$false;$x.DisplayAlerts=$false;"
        f"try{{$w=$x.Workbooks.Open('{caminho}');$x.CalculateFull();$w.Save();$w.Close($true)}}"
        "finally{$x.Quit();[void][Runtime.InteropServices.Marshal]::ReleaseComObject($x)}"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def conferir(caminho: Path, sp: dict, mapa: dict) -> list[str]:
    """Compara os valores calculados pelo Excel com o motor Python."""
    wb = load_workbook(caminho, data_only=True)
    erros = []

    def cmp(rotulo, valor_xl, valor_py, tol=0.005):
        if valor_py is None:
            return
        if valor_xl is None or abs(float(valor_xl) - float(valor_py)) > tol:
            erros.append(f"{rotulo}: Excel={valor_xl} Python={valor_py}")

    sets = [sp] + [dict(specmod.aplicar_variante(sp, v), _variante=v["nome"]) for v in sp.get("variantes", [])]
    for cj, s in zip(mapa["conjuntos"], sets):
        res = motor.calcular(s)
        wp = wb[cj["prev"]["sheet"]]
        for ln in res["linhas"]:
            r = cj["prev"]["linhas"][ln["conta"]]
            cmp(f"[{cj['nome']}] {ln['conta']} média", wp[f"C{r}"].value, ln["media"])
            for i, x in enumerate(ln["meses"]):
                cmp(f"[{cj['nome']}] {ln['conta']} mês {i + 1}", wp[f"{excel.MCOL[i]}{r}"].value, x)
        cmp(f"[{cj['nome']}] total do ano", wp[f"U{cj['prev']['total']}"].value, res["total_ano"])
        wr = wb[cj["resumo"]["sheet"]]
        rows, cols = cj["resumo"]["rows"], cj["resumo"]["cols"]
        for cid, c in res["cenarios"].items():
            for k in ("emissao", "reajuste", "resultado", "entra_ano", "saldo_final"):
                if k in rows:
                    cmp(f"[{cj['nome']}] cenário {cid} {k}", wr[f"{cols[cid]}{rows[k]}"].value, c[k], 1e-6 if k == "reajuste" else 0.005)
        for tnome, t in res["boletos"]["tipos"].items():
            br = cj["resumo"]["boleto"][tnome]
            for k, (cid, c) in enumerate(t["cenarios"].items()):
                col = excel.L(3 + k)
                for p, rp in enumerate(br["periodos"]):
                    cmp(f"[{cj['nome']}] boleto {tnome} {cid} período {p + 1}", wr[f"{col}{rp}"].value, c["periodos"][p])
    wc = wb["Conferência"]
    for row in wc.iter_rows(min_row=4, min_col=1, max_col=5, values_only=True):
        if row[0] and row[4] != "OK":
            erros.append(f"Conferência: {row[0]} → {row[4]} (planilha {row[1]}, esperado {row[2]})")
    return erros


def nome_arquivo(sp: dict) -> str:
    return f"Previsão Orçamentária - {sp['condominio']} {sp['ano']}.xlsx"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cadastro")
    ap.add_argument("--saida", help="pasta de saída (padrão output/previsao)")
    ap.add_argument("--sem-recalculo", action="store_true", help="não abrir no Excel para recalcular/conferir")
    a = ap.parse_args(argv)
    sp = specmod.carregar(a.cadastro)
    pasta = Path(a.saida) if a.saida else SAIDA
    pasta.mkdir(parents=True, exist_ok=True)
    destino = (pasta / nome_arquivo(sp)).resolve()
    mapa = excel.gerar(specmod.carregar(a.cadastro), str(destino))
    res = motor.calcular(sp)
    print(f"Gerado: {destino}")
    print(f"Despesa prevista {sp['ano']}: R$ {res['total_ano']:,.2f}")
    for cid, c in res["cenarios"].items():
        print(f"  {c['nome']:<45} reajuste {c['reajuste'] * 100:7.2f}%  resultado R$ {c['resultado']:>12,.2f}")
    if a.sem_recalculo:
        return 0
    for tentativa in range(3):
        recalcular(destino)
        erros = conferir(destino, sp, mapa)
        # célula vazia = arquivo lido antes de o Excel/OneDrive terminar de gravar: recalcula de novo
        if not any("Excel=None" in e for e in erros):
            break
    if erros:
        print(f"\n{len(erros)} divergência(s) entre Excel e motor:")
        for e in erros[:40]:
            print("  -", e)
        return 1
    print("Excel recalculado e conferido com o motor: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
