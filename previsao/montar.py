"""Monta o cadastro da Previsão a partir dos documentos (fase 2).

    python -m previsao.montar --realizado <pdf> --rateio <pdf> --contratos <json>
                              [--previsao-adm <xlsx>] [--decisoes <json>] --ano 2027 --saida <json>

Regras padrão por conta (cada uma vira o "Critério da revisão" da linha):
  - Folha (salário, adiantamento, encargos): base = média de 12 meses; dissídio na data-base da CCT.
  - Contrato cadastrado: base = valor atual (último valor regular no Realizado) + média dos avulsos;
    índice do contrato acumulado em 12 meses até o mês anterior ao reajuste; mês = o reajuste observado
    no Realizado (ou o do contrato, se não houver).
  - Conta de valor fixo (mesmo valor em 4 dos últimos 6 meses): base = esse valor; IPCA em jan.
  - IPTU: parcelas nos meses em que foi pago, reajuste do IPTU em jan.
  - Água / energia: tarifa (Sabesp em jan, Enel em jul).
  - Sem lançamento nos últimos 6 meses: zero (sinalizado).
  - Demais: média de 12 meses, IPCA do ano (Focus) em jan.
Tudo que não está nos documentos é premissa "A CONFIRMAR", listada nos pontos de atenção.
Nenhum valor é arredondado.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter

import openpyxl

from .indices import MESES, SERIES, Indices, pct
from .leitores import rateio_webware, realizado_webware


# contas de gasto eventual que não acompanham inflação (não levam IPCA)
SEM_INDICE = ("HONORARIO", "CUSTAS", "JUDICIA", "ASSEMBLEIA", "REUNIAO", "PATRIMONIO")

# Papel de cada conta no perfil do condomínio (config/previsao/perfis/): decide qual regra de cálculo vale.
PAPEIS = {
    "salario": "Salário",
    "adiantamento": "Adiantamento de salário",
    "decimo_terceiro": "13º salário",
    "encargo": "Encargo da folha (INSS, FGTS, PIS, IR, contribuição)",
    "beneficio": "Benefício da CCT (VA/VR)",
    "contrato": "Contrato de fornecedor",
    "vinculada_adm": "Serviço cobrado pela administradora (segue a taxa)",
    "agua": "Água (Sabesp)",
    "energia": "Energia (Enel)",
    "iptu": "IPTU",
    "tarifa_bancaria": "Tarifa bancária (sem reajuste)",
    "sem_indice": "Gasto eventual sem reajuste",
    "incorporada": "Incorporada em outra conta",
    "fora": "Não prevista (zerar)",
    "padrao": "Regra geral (valor fixo, média ou critério da adm.)",
}
PAPEIS_SUBCONTA = {
    "ordinaria": "Ordinária (base da previsão)",
    "provisao_13": "Provisão 13º / Férias",
    "fundo_reserva": "Fundo de Reserva",
    "fundo_trabalhista": "Fundo trabalhista (rescisões)",
    "outra": "Outra (obras, melhorias, fachada…): fora da previsão ordinária",
}


def sugerir_subconta(nome: str) -> tuple[str, str]:
    n = norm(nome)
    if n.startswith("ORDINARIA") or n in ("CONTA ORDINARIA", "CONTA CONDOMINIO", "CONDOMINIO"):
        return "ordinaria", "nome da subconta"
    if "PROVISAO" in n and "13" in n:
        return "provisao_13", "nome cita provisão e 13º"
    if "FUNDO" in n and "RESERVA" in n:
        return "fundo_reserva", "nome cita fundo de reserva"
    if "CLT" in n or "TRABALHIST" in n or "RESCIS" in n:
        return "fundo_trabalhista", "nome cita CLT/trabalhista"
    return "outra", "subconta de obra/melhoria ou específica do condomínio"


def sugerir_papel(l: dict, grupo: str, c: dict | None, vinculada: bool, trocada: bool) -> tuple[str, str]:
    """Papel sugerido para a conta, com o motivo (mostrado na revisão do perfil)."""
    n = norm(l["conta"])
    pessoal = grupo.startswith("PESSOAL")
    if "13" in n and "SALARIO" in n:
        return "decimo_terceiro", "nome cita 13º salário"
    if pessoal and n.startswith("SALARIO"):
        return "salario", "grupo Pessoal, nome Salário"
    if pessoal and "ADIANTAMENTO" in n:
        return "adiantamento", "grupo Pessoal, nome Adiantamento"
    if pessoal and any(k in n for k in ("INSS", "FGTS", "PIS", "CONTRIBUICAO SINDICAL", "IMPOSTO DE RENDA")):
        return "encargo", "encargo sobre a folha"
    if "BENEFICIO" in n:
        return "beneficio", "nome cita benefício"
    if c:
        return "contrato", f"contrato enviado: {c['servico']} ({c['fornecedor']})"
    if vinculada:
        return "vinculada_adm", "serviço que a administradora cobra à parte"
    if "IMPOSTO PREDIAL" in n or "IPTU" in n:
        return "iptu", "nome cita IPTU"
    if "AGUA" in n:
        return "agua", "nome cita água"
    if "ENERGIA" in n:
        return "energia", "nome cita energia"
    if trocada:
        return "incorporada", "parou quando outra conta do mesmo grupo começou com valor parecido"
    if any(k in n for k in SEM_INDICE):
        return "sem_indice", "despesa de processo, assembleia ou patrimônio: não acompanha preço"
    if any(k in n for k in ("BANCARI", "TARIFA")):
        return "tarifa_bancaria", "nome cita tarifa/despesa bancária"
    return "padrao", "sem regra específica"


def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()


def moeda(x: float) -> str:
    return f"R$ {x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def rot_mes(m: int, ano: int) -> str:
    return f"{MESES[m - 1]}/{ano % 100:02d}"


# ------------------------------------------------------------ análise de uma série de 12 meses
def valor_regular(vals: list[float]) -> tuple[float | None, int | None]:
    """Valor recorrente atual e o mês (índice 0..11) do último reajuste observado.

    Recorrente = valor mais frequente dos últimos 6 meses (2+ vezes). Se depois da última vez que ele
    aparece surge um valor até 15% maior, esse é o novo valor (reajuste)."""
    ult6 = [(i, v) for i, v in enumerate(vals) if i >= 6 and v > 0]
    cont = Counter(round(v, 2) for _, v in ult6)
    if not cont or cont.most_common(1)[0][1] < 2:
        return None, None
    top = max(cont.values())
    moda = max((v for v, n in cont.items() if n == top), key=lambda v: max(i for i, x in ult6 if round(x, 2) == v))
    ultimo = max(i for i, x in ult6 if round(x, 2) == moda)
    atual = moda
    for i, v in ult6:
        if i > ultimo and moda < v <= moda * 1.15:
            atual = v
    # mês do último degrau: o valor sobe para perto do atual (±1%) vindo de um valor menor
    passo = None
    for i in range(1, 12):
        if atual * 0.99 <= vals[i] <= atual * 1.01 and 0 < vals[i - 1] < atual * 0.98:
            passo = i
    return atual, passo


def valor_anterior(vals: list[float], passo: int | None, atual: float) -> float:
    """Valor regular antes do último reajuste (o mais frequente antes do degrau)."""
    if passo is None:
        return atual
    cont = Counter(round(v, 2) for v in vals[:passo] if v > 0)
    return cont.most_common(1)[0][0] if cont else atual


def avulsos(vals: list[float], anterior: float, atual: float, passo: int | None, desde: int) -> float:
    """Média mensal do que foi pago além do valor regular da época (serviços extras na mesma conta).

    Líquido: um mês pago a menos compensa um pago a mais (ex.: fatura dividida entre out e nov)."""
    n = 12 - desde
    extra = 0.0
    for i in range(desde, 12):
        reg = anterior if passo is not None and i < passo else atual
        extra += vals[i] - reg
    return max(0.0, extra / n) if n else 0.0


def pct_txt(x: float) -> str:
    """Percentual sem zeros sobrando: 0,1 -> '10%', 0,0897 -> '8,97%'."""
    t = f"{x * 100:.4f}".rstrip("0").rstrip(".")
    return t.replace(".", ",") + "%"


def descreve_media(v, med, rot_m, adm=None) -> str:
    """Critério legível para uma linha prevista pela média real."""
    nz = [(i, x) for i, x in enumerate(v) if x]
    if not nz:
        txt = "Sem lançamento em 12 meses."
    elif len(nz) <= 4:
        vals = {round(x, 2) for _, x in nz}
        if len(vals) == 1:
            det = f"{len(nz)} × {moeda(nz[0][1])} em 12 meses" if len(nz) > 1 else f"{moeda(nz[0][1])} em {rot_m[nz[0][0]]}"
        else:
            det = "; ".join(f"{moeda(x)} em {rot_m[i]}" for i, x in nz)
        txt = f"Gasto eventual ({det}) provisionado por mês: {moeda(med)}."
    else:
        mn, mx = min(x for _, x in nz), max(x for _, x in nz)
        if len(nz) < 12:
            txt = f"Base = média real ({moeda(med)}; {len(nz)} lançamentos em 12 meses, de {moeda(mn)} a {moeda(mx)})."
        elif mx > mn * 1.15:
            txt = f"Base = média real ({moeda(med)}; oscila {moeda(mn)}–{moeda(mx)})."
        else:
            txt = f"Base = média real ({moeda(med)})."
    if adm is not None and med:
        if not adm:
            txt += " Adm. zerou."
        elif abs(adm / med - 1) > 0.10:
            txt += f" Adm. previu {moeda(adm)} ({'+' if adm > med else ''}{pct(adm / med - 1)} sobre a média)."
    return txt


def criterio_adm(serie, atual, ano_atual):
    """Segue a planilha da administradora quando ela parte do valor atual e mostra um critério claro.

    Devolve (base, pct|None, mes, texto) ou None."""
    if not serie or not atual or not any(serie):
        return None
    a0 = serie[0]
    degraus = [i for i in range(1, 12) if abs(serie[i] - serie[i - 1]) > 0.005]
    if abs(a0 - atual) <= 0.005 * atual:
        if (len(degraus) == 1 and serie[degraus[0]] > a0
                and all(abs(x - serie[degraus[0]]) < 0.005 for x in serie[degraus[0]:])):
            k = degraus[0]
            p = serie[k] / a0 - 1
            return (a0, p, k + 1, f"Valor atual {moeda(a0)}; a partir de {MESES[k]} passa a {moeda(serie[k])} "
                                  f"(+{pct_txt(p)}), critério da adm. Sem contrato entre os documentos.")
        return None
    if not degraus:
        r = a0 / atual - 1
        if r > 0 and abs(r * 1000 - round(r * 1000)) < 1e-6:
            return (atual, r, 1, f"Valor atual {moeda(atual)}; +{pct_txt(r)} em jan, critério da adm. "
                                  "Sem contrato entre os documentos.")
        if abs(a0 - round(a0)) > 0.005:
            return (a0, None, 1, f"Pago {moeda(atual)} fixo em {ano_atual}; a adm. previu {moeda(a0)} (valor exato, "
                                  "provavelmente novo plano). Sem %. Confirmar.")
    return None


def degrau_adm(serie):
    """% do primeiro degrau na planilha da adm. (para comparar com o índice do contrato)."""
    if not serie:
        return None
    for k in range(1, 12):
        if serie[k - 1] > 0 and serie[k] > serie[k - 1] * 1.001:
            return serie[k] / serie[k - 1] - 1, k + 1
    return None


# ------------------------------------------------------------ montagem
def montar(a) -> dict:
    ano = a.ano
    real = realizado_webware.ler(a.realizado)
    # perfil do condomínio (confirmado por pessoa): papel de cada subconta e de cada conta. Sem perfil, vale a sugestão.
    perfil = getattr(a, "perfil", None) or {}
    p_sub, p_contas = perfil.get("subcontas", {}), perfil.get("contas", {})
    sub_papel: dict[str, dict] = {}
    for nome_s in real["contas"]:
        sug, mot = sugerir_subconta(nome_s)
        sub_papel[nome_s] = {"papel": p_sub.get(nome_s, {}).get("papel") or sug, "sugerido": sug, "motivo": mot}
    ord_nome = next((k for k, v in sub_papel.items() if v["papel"] == "ordinaria"), None)
    if ord_nome is None:
        raise ValueError("Nenhuma subconta do Realizado está marcada como Ordinária no perfil do condomínio.")
    ordi = real["contas"][ord_nome]
    perfil_usado = {"condominio": real.get("condominio", ""), "subcontas": sub_papel, "contas": {}}
    meses_base = real["meses"]                                     # ['DEZ/2025', ..., 'NOV/2026']
    m_ini, m_fim = meses_base[0], meses_base[-1]
    mes_fim = MESES.index(m_fim[:3].lower()) + 1
    ano_fim = int(m_fim[4:])
    base_periodo = f"{m_ini[:3].lower()}/{m_ini[-2:]}–{m_fim[:3].lower()}/{m_fim[-2:]}"
    rot_m = [f"{m[:3].lower()}/{m[-2:]}" for m in meses_base]

    em = ordi["emissoes"]
    emissao_ult = em["PREVISTO"]["COTAS DO MES"][-1]
    rat = rateio_webware.ler(a.rateio, emissao_ult)
    contratos = json.load(open(a.contratos, encoding="utf-8"))["contratos"]
    # o perfil diz em qual conta cada contrato é lançado (vale sobre o que o leitor de contratos achou)
    for cod, pc in p_contas.items():
        if pc.get("papel") == "contrato" and pc.get("contrato"):
            alvo = next((c_ for c_ in contratos if c_["id"] == pc["contrato"]), None)
            if alvo:
                for c_ in contratos:
                    if c_.get("conta") == cod and c_ is not alvo:
                        c_["conta"] = None
                alvo["conta"] = cod
    for c_ in contratos:                    # contrato apontado para conta que o perfil diz não ser de contrato
        pc = p_contas.get(c_.get("conta") or "")
        if pc and pc.get("papel") != "contrato":
            c_["conta"] = None
    por_conta = {c["conta"]: c for c in contratos if c.get("conta")}
    dec = json.load(open(a.decisoes, encoding="utf-8")) if a.decisoes else {}
    ix = Indices()
    data_focus = "/".join(reversed(ix.data_focus().split("-")))

    avisos: list[str] = []          # pontos de atenção (avulsos)
    confirmar: list[str] = []       # premissas sem documento
    estimados: list[str] = []       # valores oficiais ainda não publicados
    sem_lanc: list[str] = []        # contas paradas, mantidas pela média
    mes_dif: list[str] = []         # contrato reajusta num mês, Realizado mostra outro
    conferir: list[str] = []        # lançamentos a conferir com a administradora
    ind_contratos: list[str] = []   # resumo dos índices por contrato
    jardim_avisos: list[str] = []   # contrato x pago
    indices: dict[str, dict] = {}

    def indice(id_, nome, taxa, fonte):
        if id_ not in indices:
            indices[id_] = {"id": id_, "nome": nome, "taxa": taxa, "fonte": fonte}
        return "{" + id_ + "}"

    def decisao(chave, padrao, texto):
        if chave in dec:
            return dec[chave], False
        confirmar.append(texto)
        return padrao, True

    # índices gerais
    ipca_ano = ix.focus("IPCA", ano)["mediana"]
    IPCA = indice(f"ipca{ano % 100}", f"IPCA {ano} (Focus) — itens de preço sem contrato", ipca_ano,
                  f"Boletim Focus/BCB de {data_focus}: mediana do IPCA {ano} = {pct(ipca_ano)}. Aplicado em jan "
                  "a materiais, serviços sem contrato e taxas diversas.")

    ref = json.load(open(a.referencias, encoding="utf-8"))
    cct = ref["cct_condominios"]
    data_base = cct["data_base"]
    estim = "" if cct.get("proxima_assinada") else (
        f"ESTIMADO: a CCT {ano}/{ano + 1} ainda não foi assinada; repete a última registrada. ")
    DIS = indice("dissidio", f"Dissídio da folha — CCT {ano}/{ano + 1} ({rot_mes(data_base, ano)})", cct["salario"],
                 estim + cct["detalhe"] + " Fonte: " + cct["fontes"][0])
    VAVR = indice("vavr", f"Benefícios (VA/VR) — CCT {ano}/{ano + 1} ({rot_mes(data_base, ano)})", cct["vavr"],
                  estim + "VA/VR da última CCT: " + pct(cct["vavr"]) + ".")
    if not cct.get("proxima_assinada"):
        estimados.append(f"CCT {ano}/{str(ano + 1)[2:]} (folha em {rot_mes(data_base, ano)}): repetidos "
                         f"{pct_txt(cct['salario'])} de salário e {pct_txt(cct['vavr'])} de VA/VR")
    # a média de 12 meses tem meses antes do último dissídio: leva ao nível atual
    db_idx = next((i for i, m in enumerate(rot_m) if m.startswith(MESES[data_base - 1])), None)

    def nivel_atual(v, taxa):
        if not db_idx:
            return sum(v) / 12, "Base = média de 12 meses."
        b = (sum(x * (1 + taxa) for x in v[:db_idx]) + sum(v[db_idx:])) / 12
        return b, (f"Base = 12 meses no nível atual: {rot_m[0]}–{rot_m[db_idx - 1]} × {1 + taxa:.2f}".replace(".", ",")
                   + f" (CCT {cct['vigente']}) + {rot_m[db_idx]}–{rot_m[-1]} = {moeda(b)}.")

    # saída de funcionário: fundo trabalhista pagou no período (provável rescisão)
    rescisao = None
    for nome_c, conta_c in real["contas"].items():
        if sub_papel[nome_c]["papel"] == "fundo_trabalhista":
            tot = [sum(l_["valores"][i_] for g_ in conta_c["despesas"] for l_ in g_["linhas"]) for i_ in range(12)]
            if any(tot):
                k_ = max(range(12), key=lambda i_: tot[i_])
                rescisao = (rot_m[k_], f"{nome_c.title().replace('Clt', 'CLT')} pagou {moeda(tot[k_])} em {rot_m[k_]}, "
                                       "provável rescisão")

    def tarifa(id_, nome, chave):
        t = ref[chave]
        if not t.get("oficial"):
            estimados.append(t.get("curto", nome))
        return indice(id_, nome, t["taxa"], ("" if t.get("oficial") else "ESTIMADO. ") + t["detalhe"]
                      + " Fonte: " + t["fontes"][0]), t["mes"]

    def nivel_tarifa(v, chave):
        """Média de 12 meses na tarifa atual: meses antes do último reajuste corrigidos por ele
        (ou deixados de fora, quando o % anterior não é conhecido)."""
        t = ref[chave]
        ult = t.get("ultimo") or {}
        k = next((i_ for i_, m_ in enumerate(rot_m) if m_.startswith(MESES[t["mes"] - 1])), None)
        if not k:
            return sum(v) / 12, "Base = média de 12 meses (consumo)."
        if ult.get("taxa"):
            b = (sum(x * (1 + ult["taxa"]) for x in v[:k]) + sum(v[k:])) / 12
            return b, (f"Base = 12 meses na tarifa atual ({rot_m[0]}–{rot_m[k - 1]} corrigidos pelos "
                       f"{pct_txt(ult['taxa'])} de {rot_m[k]}) = {moeda(b)}.")
        b = sum(v[k:]) / (12 - k)
        return b, f"Base = média {rot_m[k]}–{rot_m[-1]} (já na tarifa atual) = {moeda(b)}."

    # contas trocadas: uma para quando a outra começa (mesmo grupo, valor parecido) -> a antiga não é prevista
    # (ou várias: ex. Tarifa Bancária + Despesas Administrativas viram Despesas Bancárias no mesmo mês)
    trocadas: dict[str, tuple] = {}
    for g in ordi["despesas"]:
        for y in g["linhas"]:
            ini_y = next((i for i, z in enumerate(y["valores"]) if z), 12)
            if not 3 <= ini_y <= 9 or not all(y["valores"][ini_y:]):
                continue
            my = sum(y["valores"][ini_y:]) / (12 - ini_y)
            velhas = []
            for x in g["linhas"]:
                fim_x = max((i for i, z in enumerate(x["valores"]) if z), default=None)
                if x is y or fim_x != ini_y - 1 or fim_x < 2 or not all(x["valores"][fim_x - 2:fim_x + 1]):
                    continue
                velhas.append((x, sum(x["valores"][fim_x - 2:fim_x + 1]) / 3))
            velhas.sort(key=lambda t: -t[1])
            # quantas antigas somam o valor da nova: a combinação (maiores primeiro) mais próxima, entre 0,5× e 2×
            cand = [(abs(my / s_ - 1), k_) for k_ in range(1, len(velhas) + 1)
                    for s_ in [sum(m for _, m in velhas[:k_])] if 0.5 <= my / s_ <= 2]
            k = min(cand)[1] if cand else 0
            for x, _ in velhas[:k]:
                trocadas[x["codigo"]] = (y, ini_y - 1, ini_y)
            if k:
                nomes = " e ".join(x["conta"].title() for x, _ in velhas[:k])
                conferir.append(f"{nomes} {'pararam' if k > 1 else 'parou'} em {rot_m[ini_y - 1]} e {y['conta'].title()} "
                                f"começou em {rot_m[ini_y]}: tratada{'s' if k > 1 else ''} como a mesma despesa "
                                "(prevista só na nova)")

    # ---------------------------------------------- linhas de despesa
    provisao = next((k for k, v in sub_papel.items() if v["papel"] == "provisao_13"), None)
    adm_c = next((c_ for c_ in contratos if c_.get("id") == "adm"), None)
    proibe_tarifa = None
    if adm_c and any("tarifa" in norm(x).lower() for x in adm_c.get("nao_cobrar", [])):
        proibe_tarifa = (adm_c["fornecedor"].split()[0].title(), "; ".join(adm_c["nao_cobrar"]).lower())
    despesas = []
    adm_prev, adm_mes = ler_previsao_adm(a.previsao_adm) if a.previsao_adm else ({}, {})
    usados_contrato = set()
    vinculadas = {cod: c_ for c_ in contratos for cod in c_.get("contas_vinculadas", [])
                  if p_contas.get(cod, {}).get("papel", "vinculada_adm") == "vinculada_adm"}
    if adm_c:
        for cod, pc in p_contas.items():
            if pc.get("papel") == "vinculada_adm":
                vinculadas[cod] = adm_c
    todas_ord = {l_["codigo"]: l_ for g_ in ordi["despesas"] for l_ in g_["linhas"]}
    res_contrato: dict[str, tuple] = {}
    pend_vinc: list[tuple] = []
    decimo = None
    for g in ordi["despesas"]:
        linhas = []
        for l in g["linhas"]:
            v = l["valores"]
            n = norm(l["conta"])
            med = l["media"]
            regra, rot, crit = None, None, None
            ult6_zero = all(x == 0 for x in v[6:])
            inicio = next((i for i, x in enumerate(v) if x), 12)
            regular, passo = valor_regular(v)
            c = por_conta.get(l["codigo"])
            adm = adm_prev.get(l["codigo"])
            serie_adm = adm_mes.get(l["codigo"])
            atual_rec = regular or (sum(v[inicio:]) / (12 - inicio) if 3 <= inicio < 12 and all(v[inicio:]) else None)
            if serie_adm and v[-1] and abs(serie_adm[0] - v[-1]) <= 0.005 * v[-1]:
                atual_rec = v[-1]                       # a adm. parte do último valor pago
            sug, motivo = sugerir_papel(l, g["grupo"], c, l["codigo"] in vinculadas, l["codigo"] in trocadas)
            pc = p_contas.get(l["codigo"])
            papel = pc["papel"] if pc and pc.get("papel") in PAPEIS else sug
            perfil_usado["contas"][l["codigo"]] = {
                "nome": l["conta"], "grupo": g["grupo"], "papel": papel, "sugerido": sug, "motivo": motivo,
                "media": med, **({"contrato": c["id"]} if c and papel == "contrato" else {}),
                **({"destino": (pc or {}).get("destino") or trocadas[l["codigo"]][0]["codigo"]}
                   if papel == "incorporada" and ((pc or {}).get("destino") or l["codigo"] in trocadas) else {})}
            if papel == "contrato" and not c:
                conferir.append(f"{l['conta'].title()}: o perfil diz que é conta de contrato, mas nenhum contrato enviado "
                                "foi ligado a ela. Prevista pela regra geral; anexar o contrato")
                papel = "padrao"
            if papel == "vinculada_adm" and l["codigo"] not in vinculadas:
                papel = "padrao"
            if papel == "incorporada" and "destino" not in perfil_usado["contas"][l["codigo"]]:
                papel = "padrao"
            cadm = None if papel not in ("padrao", "sem_indice", "tarifa_bancaria") else                 criterio_adm(serie_adm, atual_rec, ano_fim)

            if papel == "fora":
                regra, rot = {"tipo": "indice", "base": 0}, "—"
                crit = "Não prevista: decisão registrada no perfil do condomínio."
            elif papel == "decimo_terceiro":
                origem = dec.get("origem_13", "Provisão" if provisao else "Ordinária")
                if origem == "Provisão":
                    regra, rot = {"tipo": "indice", "base": 0}, "—"
                    sp = real['contas'][provisao]['posicao']['Saldo Final'][-1]
                    pagos = [rot_m[i_] for i_, x in enumerate(v) if x]
                    crit = "Pago pela conta Provisão 13º/Férias. Linha zerada na Ordinária."
                    if sum(v):
                        crit += f" Em {ano_fim} a Ordinária pagou {moeda(sum(v))} em {', '.join(pagos)}: pedir estorno."
                        decimo = {"valor": sum(v), "meses": pagos, "codigo": l["codigo"], "saldo_prov": sp}
                else:
                    regra, rot = {"tipo": "indice", "base": med, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
                    crit = f"Média de 12 meses ({moeda(sum(v))} no ano ÷ 12). Pago pela Ordinária em 2026."
            elif papel == "salario":
                b_n, crit_n = nivel_atual(v, cct["salario"])
                if adm and serie_adm and abs(serie_adm[0] / b_n - 1) <= 0.05:
                    b = serie_adm[0]
                    crit = f"Base da adm. ({moeda(b)}; folha conhecida por ela"
                    if db_idx:
                        crit += (f"; no Realizado, {rot_m[db_idx]} = {moeda(v[db_idx])}, já com os "
                                 f"{pct_txt(cct['salario'])} da CCT {cct['vigente']}")
                    crit += ")."
                else:
                    b, crit = b_n, crit_n
                regra, rot = {"tipo": "indice", "base": b, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
                crit += f" Próximo dissídio em {rot_mes(data_base, ano)}."
            elif papel == "adiantamento":
                if db_idx and 12 - db_idx >= 2:            # meses já pagos com o dissídio
                    b = sum(v[db_idx:]) / (12 - db_idx)
                    crit = (f"Base = média {rot_m[db_idx]}–{rot_m[-1]} (já com o dissídio de {rot_m[db_idx]}) = {moeda(b)}; "
                            f"de {rot_m[6]} a {rot_m[db_idx - 1]} oscilou {moeda(min(v[6:db_idx]))}–{moeda(max(v[6:db_idx]))}.")
                else:
                    b = sum(v[6:]) / 6
                    crit = f"Base = média recente ({rot_m[6]}–{rot_m[-1]}) = {moeda(b)}."
                if adm and abs(adm / med - 1) > 0.10:
                    crit += f" Adm. previu {moeda(adm)} ({'+' if adm > med else ''}{pct(adm / med - 1)} sobre o realizado)."
                crit += " Confirmar com a folha."
                regra, rot = {"tipo": "indice", "base": b, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
            elif papel == "encargo":
                regra, rot = {"tipo": "indice", "base": med, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
                crit = (f"Base = média de 12 meses ({moeda(med)}"
                        + (f"; já embute a queda após {rescisao[0]}: {rescisao[1]}" if rescisao else "")
                        + f"). Encargo acompanha a folha: próximo dissídio em {rot_mes(data_base, ano)}.")
            elif papel == "beneficio":
                b, crit = nivel_atual(v, cct["vavr"])
                if db_idx:
                    antes = sum(v[:db_idx]) / db_idx * (1 + cct["vavr"])
                    depois = sum(v[db_idx:]) / (12 - db_idx)
                    if depois > antes * 1.03:
                        crit += (f" ATENÇÃO: {rot_m[db_idx]}–{rot_m[-1]} rodaram {moeda(depois)}/mês, acima dos "
                                 f"+{pct_txt(cct['vavr'])}: conferir na folha se entrou benefício novo.")
                regra, rot = {"tipo": "indice", "base": b, "pct": VAVR, "mes": data_base}, f"CCT: VA/VR ({rot_mes(data_base, ano)})"
                crit += f" Próximo reajuste em {rot_mes(data_base, ano)}."
            elif papel == "contrato":                              # contrato enviado
                usados_contrato.add(c["id"])
                regra, rot, crit = linha_contrato(l, c, regular, passo, ix, ano, indice, jardim_avisos, rot_m, dec, ref,
                                                  mes_dif, ind_contratos, serie_adm)
                res_contrato[c["id"]] = (regra.get("pct"), regra.get("mes"), rot)
            elif papel == "vinculada_adm":
                cv = vinculadas[l["codigo"]]
                fixo = regular and Counter(round(x, 2) for x in v[6:])[round(regular, 2)] >= 4
                b = regular if fixo else med
                crit = ((f"Valor atual {moeda(b)}/mês." if fixo else descreve_media(v, med, rot_m))
                        + f" Serviço cobrado pela {cv['fornecedor'].split()[0]}: segue o reajuste da taxa de administração.")
                regra, rot = {"tipo": "indice", "base": b}, None
                pend_vinc.append((regra, cv["id"]))
            elif papel == "iptu":
                meses_pg = [i for i, x in enumerate(v) if x]
                p, _ = tarifa("iptu", f"IPTU São Paulo — reajuste em jan/{ano % 100}", "iptu")
                parc = sorted({(mes_fim + i + 1) % 12 or 12 for i in meses_pg})   # meses do calendário
                regra = {"tipo": "parcelas", "base": v[meses_pg[-1]], "meses": parc, "pct": p, "mes": 1}
                rot = f"IPTU (jan/{ano % 100})"
                crit = (f"{len(parc)} parcelas de {moeda(v[meses_pg[-1]])} ({rot_mes(parc[0], ano)} a {rot_mes(parc[-1], ano)}), "
                        "como no carnê de 2026, reajustadas pelo IPTU.")
            elif papel == "agua":
                p, m = tarifa("sabesp", f"Sabesp — reajuste em {rot_mes(ref['sabesp']['mes'], ano)} (água e esgoto)", "sabesp")
                b, crit = nivel_tarifa(v, "sabesp")
                crit += f" +{pct_txt(ref['sabesp']['taxa'])} em {MESES[m - 1]} ({ref['sabesp'].get('curto', 'Sabesp')})."
                regra, rot = {"tipo": "indice", "base": b, "pct": p, "mes": m}, f"Sabesp ({rot_mes(m, ano)})"
            elif papel == "energia":
                p, m = tarifa("enel", f"Enel SP — reajuste em {rot_mes(ref['enel']['mes'], ano)} (energia)", "enel")
                b, crit = nivel_tarifa(v, "enel")
                crit += f" Novo reajuste em {rot_mes(m, ano)}" + ("." if ref["enel"].get("oficial") else " (estimado).")
                regra, rot = {"tipo": "indice", "base": b, "pct": p, "mes": m}, f"Enel ({rot_mes(m, ano)})"
            elif papel == "incorporada":
                y = todas_ord.get(perfil_usado["contas"][l["codigo"]]["destino"], {"conta": "?", "valores": [0] * 12})
                iy = next((i_ for i_, z in enumerate(y["valores"]) if z), 11)
                regra, rot = {"tipo": "indice", "base": 0}, "—"
                crit = f"Incorporada em {y['conta'].title()} desde {rot_m[iy]} (prevista lá)."
            elif cadm:
                b, p_, m_, crit = cadm
                regra = {"tipo": "indice", "base": b} if p_ is None else {"tipo": "indice", "base": b, "pct": p_, "mes": m_}
                rot = "Valor da adm." if p_ is None else f"Adm. +{pct_txt(p_)} ({rot_mes(m_, ano)})"
                if any(k in n for k in ("SINDICO", "ADMINISTRA")):
                    estimados.append(f"{l['conta'].title()} sem contrato nos documentos"
                                     + (f" (mantido o % da adm., {pct_txt(p_)})" if p_ else ""))
            elif ult6_zero:
                ultimo = max((i for i, x in enumerate(v) if x), default=None)
                if ultimo is None:
                    regra, rot, crit = {"tipo": "indice", "base": 0}, "—", "Sem lançamento em 12 meses."
                else:
                    regra, rot = {"tipo": "indice", "base": med, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                    crit = descreve_media(v, med, rot_m, adm) + f" Nada desde {rot_m[ultimo]}: mantida a média (regra)."
                    sem_lanc.append(f"{l['conta'].title()} (nada desde {rot_m[ultimo]}, {moeda(med)}/mês)")
            elif regular and Counter(round(x, 2) for x in v[6:])[round(regular, 2)] >= 4:
                regra, rot = {"tipo": "indice", "base": regular, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = f"Valor fixo de {moeda(regular)}/mês. Sem contrato entre os documentos: IPCA em jan."
                if any(k in n for k in ("SINDICO", "ADMINISTRA")):
                    estimados.append(f"{l['conta'].title()} sem contrato nos documentos (IPCA em jan)")
            elif inicio >= 3 and all(x for x in v[inicio:]):
                b = sum(v[inicio:]) / (12 - inicio)
                regra, rot = {"tipo": "indice", "base": b, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = f"Começou em {rot_m[inicio]}: base = média desde então ({moeda(b)})."
                if adm is not None and abs(adm / b - 1) > 0.10:
                    crit += f" Adm. previu {moeda(adm)}."
            else:
                regra, rot = {"tipo": "indice", "base": med, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = descreve_media(v, med, rot_m, adm)

            # despesas que não acompanham preço (processo, assembleia, patrimônio) e tarifas bancárias: sem índice
            if papel == "sem_indice" and regra.get("pct"):
                regra = {k_: v_ for k_, v_ in regra.items() if k_ not in ("pct", "mes")}
                rot = "Sem índice (eventual)"
                crit += " Gasto eventual, não acompanha preço: sem reajuste."
            elif papel == "tarifa_bancaria" and regra.get("pct"):
                regra = {k_: v_ for k_, v_ in regra.items() if k_ not in ("pct", "mes")}
                rot = "Sem reajuste"
                if proibe_tarifa:
                    rot = "Sem reajuste (contestar)"
                    crit += (f" O contrato da {proibe_tarifa[0]} proíbe cobrar {proibe_tarifa[1]}: pedir explicação.")
                    conferir.append(f"{l['conta'].title()} ({moeda(regra['base'])}/mês): o contrato da {proibe_tarifa[0]} "
                                    f"proíbe cobrar {proibe_tarifa[1]}. Pedir explicação e, se for o caso, o estorno")
            if "SEGURO" in n and regra.get("pct") == IPCA:
                pg = [i for i, x in enumerate(v) if x]
                if len(pg) >= 2 and pg[-1] - pg[-2] > 1 and abs(v[pg[-1]] - v[pg[-2]]) > 0.005:
                    crit += (f" A renovação de {rot_m[pg[-1]]} já foi contratada (1ª parcela {moeda(v[pg[-1]])}): "
                             "pedir a apólice e trocar pelo valor real.")
            linhas.append({"codigo": l["codigo"], "conta": l["conta"], "media": med,
                           **({"previsto_adm": adm_prev[l["codigo"]]} if l["codigo"] in adm_prev else {}),
                           "regra": regra, "indice_rotulo": rot, "criterio": crit})
        despesas.append({"grupo": g["grupo"], "linhas": linhas})
    # serviços vinculados ao contrato da administradora seguem o reajuste dela
    for regra_, cid in pend_vinc:
        if res_contrato.get(cid, (None,))[0]:
            regra_["pct"], regra_["mes"] = res_contrato[cid][0], res_contrato[cid][1]
    for g_ in despesas:
        for ln in g_["linhas"]:
            if ln["indice_rotulo"] is None:
                cid = next(c_["id"] for c_ in contratos if ln["codigo"] in c_.get("contas_vinculadas", []))
                ln["indice_rotulo"] = res_contrato.get(cid, (None, None, "—"))[2]

    todas = {l["codigo"]: l for g in ordi["despesas"] for l in g["linhas"]}
    for c in contratos:
        l = todas.get(c.get("conta"))
        reg = valor_regular(l["valores"])[0] if l else None
        if not reg:
            continue
        for o in todas.values():
            achou = [rot_m[i] for i, x in enumerate(o["valores"]) if o is not l and abs(x - reg) < 0.005]
            if achou:
                conferir.append(f"{o['conta'].title()} teve {moeda(reg)} em {', '.join(achou)}, o mesmo valor da mensalidade "
                                f"de {c['servico'].split(' (')[0].lower()} ({c['fornecedor'].split()[0]}): lançada na conta errada?")
    for c in contratos:
        if c["id"] not in usados_contrato:
            conferir.append(f"contrato de {c['servico'].split(' (')[0].lower()} ({c['fornecedor'].split()[0]}) sem conta "
                            "identificada no Realizado: em qual conta é lançado e se ainda está vigente")

    # ---------------------------------------------- arrecadação, saldo, emissão
    prev_cota = sum(em["PREVISTO"]["COTAS DO MES"])
    antecip = -sum(em["PREVISTO"].get("COTAS ANTECIPADAS", [0] * 12))
    rec_mes = sum(em["REALIZADO"]["COTAS DO MES"])
    rec_atr = sum(em["REALIZADO"].get("COTAS EM ATRASO", [0] * 12))
    saldo = ordi["posicao"]["Saldo Final"][-1]
    fr_pct = rat["tipos"][0]["itens"]["Fundo de Reserva"] / rat["tipos"][0]["cota"]
    # o boleto traz o FR já em centavos: se um % redondo reproduz o valor de todos os tipos, essa é a regra
    for casas in (2, 3, 4):
        cand = round(fr_pct, casas)
        if all(round(t["cota"] * cand + 1e-9, 2) == t["itens"]["Fundo de Reserva"] for t in rat["tipos"]):
            fr_pct = cand
            break
    meta = dec.get("meta_meses", 1)
    if "meta_meses" not in dec:
        estimados.append("meta de saldo de 1 mês de despesa no cenário Recomendado")
    # arrecadação no mês: média do ano corrente (jan até o último mês)
    ia = [i_ for i_, m_ in enumerate(meses_base) if m_.endswith(str(ano_fim))]
    prev_a = sum(em["PREVISTO"]["COTAS DO MES"][i_] for i_ in ia)
    rec_a = sum(em["REALIZADO"]["COTAS DO MES"][i_] for i_ in ia)
    ant_a = -sum(em["PREVISTO"].get("COTAS ANTECIPADAS", [0] * 12)[i_] for i_ in ia)
    per_a = f"{rot_m[ia[0]]}–{rot_m[ia[-1]]}"
    rec_ult = rat["recebido"][0]
    sp_ = real["contas"][provisao]["posicao"]["Saldo Final"][-1] if provisao else 0
    ref_rat = rot_mes(*rat["referencia"])
    parametros = []
    if provisao:
        parametros.append({"id": "origem_13", "nome": f"Origem do 13º salário em {ano}", "valor": "Provisão", "formato": "texto",
                           "fonte": f"Regra: o 13º é pago pela conta Provisão 13º/Férias (saldo {moeda(sp_)} em {rot_m[-1]}), "
                                    "não pela Ordinária."})
    if decimo:
        parametros.append({"id": "decimo_indevido",
                           "nome": f"13º pago pela Ordinária em {', '.join(decimo['meses'])} (a estornar)",
                           "valor": decimo["valor"], "formato": "moeda",
                           "fonte": f"Demonstrativo do Realizado, conta {decimo['codigo']}. Pela regra acima, deve voltar à "
                                    "Ordinária. NÃO somado ao saldo até a adm. estornar."})
    parametros += [
        {"id": "meta_meses", "nome": f"Meta de saldo da Ordinária em dez/{ano % 100} (em meses de despesa)", "valor": meta,
         "formato": "meses", "fonte": f"Usada no cenário 'Recomendado'. Em {rot_m[-1]} o saldo ({moeda(saldo)}) cobre "
                                      + f"{saldo / ordi['total_despesas']['media']:.2f}".replace(".", ",")
                                      + " mês de despesa. Referência usual: 1 mês."},
        {"id": "emissao_atual", "nome": "Emissão atual — cota ordinária mensal", "valor": emissao_ult, "formato": "moeda",
         "fonte": " + ".join(f"{t['unidades']} unidades × {moeda(t['cota'])}" for t in rat["tipos"])
                  + f" (Quadro de Rateio {ref_rat}) = Resumo de Emissões do Realizado."},
        {"id": "fr_pct", "nome": "Fundo de Reserva (% sobre a ordinária)", "valor": fr_pct, "formato": "pct",
         "fonte": f"{moeda(rat['tipos'][0]['itens']['Fundo de Reserva'])} / {moeda(rat['tipos'][0]['cota'])} = "
                  f"{pct_txt(fr_pct)} (Quadro de Rateio {ref_rat})."},
        {"id": "recebido_ult", "nome": f"Recebido da cota condominial em {ref_rat} (R$)", "valor": rec_ult,
         "formato": "moeda",
         "fonte": f"Quadro de Rateio: {rat['unidades'] - len(rat['em_aberto'])} de {rat['unidades']} unidades pagaram"
                  + (f" (em aberto: {', '.join(u.split('/')[-1].lstrip('0') for u in rat['em_aberto'])} = "
                     f"{moeda(emissao_ult - rec_ult)})" if rat["em_aberto"] else "") + ". Referência."},
        {"id": "arrec_ult", "nome": f"Arrecadação no mês — {ref_rat} (referência)",
         "valor": "={recebido_ult}/{emissao_atual}", "formato": "pct", "formato_calc": "0.00%",
         "fonte": f"{moeda(rec_ult)} / {moeda(emissao_ult)}."},
        {"id": "arrec_mes", "nome": f"Arrecadação no mês — média {per_a} (usada)",
         "valor": f"=({rec_a}+{ant_a})/{prev_a}", "formato": "pct", "formato_calc": "0.00%",
         "fonte": f"Demonstrativo: cotas do mês {per_a} ({moeda(rec_a)}) + cotas antecipadas aplicadas a esses meses "
                  f"({moeda(ant_a)}, Resumo de Emissões) sobre {len(ia)} emissões ({moeda(prev_a)})."},
        {"id": "recuperacao", "nome": f"Recuperação de atrasados (% da emissão, {base_periodo})",
         "valor": f"={rec_atr}/{prev_cota}", "formato": "pct", "formato_calc": "0.00%",
         "fonte": f"Demonstrativo: cotas em atraso recebidas {moeda(rec_atr)} sobre emissão de {moeda(prev_cota)}."},
        {"id": "saldo_ordinaria", "nome": f"Saldo da conta Ordinária em {rot_m[-1]}", "valor": saldo, "formato": "moeda",
         "fonte": f"Demonstrativo do Realizado, Saldo Final {m_fim}."},
        {"id": "perda", "nome": "Perda líquida real de arrecadação (sem piso)", "valor": "=MAX(0,1-{arrec_mes}-{recuperacao})",
         "formato": "pct", "formato_calc": "0.00%",
         "fonte": "1 – arrecadação média no mês – recuperação de atrasados. Usada no cenário 'só pagar as contas' e para "
                  "projetar o resultado real de todos os cenários."},
    ]
    cenarios = []
    if adm_prev:
        parametros.append({"id": "previsto_adm", "nome": "Previsão da administradora — média mensal",
                           "valor": adm_prev["_total"], "formato": "moeda",
                           "fonte": f"Total da planilha da administradora ({a.previsao_adm.replace(chr(92), '/').split('/')[-1]})."})
        cenarios.append({"id": "adm", "nome": "Proposta da administradora", "modelo": "perda", "tipo": "emissao",
                         "emissao": "{previsto_adm}"})
    cenarios += [{"id": "contas", "nome": "Só pagar as contas", "modelo": "perda", "tipo": "equilibrio"},
                 {"id": "recomendado", "nome": "Recomendado: contas + reserva", "modelo": "perda", "tipo": "meta_saldo",
                  "meta_meses": "{meta_meses}"},
                 {"id": "livre", "nome": "Reajuste livre", "modelo": "perda", "tipo": "reajuste",
                  "reajuste": dec.get("reajuste_livre", 0.08)}]

    # ---------------------------------------------- boletos
    itens = []
    rm, ra = rat["referencia"]
    for t_nome in rat["tipos"][0]["itens"]:
        if t_nome == "Fundo de Reserva":
            continue
        vals = [t["itens"][t_nome] for t in rat["tipos"]]
        mp = re.search(r"(\d+)/(\d+)", t_nome)
        if mp:
            k, tot = int(mp.group(1)), int(mp.group(2))
            fim = rm + (tot - k)                      # mês (contado do ano do rateio) da última parcela
            ate = fim - 12 * (ano - ra)
            base_nome = t_nome[:mp.start()].strip()
            if ate < 1:
                avisos.append(f"{base_nome}: última parcela ({tot}/{tot}) em {rot_mes((fim - 1) % 12 + 1, ra + (fim - 1) // 12)}; "
                              f"não entra em {ano}.")
                continue
            ini_m, ini_a = (rm % 12) + 1, ra + rm // 12
            itens.append({"nome": f"{base_nome} (parcelas {k + 1} a {tot}: {rot_mes(ini_m, ini_a)}–{rot_mes(ate, ano)})",
                          "valores": vals, "ate_mes": ate, "rotulo_curto": base_nome.split()[-1].title()})
        else:
            itens.append({"nome": f"{t_nome} (mantida)", "valores": vals})
    boletos = {"referencia": rot_mes(rm, ra),
               "tipos": [{"nome": t["nome"], "unidades": t["unidades"], "cota": t["cota"]} for t in rat["tipos"]],
               "itens": itens,
               "nota": "Cota por unidade = emissão do cenário × cota atual da unidade ÷ emissão atual "
                       f"({' ou '.join(moeda(t['cota']) for t in rat['tipos'])} sobre {moeda(emissao_ult)}). "
                       "Demais itens mantidos como no rateio."}
    # ---------------------------------------------- pontos de atenção (poucos e diretos)
    pontos = []
    if ind_contratos:
        tar = [f"água = Sabesp {pct_txt(ref['sabesp']['taxa'])}", f"energia = Enel em {MESES[ref['enel']['mes'] - 1]}",
               f"IPTU = {'teto de ' if not ref['iptu'].get('oficial') else ''}{pct_txt(ref['iptu']['taxa'])}"]
        pontos.append("Índices pelos contratos: " + "; ".join(ind_contratos + tar) + ".")
    pontos += jardim_avisos
    un = [u.split('/')[-1].lstrip('0') for u in rat["em_aberto"]]
    txt = (f"Arrecadação: em {rot_mes(rm, ra)}, {len(un)} de {rat['unidades']} unidades não pagaram "
           f"({', '.join(un[:-1]) + ' e ' + un[-1] if len(un) > 1 else ''.join(un)}). " if un else "Arrecadação: ")
    perda_v = 1 - (rec_a + ant_a) / prev_a - rec_atr / prev_cota
    txt += (f"Na média de {ano_fim}, {pct((rec_a + ant_a) / prev_a)} entram no mês e "
            f"{pct(rec_atr / prev_cota)} voltam como atraso: a perda real é de {pct(perda_v)}. "
            "A diferença no mês é de caixa e é coberta pelo saldo da Ordinária, por isso a reserva.")
    pontos.append(txt)
    if decimo:
        pontos.append(f"13º salário: sai da conta Provisão 13º/Férias ({moeda(decimo['saldo_prov'])} em {rot_m[-1]}). Em "
                      f"{', '.join(decimo['meses'])} a Ordinária pagou {moeda(decimo['valor'])} de 13º: pedir à "
                      "administradora o estorno para a Ordinária.")
    for it in itens:
        if it.get("ate_mes"):
            nome_it = it.get("rotulo_curto", it["nome"])
            conta_it = next((k for k in real["contas"] if norm(nome_it) in norm(k)), None)
            if conta_it:
                sf = real["contas"][conta_it]["posicao"]["Saldo Final"][-1]
                restam = it["ate_mes"] + (12 - rm) + 12 * (ano - ra - 1)
                tot_rest = restam * sum(t["unidades"] * vv for t, vv in zip(rat["tipos"], it["valores"]))
                if sf < 0:
                    falta = -sf - tot_rest
                    pontos.append(f"{nome_it}: saldo de –{moeda(-sf)} em {rot_m[-1]}. As {restam} parcelas restantes somam "
                                  f"{moeda(tot_rest)}, se todas forem pagas: "
                                  + (f"faltam {moeda(falta)} para zerar a conta." if falta > 0 else
                                     f"sobram {moeda(-falta)}."))
    if estimados:
        pontos.append("Estimados até sair o valor oficial: " + "; ".join(estimados) + ". Trocar em Premissas quando sair.")
    if mes_dif:
        pontos.append("Mês de reajuste: " + "; ".join(mes_dif) + ". Usado o mês praticado.")
    if sem_lanc:
        pontos.append("Contas sem lançamento recente, mantidas pela média: " + "; ".join(sem_lanc)
                      + ". Se a despesa acabou, a linha pode zerar.")
    if conferir:
        pontos.append("Conferir com a administradora: " + "; ".join(conferir) + ".")
    pontos += avisos

    todos_ids = {p_["id"] for p_ in parametros} | set(indices)
    nome_cond = real["condominio"].split(" - ", 1)
    condominio = f"{nome_cond[1].title()} ({nome_cond[0]})" if len(nome_cond) == 2 else real["condominio"]
    spec = {
        "condominio": condominio,
        "ano": ano,
        "resumo_titulo": f"Condomínio {condominio} — Previsão {ano}: reajuste necessário",
        "resumo_subtitulo": f"SINDICOMPANY | Previsão Orçamentária {ano} | montada a partir dos documentos",
        "subtitulo": f"Base = nível de preço atual ({rot_m[-1]}). Toda linha com reajuste tem índice e mês explícitos "
                     "(colunas F, G e W). Meses = Base × (1 + % a partir do mês indicado). Valores em R$.",
        "base_periodo": base_periodo,
        "base_rotulo": f"Média real ({base_periodo})",
        "indices": list(indices.values()),
        "parametros": parametros,
        "despesas": despesas,
        "cobranca": {"emissao_atual": "{emissao_atual}", "fr_pct": "{fr_pct}", "saldo_atual": "{saldo_ordinaria}",
                     "modelos": {"perda": {"rotulo": "Sem garantidora · perda real de arrecadação", "tipo": "perda",
                                           "pct": "{perda}"}}},
        "cenarios": cenarios,
        "boletos": boletos,
        "notas": [f"Média real = Demonstrativo do Realizado {base_periodo} (coluna 'Média'). Índices: BCB (SGS) e "
                  f"Boletim Focus de {data_focus}."],
        "resumo_notas": ["Como ler: todas as colunas usam a mesma despesa revisada. 'Só pagar as contas' fecha o ano no "
                         "zero a zero. 'Recomendado' paga as contas e leva o saldo da Ordinária à meta de Premissas."],
        "pontos_atencao": pontos,
        "premissas_secoes": [
            {"titulo": None, "ids": [x for x in ("origem_13", "decimo_indevido", "dissidio", "meta_meses") if x in todos_ids]},
            {"titulo": None, "ids": [x for x in ("emissao_atual", "fr_pct", "previsto_adm") if x in todos_ids]},
            {"titulo": "ARRECADAÇÃO", "ids": ["recebido_ult", "arrec_ult", "arrec_mes", "recuperacao"]},
            {"titulo": "ÍNDICES DOS CONTRATOS (estimativas para a data de cada reajuste)",
             "ids": [k for k in indices if k not in ("dissidio", "vavr", "sabesp", "enel", "iptu", f"ipca{ano % 100}")]},
            {"titulo": "SALDO E PERDA REAL", "ids": ["saldo_ordinaria", "perda"]},
            {"titulo": "TARIFAS, IMPOSTOS E PREÇOS",
             "ids": [x for x in ("sabesp", "enel", "iptu", f"ipca{ano % 100}", "vavr") if x in todos_ids]},
        ],
        "conferencias": [{"nome": "Soma da média realizada = Total das Despesas do Demonstrativo (média)",
                          "calc": "media_despesas", "esperado": ordi["total_despesas"]["media"]},
                         {"nome": f"Saldo final da Ordinária {rot_m[-1]} (Demonstrativo)", "calc": "param:saldo_ordinaria",
                          "esperado": saldo}]
                        + ([{"nome": "Soma do previsto adm. = total da planilha da administradora", "calc": "previsto_adm",
                             "esperado": adm_prev["_total"]}] if adm_prev else []),
    }
    if decimo:      # quanto o Recomendado cai se a adm. devolver o 13º à Ordinária
        import copy

        from . import motor
        alt = copy.deepcopy(spec)
        next(p_ for p_ in alt["parametros"] if p_["id"] == "saldo_ordinaria")["valor"] = saldo + decimo["valor"]
        r0, r1 = motor.calcular(spec)["cenarios"], motor.calcular(alt)["cenarios"]
        muda = [c_["id"] for c_ in cenarios if abs(r0[c_["id"]]["reajuste"] - r1[c_["id"]]["reajuste"]) > 1e-9]
        txt = f"Os {moeda(decimo['valor'])} voltam ao saldo da Ordinária"
        if muda == ["recomendado"]:
            txt += (f" e o Recomendado cai para {r1['recomendado']['reajuste'] * 100:.4f}%".replace(".", ",")
                    + ". Só pagar as contas não muda.")
        spec["resumo_linhas"] = [{"rotulo": f"Se a adm. estornar o 13º de {', '.join(decimo['meses'])}", "texto": txt + "."
                                  if not txt.endswith(".") else txt}]
    spec["perfil_usado"] = perfil_usado       # papéis aplicados (sugeridos ou do perfil), para revisão e comparação
    return spec


def linha_contrato(l, c, regular, passo, ix, ano, indice, avisos, rot_m, dec, ref, mes_dif=None, ind_contratos=None,
                   serie_adm=None):
    v = l["valores"]
    nome = f"{c['servico']} — {c['fornecedor']}"
    if regular is None and c.get("valor_contrato") and c.get("data_valor") and c.get("indice"):
        # vale o contrato: valor original corrigido em cada aniversário até o último antes de hoje
        mv, av = map(int, c["data_valor"].split("/"))
        mes_aniv = c.get("mes_aniversario") or mv
        base, passos = c["valor_contrato"], []
        a_ = av + 1
        hoje = ix.hoje
        while (a_, mes_aniv) <= (hoje.year, hoje.month):
            t, _ = ix.para_reajuste(c["indice"], a_, mes_aniv)
            base *= 1 + t
            passos.append(f"{rot_mes(mes_aniv, a_)} +{pct(t)}")
            a_ += 1
        crit_base = (f"Contrato {c['fornecedor'].split()[0]}: {moeda(c['valor_contrato'])} em {c['data_valor']} + "
                     f"{c['indice']} anual ({'; '.join(passos)}) = {moeda(base)}. ATENÇÃO: pagos só {moeda(sum(v))} "
                     "em 12 meses.")
        avisos.append(f"{c['servico'].split(' (')[0]}: o contrato prevê {moeda(c['valor_contrato'])}/mês desde "
                      f"{c['data_valor']} ({moeda(base)} hoje, pelo {c['indice']}), mas em 12 meses foram pagos só "
                      f"{moeda(sum(v))}. Ou o contrato mudou, ou há faturas em aberto (passivo). Esclarecer antes da "
                      "assembleia.")
    elif regular is None:
        base = l["media"]
        crit_base = "Pagamentos irregulares e contrato sem valor/data: base = média de 12 meses."
    else:
        anterior = valor_anterior(v, passo, regular)
        # primeiro mês com a mensalidade do contrato (antes disso o contrato não era cobrado nesta conta)
        desde = next(i for i, x in enumerate(v) if abs(x - (anterior if passo is not None and i < passo else regular))
                     <= 0.005 * regular)
        extra = avulsos(v, anterior, regular, passo, desde)
        base = regular + extra
        crit_base = f"Valor atual {moeda(regular)}" + (f" + avulsos {moeda(extra)}/mês (média desde {rot_m[desde]})" if extra > 0.005 else "")
        if c.get("valor_contrato") and abs(regular - c["valor_contrato"]) > 0.005:
            crit_base += (f" (contrato: {moeda(c['valor_contrato'])}"
                          + (f" em {c['data_valor']})" if c.get("data_valor") else ", documento sem data)"))
        crit_base += "."
    curto = c["servico"].split(" (")[0].split(" / ")[0].lower()
    if not c.get("indice") and regular is not None:
        # valor fixo: a mensalidade + o que passou dela na média de 12 meses (extras eventuais na mesma conta)
        med12 = l["media"]                         # média do Realizado (coluna "Média")
        extra12 = max(0.0, med12 - regular)
        base = regular + extra12
        crit_base = (f"{moeda(regular)}/mês fixos pelo contrato" + (f" + extras eventuais de {moeda(extra12)}/mês "
                     f"(média de 12 meses: {moeda(med12)})" if extra12 > 0.005 else "") + ".")
    if not c.get("indice"):
        if ind_contratos is not None:
            ind_contratos.append(f"{curto} = valor fixo, sem reajuste")
        return ({"tipo": "indice", "base": base}, "Sem reajuste (contrato fixo)",
                crit_base + f" {c.get('resumo') or c['clausula']}")
    # mês do calendário em que o valor subiu no Realizado (último reajuste observado)
    mes_cal = MESES.index(rot_m[passo][:3]) + 1 if passo is not None else None
    mes = mes_cal or c.get("mes_aniversario")
    if mes_cal and c.get("mes_aniversario") and mes_cal != c["mes_aniversario"]:
        if mes_dif is not None:
            mes_dif.append(f"{curto} reajusta em {MESES[c['mes_aniversario'] - 1]} pelo contrato, mas subiu em "
                           f"{rot_m[passo]}")
    if mes is None:
        mes = 1
        avisos.append(f"{c['servico']}: sem mês de reajuste no contrato nem no Realizado; usado jan.")
    taxa, expl = ix.para_reajuste(c["indice"], ano, mes)
    proxy = "" if c["indice"] in ("IPCA", "IGP-M") else f" Projeção pelo Focus de {SERIES[c['indice']]['focus']} (o Focus não projeta {c['indice']})."
    id_ = f"{c['indice'].lower().replace('-', '')}_{c['id']}"
    p = indice(id_, f"{SERIES[c['indice']]['nome']} 12 meses → {nome} ({rot_mes(mes, ano)})", taxa,
               f"{c.get('resumo') or c['clausula']} {expl}.{proxy}")
    rot = f"{c['indice']} ({rot_mes(mes, ano)})"
    if ind_contratos is not None:
        d = degrau_adm(serie_adm)
        ind_contratos.append(f"{curto} = {c['indice']} em {MESES[mes - 1]}"
                             + (" com piso no dissídio da categoria" if c.get("piso") else "")
                             + (f" (adm. usou {pct_txt(round(d[0], 4))})" if d and abs(d[0] - taxa) > 0.005 else ""))
    if c.get("piso"):
        piso_id = c["piso"]
        ca = ref["cct_administradoras"]
        indice(piso_id, "Piso: dissídio dos empregados de administradoras", ca["salario"],
               ("" if ca.get("proxima_assinada") else "ESTIMADO repetindo o último reajuste: ") + ca["detalhe"]
               + " " + ca["partes"] + ". Fonte: " + ca["fontes"][0])
        p2 = indice(f"reaj_{c['id']}", f"Reajuste aplicado a {c['servico']} (o maior dos dois)",
                    f"=MAX({p},{{{piso_id}}})", "Regra do contrato: índice, com piso no dissídio.")
        p, rot = p2, f"{c['indice']}, piso dissídio ({rot_mes(mes, ano)})"
    quando = (f" Mês de {MESES[mes - 1]}, como praticado em {rot_m[passo]}." if mes_cal and c.get("mes_aniversario")
              and mes_cal != c["mes_aniversario"] else f" {c['indice']} em {MESES[mes - 1]}.")
    return {"tipo": "indice", "base": base, "pct": p, "mes": mes}, rot, crit_base + quando


def ler_previsao_adm(caminho: str) -> tuple[dict, dict]:
    """Planilha de previsão da administradora: (código → média mensal prevista, '_total' = total geral;
    código → 12 valores mensais)."""
    ws = openpyxl.load_workbook(caminho, data_only=True).active
    res, mes, col = {}, {}, None
    for row in ws.iter_rows(values_only=True):
        cel = [c for c in row]
        if col is None and any(isinstance(c, str) and c.strip().upper() == "PREVISTO" for c in cel):
            col = next(i for i, c in enumerate(cel) if isinstance(c, str) and c.strip().upper() == "PREVISTO")
            continue
        cod = next((str(c).strip() for c in cel if c is not None), "")
        if col is not None and re.fullmatch(r"\d{4,5}", cod) and isinstance(cel[col], (int, float)):
            res[cod] = float(cel[col])
            serie = cel[col - 12:col]
            if all(isinstance(x, (int, float)) for x in serie):
                mes[cod] = [float(x) for x in serie]
        if cod.upper() == "TOTAL":
            res["_total"] = float(next(c for c in cel[1:] if isinstance(c, (int, float))))
    return res, mes


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--realizado", required=True)
    ap.add_argument("--rateio", required=True)
    ap.add_argument("--contratos", required=True)
    ap.add_argument("--previsao-adm", dest="previsao_adm")
    ap.add_argument("--decisoes")
    ap.add_argument("--referencias", help="tabela de valores oficiais (padrão: config/previsao/referencias_<ano>.json)")
    ap.add_argument("--ano", type=int, required=True)
    ap.add_argument("--saida", required=True)
    a = ap.parse_args()
    a.referencias = a.referencias or f"config/previsao/referencias_{a.ano}.json"
    spec = montar(a)
    json.dump(spec, open(a.saida, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"Cadastro gravado: {a.saida}")
    print(f"{sum(len(g['linhas']) for g in spec['despesas'])} contas · {len(spec['indices'])} índices · "
          f"{len(spec['pontos_atencao'])} pontos de atenção")
    for p in spec["pontos_atencao"]:
        print(" -", p)


if __name__ == "__main__":
    main()
