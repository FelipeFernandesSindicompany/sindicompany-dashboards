"""Índices de reajuste: valores oficiais (BCB/SGS) + projeção do mercado (Focus/BCB).

Para um reajuste no mês M de um ano, o índice acumulado é o dos 12 meses que
terminam no mês anterior (M-1). Meses ainda não publicados são preenchidos com a
taxa mensal equivalente à mediana do Focus para o ano daquele mês.
Nenhum valor é arredondado.
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import date

# código da série mensal (variação % no mês) no SGS e indicador do Focus usado na projeção
SERIES = {
    "IPCA":   {"sgs": 433, "focus": "IPCA", "nome": "IPCA/IBGE"},
    "INPC":   {"sgs": 188, "focus": "IPCA", "nome": "INPC/IBGE"},
    "IGP-M":  {"sgs": 189, "focus": "IGP-M", "nome": "IGP-M/FGV"},
    "IGP-DI": {"sgs": 190, "focus": "IGP-M", "nome": "IGP-DI/FGV"},
    "IPC-FGV": {"sgs": 191, "focus": "IPCA", "nome": "IPC/FGV"},
}
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
CACHE = os.path.join(os.path.dirname(__file__), "..", "data", "previsao", "indices_cache.json")


def pct(x: float) -> str:
    return f"{x * 100:.2f}%".replace(".", ",")


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "previsao-orcamentaria", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


class Indices:
    def __init__(self, hoje: date | None = None, cache: str = CACHE):
        self.hoje = hoje or date.today()
        self.cache = cache
        self.dados = {}
        if os.path.exists(cache):
            self.dados = json.load(open(cache, encoding="utf-8"))
        if self.dados.get("consulta") != self.hoje.isoformat() or self.dados.get("desde") != self.hoje.year - 4:
            self._baixar()

    def _baixar(self):
        d = {"consulta": self.hoje.isoformat(), "desde": self.hoje.year - 4, "mensal": {}, "focus": {}}
        for k, s in SERIES.items():
            ini = f"01/01/{self.hoje.year - 4}"
            serie = _get(f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{s['sgs']}/dados?formato=json&dataInicial={ini}")
            d["mensal"][k] = {f"{x['data'][6:]}-{x['data'][3:5]}": float(x["valor"]) / 100 for x in serie}
        for ind in sorted({s["focus"] for s in SERIES.values()}):
            for ano in (self.hoje.year, self.hoje.year + 1):
                url = ("https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais"
                       f"?$filter=Indicador%20eq%20'{ind}'%20and%20DataReferencia%20eq%20'{ano}'%20and%20baseCalculo%20eq%200"
                       "&$orderby=Data%20desc&$top=1&$select=Data,Mediana&$format=json")
                v = _get(url)["value"]
                if v:
                    d["focus"][f"{ind}|{ano}"] = {"mediana": v[0]["Mediana"] / 100, "data": v[0]["Data"]}
        os.makedirs(os.path.dirname(self.cache), exist_ok=True)
        json.dump(d, open(self.cache, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        self.dados = d

    def mensal_projetado(self, indice: str, ano: int) -> float:
        """Taxa mensal dos meses não publicados de `ano`: o que falta para chegar à mediana do Focus.
        (Se parte do ano já saiu, o Focus anual é 'descontado' do realizado no ano.)"""
        mensal = self.dados["mensal"][indice]
        feitos = [mensal[f"{ano}-{m:02d}"] for m in range(1, 13) if f"{ano}-{m:02d}" in mensal]
        fr = 1.0
        for x in feitos:
            fr *= 1 + x
        resto = 12 - len(feitos)
        return ((1 + self.focus(indice, ano)["mediana"]) / fr) ** (1 / resto) - 1

    def focus(self, indice: str, ano: int) -> dict:
        return self.dados["focus"][f"{SERIES[indice]['focus']}|{ano}"]

    def acumulado(self, indice: str, ate_ano: int, ate_mes: int, meses: int = 12) -> tuple[float, str]:
        """Variação acumulada nos `meses` meses que terminam em ate_mes/ate_ano, com a explicação."""
        mensal = self.dados["mensal"][indice]
        fator, real, proj = 1.0, [], []
        a, m = ate_ano, ate_mes
        seq = []
        for _ in range(meses):
            seq.append((a, m))
            m -= 1
            if m == 0:
                a, m = a - 1, 12
        for a, m in reversed(seq):
            k = f"{a}-{m:02d}"
            if k in mensal:
                x = mensal[k]
                real.append((a, m, x))
            else:
                x = self.mensal_projetado(indice, a)
                proj.append((a, m, x))
            fator *= 1 + x
        taxa = fator - 1
        partes = []
        if real:
            fr = 1.0
            for *_, x in real:
                fr *= 1 + x
            partes.append(f"realizado {MESES[real[0][1]-1]}/{real[0][0] % 100:02d}–{MESES[real[-1][1]-1]}/{real[-1][0] % 100:02d} "
                          f"= {pct(fr - 1)}")
        if proj:
            fp = 1.0
            for *_, x in proj:
                fp *= 1 + x
            anos = sorted({a for a, *_ in proj})
            focus = "; ".join(f"Focus {y} = {pct(self.focus(indice, y)['mediana'])}" for y in anos)
            partes.append(f"projetado {MESES[proj[0][1]-1]}/{proj[0][0] % 100:02d}–{MESES[proj[-1][1]-1]}/{proj[-1][0] % 100:02d} "
                          f"= {pct(fp - 1)} ({focus})")
        return taxa, f"{SERIES[indice]['nome']} 12 meses até {MESES[ate_mes-1]}/{ate_ano % 100:02d}: " + " + ".join(partes)

    def para_reajuste(self, indice: str, ano: int, mes: int) -> tuple[float, str]:
        """Índice de um reajuste aplicado em mes/ano: 12 meses até o mês anterior."""
        a, m = (ano, mes - 1) if mes > 1 else (ano - 1, 12)
        return self.acumulado(indice, a, m)

    def data_focus(self) -> str:
        return max(v["data"] for v in self.dados["focus"].values())


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    ix = Indices()
    for ind, mes in [("IPCA", 1), ("IGP-M", 3), ("IGP-M", 6), ("IGP-DI", 10)]:
        print(ind, mes, ix.para_reajuste(ind, 2027, mes))
