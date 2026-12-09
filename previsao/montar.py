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
    """Média mensal do que foi pago acima do valor regular da época (serviços extras na mesma conta)."""
    n = 12 - desde
    extra = 0.0
    for i in range(desde, 12):
        reg = anterior if passo is not None and i < passo else atual
        if vals[i] > reg * 1.005:
            extra += vals[i] - reg
    return extra / n if n else 0.0


# ------------------------------------------------------------ montagem
def montar(a) -> dict:
    ano = a.ano
    real = realizado_webware.ler(a.realizado)
    ordi = real["contas"]["ORDINARIA"]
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
    por_conta = {c["conta"]: c for c in contratos if c.get("conta")}
    dec = json.load(open(a.decisoes, encoding="utf-8")) if a.decisoes else {}
    ix = Indices()
    data_focus = "/".join(reversed(ix.data_focus().split("-")))

    avisos: list[str] = []          # pontos de atenção
    confirmar: list[str] = []       # premissas sem documento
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
        confirmar.append(f"CCT {ano}/{ano + 1} (data-base {rot_mes(data_base, ano)}) ainda não assinada: repetidos os "
                         f"{pct(cct['salario'])} de salário e {pct(cct['vavr'])} de VA/VR da CCT {cct['vigente']} "
                         f"({cct['registro']}). Trocar quando sair.")
    # a média de 12 meses tem meses antes do último dissídio: leva ao nível atual
    db_idx = next((i for i, m in enumerate(rot_m) if m.startswith(MESES[data_base - 1])), None)

    # quadro de funcionários atual: últimos 6 meses (pega saídas/admissões recentes, ex.: rescisão paga pelo Fundo CLT)
    JAN_FOLHA = 6

    def nivel_atual(v, taxa):
        ini = 12 - JAN_FOLHA
        if db_idx is None:
            return sum(v[ini:]) / JAN_FOLHA, f"Base = média dos últimos {JAN_FOLHA} meses (quadro atual)."
        b = (sum(x * (1 + taxa) for x in v[ini:db_idx]) + sum(v[max(ini, db_idx):])) / JAN_FOLHA
        return b, (f"Base = média de {rot_m[ini]}–{rot_m[-1]} (quadro atual) no nível de salário atual: meses antes de "
                   f"{rot_m[db_idx]} corrigidos pelos {pct(taxa)} da CCT {cct['vigente']}.")

    def tarifa(id_, nome, chave):
        t = ref[chave]
        if not t.get("oficial"):
            confirmar.append(f"{nome}: {t['detalhe']}")
        return indice(id_, nome, t["taxa"], t["detalhe"] + " Fonte: " + t["fontes"][0]), t["mes"]

    # contas trocadas: uma para quando a outra começa (mesmo grupo, valor parecido) -> a antiga não é prevista
    trocadas: dict[str, tuple] = {}
    for g in ordi["despesas"]:
        for x in g["linhas"]:
            fim_x = max((i for i, y in enumerate(x["valores"]) if y), default=None)
            if fim_x is None or fim_x >= 11 or fim_x < 2 or not all(x["valores"][fim_x - 2:fim_x + 1]):
                continue
            mx = sum(x["valores"][fim_x - 2:fim_x + 1]) / 3
            for y in g["linhas"]:
                ini_y = next((i for i, z in enumerate(y["valores"]) if z), 12)
                if y is x or ini_y != fim_x + 1 or not 3 <= ini_y <= 9 or not all(y["valores"][ini_y:]):
                    continue
                if 0.5 <= (sum(y["valores"][ini_y:]) / (12 - ini_y)) / mx <= 2:
                    trocadas[x["codigo"]] = (y, fim_x, ini_y)
                    avisos.append(f"{x['codigo']} {x['conta']} parou em {rot_m[fim_x]} e {y['codigo']} {y['conta']} começou em "
                                  f"{rot_m[ini_y]}: parece a mesma despesa com outro código (prevista só na nova).")

    # ---------------------------------------------- linhas de despesa
    provisao = next((n for n in real["contas"] if "PROVISAO" in norm(n) and "13" in n), None)
    despesas = []
    adm_prev = ler_previsao_adm(a.previsao_adm) if a.previsao_adm else {}
    usados_contrato = set()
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

            if "13" in n and "SALARIO" in n:
                origem = dec.get("origem_13", "Provisão" if provisao else "Ordinária")
                if origem == "Provisão":
                    regra, rot = {"tipo": "indice", "base": 0}, "—"
                    crit = (f"Pago pela conta {provisao} (saldo {moeda(real['contas'][provisao]['posicao']['Saldo Final'][-1])} "
                            f"em {rot_m[-1]}), não pela Ordinária.")
                    if sum(v):
                        avisos.append(f"13º salário: a Ordinária pagou {moeda(sum(v))} em 12 meses (conta {l['codigo']}), mas o 13º "
                                      f"é da conta {provisao}. Pedir à administradora o estorno para a Ordinária.")
                else:
                    regra, rot = {"tipo": "indice", "base": med, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
                    crit = f"Média de 12 meses ({moeda(sum(v))} no ano ÷ 12). Pago pela Ordinária em 2026."
            elif g["grupo"].startswith("PESSOAL") and any(k in n for k in ("SALARIO", "ADIANTAMENTO", "INSS", "FGTS", "PIS",
                                                                          "CONTRIBUICAO SINDICAL", "IMPOSTO DE RENDA",
                                                                          "NORMA REGULAMENTAR")):
                b, crit = nivel_atual(v, cct["salario"])
                regra, rot = {"tipo": "indice", "base": b, "pct": DIS, "mes": data_base}, f"Dissídio ({rot_mes(data_base, ano)})"
                crit += " Acompanha a folha: dissídio na data-base."
            elif "BENEFICIO" in n:
                b, crit = nivel_atual(v, cct["vavr"])
                regra, rot = {"tipo": "indice", "base": b, "pct": VAVR, "mes": data_base}, f"CCT: VA/VR ({rot_mes(data_base, ano)})"
                crit += " VA/VR reajustados pela CCT na data-base."
            elif c:                                                # contrato cadastrado
                usados_contrato.add(c["id"])
                regra, rot, crit = linha_contrato(l, c, regular, passo, ix, ano, indice, avisos, rot_m, dec, ref)
            elif "IMPOSTO PREDIAL" in n or "IPTU" in n:
                meses_pg = [i for i, x in enumerate(v) if x]
                p, _ = tarifa("iptu", f"IPTU São Paulo — reajuste em jan/{ano % 100}", "iptu")
                parc = sorted({(mes_fim + i + 1) % 12 or 12 for i in meses_pg})   # meses do calendário
                regra = {"tipo": "parcelas", "base": v[meses_pg[-1]], "meses": parc, "pct": p, "mes": 1}
                rot = f"IPTU (jan/{ano % 100})"
                crit = (f"{len(parc)} parcelas de {moeda(v[meses_pg[-1]])} ({rot_mes(parc[0], ano)} a {rot_mes(parc[-1], ano)}), "
                        "como no carnê de 2026, reajustadas pelo IPTU.")
            elif "AGUA" in n:
                p, m = tarifa("sabesp", f"Sabesp — reajuste em {rot_mes(ref['sabesp']['mes'], ano)} (água e esgoto)", "sabesp")
                regra, rot, crit = {"tipo": "indice", "base": med, "pct": p, "mes": m}, f"Sabesp ({rot_mes(m, ano)})", "Base = média de 12 meses (consumo)."
            elif "ENERGIA" in n:
                p, m = tarifa("enel", f"Enel SP — reajuste em {rot_mes(ref['enel']['mes'], ano)} (energia)", "enel")
                regra, rot, crit = {"tipo": "indice", "base": med, "pct": p, "mes": m}, f"Enel ({rot_mes(m, ano)})", "Base = média de 12 meses (consumo)."
            elif l["codigo"] in trocadas:
                y, fx, iy = trocadas[l["codigo"]]
                regra, rot = {"tipo": "indice", "base": 0}, "—"
                crit = f"Substituída pela conta {y['codigo']} {y['conta']} a partir de {rot_m[iy]} (prevista lá)."
            elif ult6_zero:
                ultimo = max((i for i, x in enumerate(v) if x), default=None)
                if ultimo is None:
                    regra, rot, crit = {"tipo": "indice", "base": 0}, "—", "Sem lançamento em 12 meses."
                else:
                    regra, rot = {"tipo": "indice", "base": med, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                    crit = f"Sem lançamento desde {rot_m[ultimo]}, mas mantida a média de 12 meses (regra)."
                    avisos.append(f"{l['codigo']} {l['conta']}: nada desde {rot_m[ultimo]}; mantida a média de "
                                  f"{moeda(med)}/mês. Se a despesa acabou, a linha pode zerar.")
            elif regular and Counter(round(x, 2) for x in v[6:])[round(regular, 2)] >= 4:
                regra, rot = {"tipo": "indice", "base": regular, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = f"Valor fixo: {moeda(regular)} nos últimos meses. Sem contrato nos documentos: IPCA em jan."
                if any(k in n for k in ("SINDICO", "ADMINISTRA")):
                    confirmar.append(f"{l['codigo']} {l['conta']}: {moeda(regular)}/mês sem contrato nos documentos (usado IPCA em jan).")
            elif inicio >= 3 and all(x for x in v[inicio:]):
                b = sum(v[inicio:]) / (12 - inicio)
                regra, rot = {"tipo": "indice", "base": b, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = f"Começou em {rot_m[inicio]}: base = média desde então ({moeda(b)})."
            else:
                regra, rot = {"tipo": "indice", "base": med, "pct": IPCA, "mes": 1}, f"IPCA {ano}"
                crit = "Base = média de 12 meses."

            linhas.append({"codigo": l["codigo"], "conta": l["conta"], "media": med,
                           **({"previsto_adm": adm_prev[l["codigo"]]} if l["codigo"] in adm_prev else {}),
                           "regra": regra, "indice_rotulo": rot, "criterio": crit})
        despesas.append({"grupo": g["grupo"], "linhas": linhas})

    todas = {l["codigo"]: l for g in ordi["despesas"] for l in g["linhas"]}
    for c in contratos:
        l = todas.get(c.get("conta"))
        reg = valor_regular(l["valores"])[0] if l else None
        if not reg:
            continue
        for o in todas.values():
            achou = [rot_m[i] for i, x in enumerate(o["valores"]) if o is not l and abs(x - reg) < 0.005]
            if achou:
                avisos.append(f"{o['codigo']} {o['conta']}: {moeda(reg)} em {', '.join(achou)} — mesmo valor da mensalidade de "
                              f"{c['servico']} ({c['fornecedor']}, conta {c['conta']}). Parece lançada na conta errada; "
                              "conferir para não prever em dobro.")
    for c in contratos:
        if c["id"] not in usados_contrato:
            avisos.append(f"Contrato {c['servico']} ({c['fornecedor']}, {c['documento'].split(' ')[0]}): não achei a conta "
                          "no Realizado. Confirmar em qual conta é lançado e se ainda está vigente.")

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
    meta, _ = decisao("meta_meses", 1, "Meta de saldo da Ordinária no fim do ano: 1 mês de despesa (cenário 'Recomendado').")
    parametros = [
        {"id": "emissao_atual", "nome": "Emissão atual — cota ordinária mensal", "valor": emissao_ult, "formato": "moeda",
         "fonte": f"Quadro de Rateio {rot_mes(*rat['referencia'])}: " + " + ".join(
             f"{t['unidades']} unidades × {moeda(t['cota'])}" for t in rat["tipos"]) +
                  f" = Resumo de Emissões do Realizado ({m_fim.lower()})."},
        {"id": "fr_pct", "nome": "Fundo de Reserva (% sobre a ordinária)", "valor": fr_pct, "formato": "pct",
         "fonte": f"{moeda(rat['tipos'][0]['itens']['Fundo de Reserva'])} / {moeda(rat['tipos'][0]['cota'])} (Quadro de Rateio)."},
        {"id": "saldo_ordinaria", "nome": f"Saldo da conta Ordinária em {rot_m[-1]}", "valor": saldo, "formato": "moeda",
         "fonte": "Demonstrativo do Realizado, Posição Financeira, Saldo Final."},
        {"id": "meta_meses", "nome": f"Meta de saldo da Ordinária em dez/{ano % 100} (meses de despesa)", "valor": meta,
         "formato": "meses", "fonte": "Usada no cenário 'Recomendado'. Referência usual: 1 mês." +
                                      f" Hoje o saldo cobre {saldo / ordi['total_despesas']['media']:.2f}".replace(".", ",") + " mês."},
        {"id": "arrec_mes", "nome": f"Cotas recebidas no próprio mês ({base_periodo})", "valor": f"={rec_mes}/{prev_cota}+{antecip}/{prev_cota}",
         "formato": "pct", "formato_calc": "0.00%",
         "fonte": f"Resumo de Emissões: cotas do mês recebidas {moeda(rec_mes)} + antecipadas aplicadas {moeda(antecip)} "
                  f"sobre {moeda(prev_cota)} emitidos."},
        {"id": "recuperacao", "nome": "Recuperação de atrasados (% da emissão)", "valor": f"={rec_atr}/{prev_cota}",
         "formato": "pct", "formato_calc": "0.00%",
         "fonte": f"Resumo de Emissões: cotas em atraso recebidas {moeda(rec_atr)} sobre {moeda(prev_cota)} emitidos."},
        {"id": "perda", "nome": "Perda líquida real de arrecadação", "valor": "=MAX(0,1-{arrec_mes}-{recuperacao})",
         "formato": "pct", "formato_calc": "0.00%",
         "fonte": "1 – recebido no mês – atrasados recuperados. Projeta o resultado real de todos os cenários."},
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
                  "meta_meses": "{meta_meses}"}]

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
    if rat["em_aberto"]:
        avisos.append(f"Arrecadação: no rateio de {rot_mes(rm, ra)}, {len(rat['em_aberto'])} de {rat['unidades']} unidades "
                      f"não pagaram ({', '.join(u.split('/')[-1].lstrip('0') for u in rat['em_aberto'])}).")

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
        "pontos_atencao": ["A CONFIRMAR (não está nos documentos): " + c for c in confirmar] + avisos,
        "conferencias": [{"nome": "Soma da média realizada = Total das Despesas do Demonstrativo (média)",
                          "calc": "media_despesas", "esperado": ordi["total_despesas"]["media"]},
                         {"nome": f"Saldo final da Ordinária {rot_m[-1]} (Demonstrativo)", "calc": "param:saldo_ordinaria",
                          "esperado": saldo}]
                        + ([{"nome": "Soma do previsto adm. = total da planilha da administradora", "calc": "previsto_adm",
                             "esperado": adm_prev["_total"]}] if adm_prev else []),
    }
    return spec


def linha_contrato(l, c, regular, passo, ix, ano, indice, avisos, rot_m, dec, ref):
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
        crit_base = (f"Pelo contrato: {moeda(c['valor_contrato'])} ({c['data_valor']}) corrigido pelo {c['indice']} "
                     f"({'; '.join(passos)}) = {moeda(base)}/mês.")
        avisos.append(f"{c['servico']} ({c['fornecedor']}): previsto pelo contrato, {moeda(base)}/mês "
                      f"({moeda(base * 12)} no ano), mas em 12 meses foram pagos só {moeda(sum(v))} na conta {l['codigo']}. "
                      "Confirmar com a administradora se há faturas em aberto (passivo) ou se o contrato mudou.")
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
            crit_base += f" (contrato: {moeda(c['valor_contrato'])} em {c.get('data_valor', '?')})"
        crit_base += "."
    if not c.get("indice"):
        return ({"tipo": "indice", "base": base}, "Sem reajuste (contrato fixo)",
                crit_base + f" {c['clausula']}")
    # mês do calendário em que o valor subiu no Realizado (último reajuste observado)
    mes_cal = MESES.index(rot_m[passo][:3]) + 1 if passo is not None else None
    mes = mes_cal or c.get("mes_aniversario")
    if mes_cal and c.get("mes_aniversario") and mes_cal != c["mes_aniversario"]:
        avisos.append(f"{c['servico']} ({c['fornecedor']}): o contrato reajusta em {MESES[c['mes_aniversario'] - 1]}, mas no "
                      f"Realizado o valor subiu em {rot_m[passo]}. Usado {MESES[mes_cal - 1]} (o que acontece na prática).")
    if mes is None:
        mes = 1
        avisos.append(f"{c['servico']}: sem mês de reajuste no contrato nem no Realizado; usado jan.")
    taxa, expl = ix.para_reajuste(c["indice"], ano, mes)
    proxy = "" if c["indice"] in ("IPCA", "IGP-M") else f" Projeção pelo Focus de {SERIES[c['indice']]['focus']} (o Focus não projeta {c['indice']})."
    id_ = f"{c['indice'].lower().replace('-', '')}_{c['id']}"
    p = indice(id_, f"{SERIES[c['indice']]['nome']} 12 meses → {nome} ({rot_mes(mes, ano)})", taxa,
               f"{c['clausula']} {expl}.{proxy}")
    rot = f"{c['indice']} ({rot_mes(mes, ano)})"
    if c.get("piso"):
        piso_id = c["piso"]
        ca = ref["cct_administradoras"]
        indice(piso_id, "Piso: dissídio dos empregados de administradoras", ca["salario"],
               ("" if ca.get("proxima_assinada") else "ESTIMADO repetindo o último reajuste: ") + ca["detalhe"]
               + " " + ca["partes"] + ". Fonte: " + ca["fontes"][0])
        p2 = indice(f"reaj_{c['id']}", f"Reajuste aplicado a {c['servico']} (o maior dos dois)",
                    f"=MAX({p},{{{piso_id}}})", "Regra do contrato: índice, com piso no dissídio.")
        p, rot = p2, f"{c['indice']}, piso dissídio ({rot_mes(mes, ano)})"
    return {"tipo": "indice", "base": base, "pct": p, "mes": mes}, rot, crit_base + f" {c['indice']} em {MESES[mes - 1]}."


def ler_previsao_adm(caminho: str) -> dict:
    """Planilha de previsão da administradora: código → média mensal prevista; '_total' = total geral."""
    ws = openpyxl.load_workbook(caminho, data_only=True).active
    res, col = {}, None
    for row in ws.iter_rows(values_only=True):
        cel = [c for c in row]
        if col is None and any(isinstance(c, str) and c.strip().upper() == "PREVISTO" for c in cel):
            col = next(i for i, c in enumerate(cel) if isinstance(c, str) and c.strip().upper() == "PREVISTO")
            continue
        cod = next((str(c).strip() for c in cel if c is not None), "")
        if col is not None and re.fullmatch(r"\d{4,5}", cod) and isinstance(cel[col], (int, float)):
            res[cod] = float(cel[col])
        if cod.upper() == "TOTAL":
            res["_total"] = float(next(c for c in cel[1:] if isinstance(c, (int, float))))
    return res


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
