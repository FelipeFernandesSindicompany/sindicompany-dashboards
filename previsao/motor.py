"""Motor de cálculo da Previsão Orçamentária (lado Python).

Espelha exatamente as fórmulas que excel.py escreve; serve para a conferência
automática e para os testes de reprodução.
"""
from __future__ import annotations

from .spec import Valores

# Regra: nenhum valor é arredondado (cota e reajuste vão para a assembleia e precisam ser exatos).

MESES = range(1, 13)


# ------------------------------------------------------------ linhas
def media_linha(linha: dict, spec: dict, v: Valores) -> float:
    if "realizado" in linha:
        base = {r.get("id", r["conta"]): r for r in spec["realizado"]["linhas"]}
        return sum(sum(base[n]["valores"]) / len(base[n]["valores"]) for n in linha["realizado"])
    return v.val(linha.get("media", 0)) or 0.0


def _reaj(base, pct, mes, m):
    if pct is None or mes is None:
        return base
    return base * (1 + (pct if m >= mes else 0))


def valores_linha(linha: dict, media: float, v: Valores) -> list[float]:
    r = linha["regra"]
    t = r["tipo"]
    out = []
    for m in MESES:
        if t == "indice":
            x = _reaj(v.val(r["base"], media), v.val(r.get("pct"), media), v.val(r.get("mes"), media), m)
        elif t == "segmentos":
            partes = sorted(r["partes"], key=lambda p: v.val(p["de"]))
            ativa = partes[0]
            for p in partes:
                if m >= v.val(p["de"]):
                    ativa = p
            x = _reaj(v.val(ativa["base"], media), v.val(ativa.get("pct"), media), v.val(ativa.get("mes"), media), m)
        elif t == "parcelas":
            if m in r["meses"]:
                x = _reaj(v.val(r["base"], media) * r.get("fator", 1), v.val(r.get("pct"), media),
                          v.val(r.get("mes"), media), m)
            else:
                x = 0.0
        elif t == "evento":
            x = v.val(r["valor"], media) if m == v.val(r["mes"], media) else 0.0
        else:
            raise ValueError(f"regra desconhecida: {t}")
        out.append(float(x or 0))
    return out


# ------------------------------------------------------------ cálculo
def calcular(spec: dict) -> dict:
    v = Valores(spec)
    res: dict = {"linhas": [], "grupos": [], "receitas": []}

    outras = [0.0] * 12
    for rec in spec.get("receitas", []):
        med = media_linha(rec, spec, v)
        on = rec.get("considerar", True)
        vals = [med if on else 0.0] * 12
        res["receitas"].append({"conta": rec["conta"], "media": med, "meses": vals})
        outras = [a + b for a, b in zip(outras, vals)]
    res["outras_mes"] = outras
    res["outras_ano"] = sum(outras)

    total = [0.0] * 12
    for g in spec["despesas"]:
        sub = [0.0] * 12
        sub_media = 0.0
        sub_adm = 0.0
        for l in g["linhas"]:
            med = media_linha(l, spec, v)
            vals = valores_linha(l, med, v)
            res["linhas"].append({"grupo": g["grupo"], "conta": l["conta"], "media": med,
                                  "previsto_adm": l.get("previsto_adm"), "meses": vals, "ano": sum(vals)})
            sub = [a + b for a, b in zip(sub, vals)]
            sub_media += med
            sub_adm += l.get("previsto_adm") or 0
        res["grupos"].append({"grupo": g["grupo"], "media": sub_media, "previsto_adm": sub_adm,
                              "meses": sub, "ano": sum(sub)})
        total = [a + b for a, b in zip(total, sub)]
    res["total_mes"] = total
    res["total_ano"] = sum(total)
    res["media_total"] = sum(g["media"] for g in res["grupos"])
    res["previsto_adm_total"] = sum(g["previsto_adm"] for g in res["grupos"])
    res["cenarios"] = cenarios(spec, v, res)
    res["boletos"] = boletos(spec, v, res)
    return res


def _modelo(spec, v, mid):
    cob = spec["cobranca"]
    mod = cob["modelos"][mid]
    fr = v.val(cob["fr_pct"])
    if mod["tipo"] == "perda":
        return v.val(mod["pct"]), 0.0
    if mod["tipo"] == "garantidora":
        taxa = v.val(mod["taxa"])
        k = taxa * (1 + fr)
        fixo = taxa * v.val(mod.get("incide_demais", 1)) * v.val(mod.get("demais", 0)) + v.val(mod.get("fixo_mes", 0))
        return k, fixo
    raise ValueError(mod["tipo"])


def cenarios(spec: dict, v: Valores, res: dict) -> dict:
    cob = spec["cobranca"]
    atual = v.val(cob["emissao_atual"])
    fr = v.val(cob["fr_pct"])
    saldo = v.val(cob.get("saldo_atual"))
    unidades = sum(t["unidades"] for t in spec["boletos"]["tipos"])
    d_ano = res["total_ano"]
    d_mes = d_ano / 12
    o_ano = res["outras_ano"]
    o_mes = o_ano / 12
    out: dict = {}
    for c in spec["cenarios"]:
        k, fixo = _modelo(spec, v, c["modelo"])
        reserva = 0.0
        t = c["tipo"]
        if t == "equilibrio":
            C = (d_mes - o_mes + fixo) / (1 - k)
        elif t == "meta_saldo":
            reserva = max(0.0, (v.val(c["meta_meses"]) * d_mes - saldo) / 12)
            C = (d_mes + reserva - o_mes + fixo) / (1 - k)
        elif t == "reajuste":
            C = atual * (1 + v.val(c["reajuste"]))
        elif t == "emissao":
            C = v.val(c["emissao"])
        elif t == "mesma_sobra":
            C = (d_mes - o_mes + fixo + out[c["de"]]["resultado"] / 12) / (1 - k)
        else:
            raise ValueError(t)
        entra = (C * (1 - k) - fixo) * 12 + o_ano
        resultado = entra - d_ano
        mensal = [C * (1 - k) - fixo + o - d for o, d in zip(res["outras_mes"], res["total_mes"])]
        acum, s = [], 0.0
        for x in mensal:
            s += x
            acum.append(s)
        out[c["id"]] = {
            "nome": c["nome"], "k": k, "fixo": fixo, "reserva": reserva, "emissao": C,
            "reajuste": C / atual - 1, "dif_mes": C - atual, "dif_ano": (C - atual) * 12,
            "fr": C * fr, "cota_fr": C * (1 + fr), "cota_media": C / unidades,
            "entra_ano": entra, "despesa_ano": d_ano, "resultado": resultado,
            "saldo_final": (saldo + resultado) if saldo is not None else None,
            "saldo_meses": ((saldo + resultado) / d_mes) if saldo is not None else None,
            "resultado_mes": mensal, "acumulado": acum,
        }
    return out


def periodos_boleto(itens: list[dict]) -> list[tuple[int, int]]:
    cortes = sorted({i["ate_mes"] for i in itens if i.get("ate_mes")})
    per, ini = [], 1
    for c in cortes:
        per.append((ini, c))
        ini = c + 1
    if ini <= 12:
        per.append((ini, 12))
    return per


def boletos(spec: dict, v: Valores, res: dict) -> dict:
    b = spec["boletos"]
    fr = v.val(spec["cobranca"]["fr_pct"])
    per = periodos_boleto(b.get("itens", []))
    out = {}
    for ti, tipo in enumerate(b["tipos"]):
        cota0 = tipo["cota"]
        itens_atual = sum(i["valores"][ti] for i in b.get("itens", []))
        atual = cota0 * (1 + fr) + itens_atual
        linha = {"atual": atual, "cenarios": {}}
        for cid, c in res["cenarios"].items():
            cota = c["emissao"] * cota0 / v.val(spec["cobranca"]["emissao_atual"])
            frv = cota * fr
            linha["cenarios"][cid] = {
                "cota": cota, "fr": frv,
                "periodos": [cota + frv + sum(i["valores"][ti] for i in b.get("itens", [])
                                              if not i.get("ate_mes") or fim <= i["ate_mes"])
                             for (_, fim) in per],
            }
        out[tipo["nome"]] = linha
    return {"periodos": per, "tipos": out}
