"""Gerador da planilha de Previsão Orçamentária — layout padrão (modelo Alvorada 2027).

Abas: Resumo · Premissas · Previsão <ano> · Conferência
(+ "Resumo (<variante>)" e "Previsão <ano> (<variante>)" quando o cadastro tem variantes).
Estilo copiado da planilha "Previsao 2027 Alvorada - Final.xlsx": faixa escura com logo,
fonte Epilogue, valores editáveis em azul (fundo lavanda nas Premissas e no reajuste livre).
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

from .motor import media_linha, periodos_boleto
from .spec import MESES_ABREV, Formulas, Valores, aplicar_variante, e_entrada, rotulo_mes

LOGO = Path(__file__).resolve().parent / "assets" / "logo_sindicompany.png"

# ------------------------------------------------------------------ estilo (modelo Alvorada)
ESCURO = "FF1A1C29"
FT = "Epilogue"
F_TIT = Font(name=FT, size=15, bold=True, color="FFFFFFFF")
F_TIT_FUNDO = Font(name=FT, size=15, bold=True, color=ESCURO)
F_SUB = Font(name=FT, size=9, italic=True, color="FFDABDA9")
F_SUB_RESUMO = Font(name="Calibri", size=11, bold=True, color="FFFFFFFF")
F_HDR = Font(name=FT, size=10, bold=True, color="FFFFFFFF")
F_N = Font(name=FT, size=10)
F_B = Font(name=FT, size=10, bold=True)
F_CAL = Font(name="Calibri", size=11)
F_EDIT = Font(name=FT, size=10, color="FF0000FF")
F_EDIT_B = Font(name=FT, size=10, bold=True, color="FF0000FF")
F_LINK = Font(name=FT, size=10, color="FF008000")
F_MES = Font(name=FT, size=8, color="FFA6A6A6")
F_SEC = Font(name=FT, size=10, bold=True, color=ESCURO)
F_SEC11 = Font(name=FT, size=11, bold=True, color=ESCURO)
F_NOTA = Font(name=FT, size=9, italic=True, color="FF595959")
F_FONTE = Font(name=FT, size=10, color="FF595959")
F_IDX = Font(name=FT, size=9, bold=True, color=ESCURO)
F_CRIT = Font(name=FT, size=9, color="FF595959")
F_OK = Font(name=FT, size=10, bold=True, color="FF2E9E68")
F_REAJ = Font(name=FT, size=13, bold=True, color=ESCURO)
F_REAJ_EDIT = Font(name=FT, size=13, bold=True, color="FF0000FF")
F_PONTO = Font(name=FT, size=10, color="FF000000")
P_ESC = PatternFill("solid", fgColor=ESCURO)
P_GRP = PatternFill("solid", fgColor="FFE3F2F5")
P_SUB = PatternFill("solid", fgColor="FFF5ECE6")
P_EDIT = PatternFill("solid", fgColor="FFE4E8FF")
_fina = Side(style="thin", color="FFBFBFBF")
B_GRADE = Border(left=_fina, right=_fina, top=_fina, bottom=_fina)
B_FAIXA = Border(bottom=Side(style="thick", color="FF84C7D3"))
B_FAIXA_TOPO = Border(top=Side(style="thick", color="FF84C7D3"))
TOPO = Alignment(vertical="top", wrap_text=True)
CENTRO = Alignment(horizontal="center", vertical="center", wrap_text=True)
MOEDA = '#,##0.00;\\(#,##0.00\\);"-"'
PCT1 = '0.0%;\\(0.0%\\);"-"'
PCT2 = "0.00%"
PCT_REAJ = "0.0000%"  # reajuste vai para a assembleia: nunca arredondar
MESES_FMT = '0.0" meses"'
FMT = {"pct": PCT1, "moeda": MOEDA, "int": "0", "num": "0.0000", "meses": '0.0" mês"', "texto": None}


def _q(nome: str) -> str:
    return f"'{nome}'!"


def _put(ws, ref, valor, font=F_N, fmt=None, fill=None, align=None, border=None):
    c = ws[ref]
    c.value = valor
    c.font = font
    if fmt:
        c.number_format = fmt
    if fill:
        c.fill = fill
    if align:
        c.alignment = align
    if border:
        c.border = border
    return c


def _pinta(ws, row, c1, c2, fill, border=None):
    for c in range(c1, c2 + 1):
        cel = ws.cell(row=row, column=c)
        cel.fill = fill
        if border:
            cel.border = border


def _cabecalho(ws, titulo, col_titulo, ultima_col, subtitulo=None, sub_font=F_SUB, faixa_sub=False):
    """Faixa escura das linhas 1–2 com logo, como no modelo."""
    _pinta(ws, 1, 1, ultima_col, P_ESC)
    _pinta(ws, 2, 1, ultima_col, P_ESC, B_FAIXA if faixa_sub else None)
    ws["A1"].font = F_TIT_FUNDO
    _put(ws, f"{col_titulo}1", titulo, F_TIT, fill=P_ESC, align=Alignment(vertical="center"))
    if subtitulo:
        _put(ws, "A2", subtitulo, sub_font, fill=P_ESC, border=B_FAIXA if faixa_sub else None)
    ws.row_dimensions[1].height = 42
    ws.row_dimensions[2].height = 20
    if LOGO.exists():
        img = XLImage(str(LOGO))
        img.anchor = OneCellAnchor(_from=AnchorMarker(col=0, colOff=200000, row=0, rowOff=150000),
                                   ext=XDRPositiveSize2D(1562100, 323850))
        ws.add_image(img)
    ws.sheet_properties.tabColor = ESCURO
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _ano2(spec):
    return str(spec["ano"])[-2:]


def _moeda_txt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# ------------------------------------------------------------------ Premissas
def _secoes_premissas(spec):
    """Ordem das premissas. O cadastro pode fixar com 'premissas_secoes': [{titulo, ids}]."""
    par = {p["id"]: ("par", p) for p in spec.get("parametros", [])}
    idx = {i["id"]: ("idx", i) for i in spec.get("indices", [])}
    todos = {**par, **idx}
    if spec.get("premissas_secoes"):
        secs = [(s.get("titulo"), [todos[i] for i in s["ids"]]) for s in spec["premissas_secoes"]]
        usados = {i for s in spec["premissas_secoes"] for i in s["ids"]}
        resto = [todos[i] for i in todos if i not in usados]
        if resto:
            secs.append(("OUTRAS PREMISSAS", resto))
    else:
        secs = [(None, list(par.values()))]
        if idx:
            secs.append(("ÍNDICES DE REAJUSTE (estimativas para a data de cada reajuste)", list(idx.values())))
    if spec.get("contratos"):
        secs.append(("CONTRATOS (valor mensal atual)", [("ctr", c) for c in spec["contratos"]]))
    for tab in spec.get("tabelas_info", []):
        secs.append((tab["titulo"].upper(), [("tab", (tab, ln)) for ln in tab["linhas"]] + [("nota", tab.get("nota"))]))
    return secs


def _premissas(wb, spec):
    """Três colunas, como no modelo: Premissa | Valor | Fonte / critério."""
    ws = wb.create_sheet("Premissas")
    end: dict[str, str] = {}
    _cabecalho(ws, f"Condomínio {spec['condominio']} — Premissas da Previsão {spec['ano']}", "B", 3,
               "Células com texto azul e fundo lavanda são editáveis; todo o resto é calculado a partir delas.")
    _pinta(ws, 3, 1, 3, PatternFill(), B_FAIXA_TOPO)
    for col, h in zip("ABC", ("Premissa", "Valor", "Fonte / critério")):
        _put(ws, f"{col}4", h, F_HDR, fill=P_ESC)
    r = 5
    itens = []
    for i, (titulo, lista) in enumerate(_secoes_premissas(spec)):
        if titulo:
            _put(ws, f"A{r}", titulo, F_SEC)
            r += 1
        for tipo, obj in lista:
            if tipo == "nota":
                if obj:
                    _put(ws, f"A{r}", obj, F_NOTA)
                    r += 1
                continue
            if tipo in ("par", "idx"):
                end[obj["id"]] = f"Premissas!$B${r}"
            elif tipo == "ctr":
                end[f"c.{obj['id']}.valor"] = f"Premissas!$B${r}"
            itens.append((tipo, obj, r))
            r += 1
        r += 1

    F = Formulas(end)
    for tipo, obj, rr in itens:
        ws.row_dimensions[rr].height = 42
        if tipo in ("par", "idx"):
            val = obj["valor"] if tipo == "par" else obj["taxa"]
            formato = obj.get("formato", "moeda") if tipo == "par" else "pct"
            fmt = FMT.get(formato) if tipo == "par" else PCT2      # índice: 2 casas (ex.: Focus 5,32%)
            _put(ws, f"A{rr}", obj["nome"], F_N, align=TOPO, border=B_GRADE)
            if isinstance(val, str) and not val.startswith(("=", "{")):
                _put(ws, f"B{rr}", val, F_EDIT_B, fill=P_EDIT, border=B_GRADE)
            elif e_entrada(val):
                _put(ws, f"B{rr}", val, F_EDIT_B, fmt, P_EDIT, border=B_GRADE)
            else:
                _put(ws, f"B{rr}", F.celula(val), F_B, obj.get("formato_calc", fmt), border=B_GRADE)
            _put(ws, f"C{rr}", obj.get("fonte", ""), F_FONTE, align=TOPO, border=B_GRADE)
        elif tipo == "ctr":
            forn = f" · {obj['fornecedor']}" if obj.get("fornecedor") and obj["fornecedor"] not in ("—", "Não informado") else ""
            _put(ws, f"A{rr}", f"{obj['contrato']}{forn}", F_N, align=TOPO, border=B_GRADE)
            if obj.get("valor") is None:
                _put(ws, f"B{rr}", "—", F_B, align=Alignment(horizontal="center"), border=B_GRADE)
            else:
                _put(ws, f"B{rr}", obj["valor"], F_EDIT_B, MOEDA, P_EDIT, border=B_GRADE)
            mes = obj.get("mes")
            quando = (f"reajuste em {MESES_ABREV[mes - 1].lower()}" if isinstance(mes, int) and 1 <= mes <= 12
                      else "sem reajuste no ano")
            txt = f"Índice: {obj.get('indice_nome') or '—'}, {quando}. {obj.get('obs', '')}".strip()
            _put(ws, f"C{rr}", txt, F_FONTE, align=TOPO, border=B_GRADE)
        elif tipo == "tab":
            tab, ln = obj
            cols = tab["colunas"]
            _put(ws, f"A{rr}", " · ".join(str(x) for x in ln[:2] if x not in (None, "")), F_N, align=TOPO, border=B_GRADE)
            val = ln[2] if len(ln) > 2 else None
            _put(ws, f"B{rr}", val, F_B, MOEDA if isinstance(val, (int, float)) else None, border=B_GRADE)
            resto = [f"{h}: {_moeda_txt(x) if isinstance(x, float) else x}" for h, x in zip(cols[3:], ln[3:]) if x not in (None, "")]
            _put(ws, f"C{rr}", " · ".join(resto), F_FONTE, align=TOPO, border=B_GRADE)
    ws.column_dimensions["A"].width = 50
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 110
    return end


# ------------------------------------------------------------------ Previsão
MCOL = [L(8 + i) for i in range(12)]  # H..S
ULT = 24  # X


def _previsao(wb, spec, nome, end):
    ws = wb.create_sheet(nome)
    F = Formulas(end)
    v = Valores(spec)
    ano = spec["ano"]
    tem_adm = any(l.get("previsto_adm") is not None for g in spec["despesas"] for l in g["linhas"])
    var = f" · {spec['_variante']}" if spec.get("_variante") else ""
    _cabecalho(ws, f"Condomínio {spec['condominio']} — Previsão Orçamentária {ano} (Ordinária) — Revisada{var}",
               "C", ULT, spec.get("subtitulo", ""))
    _pinta(ws, 3, 1, ULT, PatternFill(), B_FAIXA_TOPO)
    for i, c in enumerate(MCOL):
        _put(ws, f"{c}4", i + 1, F_MES)
    hdr = ["Cód.", "Conta", spec.get("base_rotulo", "Média real"), "Previsto adm. (média/mês)",
           "Base mensal revisada", "Reajuste %", "Mês início (1–12)"] + [rotulo_mes(m, ano) for m in range(1, 13)] + \
          ["Média/mês revisada", "Total anual revisado",
           "Δ vs adm. (R$/mês)" if tem_adm else "Δ vs realizado (R$/mês)", "Índice aplicado", "Critério da revisão"]
    for i, h in enumerate(hdr):
        _put(ws, f"{L(1 + i)}5", h, F_HDR, fill=P_ESC, align=CENTRO, border=B_GRADE)
    ws.row_dimensions[5].height = 42
    r = 6
    refs = {"sheet": nome, "subtotais": [], "linhas": {}}

    def grade():
        for c in range(1, ULT + 1):
            ws.cell(r, c).border = B_GRADE

    def faixa_grupo(titulo):
        nonlocal r
        _pinta(ws, r, 1, ULT, P_GRP)
        _put(ws, f"A{r}", titulo, F_SEC, fill=P_GRP)
        r += 1

    def linha_sub(rotulo, r_ini, cols_soma):
        _pinta(ws, r, 1, ULT, P_SUB, B_GRADE)
        _put(ws, f"B{r}", rotulo, F_B, fill=P_SUB, border=B_GRADE)
        for c in cols_soma:
            _put(ws, f"{c}{r}", f"=SUM({c}{r_ini}:{c}{r - 1})", F_B, MOEDA, P_SUB, border=B_GRADE)

    # ---- outras receitas (só quando o cadastro tem)
    if spec.get("receitas"):
        faixa_grupo("OUTRAS RECEITAS (além da cota condominial) · coluna E: Sim = entra na previsão")
        r_ini = r
        for rec in spec["receitas"]:
            grade()
            _put(ws, f"B{r}", rec["conta"], F_CAL)
            _put(ws, f"C{r}", media_linha(rec, spec, v), F_CAL, MOEDA)
            _put(ws, f"E{r}", "Sim" if rec.get("considerar", True) else "Não", F_EDIT, align=Alignment(horizontal="center"))
            for c in MCOL:
                _put(ws, f"{c}{r}", f'=IF($E{r}="Sim",$C{r},0)', F_CAL, MOEDA)
            _put(ws, f"T{r}", f"=SUM(H{r}:S{r})/12", F_CAL, MOEDA)
            _put(ws, f"U{r}", f"=SUM(H{r}:S{r})", F_CAL, MOEDA)
            _put(ws, f"X{r}", rec.get("criterio", ""), F_CRIT)
            r += 1
        linha_sub("Total de outras receitas consideradas", r_ini, ["C"] + MCOL + ["T", "U"])
        refs["outras"] = r
        r += 1

    # ---- despesas
    for g in spec["despesas"]:
        faixa_grupo(g["grupo"])
        r_ini = r
        for l in g["linhas"]:
            reg = l["regra"]
            t = reg["tipo"]
            mref = f"$C{r}"
            grade()
            _put(ws, f"A{r}", l.get("codigo", ""), F_CAL)
            _put(ws, f"B{r}", l["conta"], F_CAL)
            _put(ws, f"C{r}", media_linha(l, spec, v), F_CAL, MOEDA)
            if l.get("previsto_adm") is not None:
                _put(ws, f"D{r}", l["previsto_adm"], F_CAL, MOEDA)

            def cel_base(ref, valor):
                if valor == "media":
                    _put(ws, ref, f"=C{r}", F_N, MOEDA)
                elif e_entrada(valor):
                    _put(ws, ref, valor, F_EDIT, MOEDA)
                else:
                    _put(ws, ref, F.celula(valor, mref), F_N, MOEDA)

            def cel_pct(ref, valor):
                if valor is None:
                    return
                if e_entrada(valor):
                    _put(ws, ref, valor, F_EDIT, PCT1)
                elif valor.startswith("{c.") and e_entrada(v.val(valor)):
                    # % de contrato sem índice (ex.: valor congelado): digitado na linha
                    _put(ws, ref, v.val(valor), F_EDIT, PCT1)
                elif valor.startswith("{c."):
                    ctr = next(c for c in spec["contratos"] if f"{{c.{c['id']}.pct}}" == valor)
                    _put(ws, ref, F.celula(ctr["pct"]), F_LINK, PCT1)
                else:
                    _put(ws, ref, F.celula(valor), F_LINK, PCT1)

            def cel_mes(ref, valor):
                if valor is None:
                    return
                # mês digitado na própria linha, como no modelo
                _put(ws, ref, v.val(valor), F_EDIT, align=Alignment(horizontal="center"))

            if t in ("indice", "parcelas"):
                cel_base(f"E{r}", reg["base"])
                cel_pct(f"F{r}", reg.get("pct"))
                cel_mes(f"G{r}", reg.get("mes"))
            elif t == "evento":
                cel_base(f"E{r}", reg["valor"])
                cel_mes(f"G{r}", reg["mes"])
            for c in MCOL:
                m = f"{c}$4"
                if t == "indice":
                    f = f'=$E{r}*(1+IF(AND($G{r}<>"",{m}>=$G{r}),$F{r},0))'
                elif t == "parcelas":
                    cond = ",".join(f"{m}={x}" for x in reg["meses"])
                    f = (f'=IF(OR({cond}),$E{r}*{reg.get("fator", 1)}'
                         f'*(1+IF(AND($G{r}<>"",{m}>=$G{r}),$F{r},0)),0)')
                elif t == "evento":
                    f = f"=IF({m}=$G{r},$E{r},0)"
                elif t == "segmentos":
                    partes = sorted(reg["partes"], key=lambda p: v.val(p["de"]))

                    def expr(p):
                        b = F.frag(p["base"], mref)
                        if p.get("pct") is None or p.get("mes") is None:
                            return b
                        return f"{b}*(1+IF({m}>={F.frag(p['mes'])},{F.frag(p['pct'])},0))"

                    f = expr(partes[0])
                    for p in partes[1:]:
                        f = f"IF({m}>={F.frag(p['de'])},{expr(p)},{f})"
                    f = "=" + f
                else:
                    raise ValueError(t)
                _put(ws, f"{c}{r}", f, F_CAL, MOEDA)
            _put(ws, f"T{r}", f"=SUM(H{r}:S{r})/12", F_CAL, MOEDA)
            _put(ws, f"U{r}", f"=SUM(H{r}:S{r})", F_CAL, MOEDA)
            _put(ws, f"V{r}", f"=T{r}-D{r}" if tem_adm else f"=T{r}-C{r}", F_B, MOEDA)
            _put(ws, f"W{r}", l.get("indice_rotulo", ""), F_IDX)
            _put(ws, f"X{r}", l.get("criterio", ""), F_CRIT)
            refs["linhas"][l["conta"]] = r
            r += 1
        linha_sub(f"Subtotal {g['grupo']}", r_ini, ["C", "D"] + MCOL + ["T", "U"])
        refs["subtotais"].append((g["grupo"], r))
        r += 1
    _pinta(ws, r, 1, ULT, P_ESC)
    _put(ws, f"B{r}", "TOTAL DAS DESPESAS", F_HDR, fill=P_ESC)
    for c in ["C", "D"] + MCOL + ["T", "U"]:
        _put(ws, f"{c}{r}", "=" + "+".join(f"{c}{sr}" for _, sr in refs["subtotais"]), F_HDR, MOEDA, P_ESC)
    refs["total"] = r
    r += 2
    for nota in spec.get("notas", []):
        _put(ws, f"B{r}", nota, F_NOTA)
        r += 1

    larguras = {"A": 7, "B": 33, "W": 26, "X": 95}
    larguras.update({c: 12 for c in "CDE"}, F=9, G=9)
    larguras.update({c: 12 for c in MCOL + ["T", "U", "V"]})
    for c, w in larguras.items():
        ws.column_dimensions[c].width = w
    if not tem_adm:
        ws.column_dimensions["D"].hidden = True
    ws.freeze_panes = "C6"
    return refs


# ------------------------------------------------------------------ Resumo
def _fr_txt(spec):
    val = Valores(spec).val(spec["cobranca"]["fr_pct"]) * 100
    return f"{val:.0f}%" if abs(val - round(val)) < 1e-9 else f"{val:.1f}%".replace(".", ",")


def _resumo(wb, spec, nome, end, prev):
    ws = wb.create_sheet(nome)
    F = Formulas(end)
    cob = spec["cobranca"]
    P = _q(prev["sheet"])
    ano, a2 = spec["ano"], _ano2(spec)
    cen = spec["cenarios"]
    ult = 1 + len(cen)  # última coluna da tabela de cenários
    tem_saldo = cob.get("saldo_atual") is not None
    tem_gar = any(m["tipo"] == "garantidora" for m in cob["modelos"].values())
    tem_outras = bool(prev.get("outras"))
    tem_meta = any(c["tipo"] == "meta_saldo" for c in cen)
    var = f" · {spec['_variante']}" if spec.get("_variante") else ""
    _cabecalho(ws, spec.get("resumo_titulo", f"Condomínio {spec['condominio']} — Previsão {ano}") + var, "B",
               ult + 1, spec.get("resumo_subtitulo", f"SINDICOMPANY | Previsão Orçamentária {ano}"),
               F_SUB_RESUMO, faixa_sub=True)

    linhas = [("hdr", "Cenário"),
              ("desp_mes", f"Despesa prevista {ano} (R$/mês, revisada)"),
              ("k", "Perda sobre a cota (inadimplência ou taxa da garantidora)" if tem_gar else "Perda real de arrecadação")]
    if tem_gar:
        linhas.append(("fixo", "Custo fixo da garantidora (R$/mês)"))
    if tem_outras:
        linhas.append(("outras_mes", "Outras receitas (R$/mês)"))
    if tem_meta or tem_saldo:
        linhas.append(("reserva", "Reserva para recompor o saldo (R$/mês)"))
    linhas += [("emissao", "Emissão ordinária (R$/mês)"), ("atual", "Emissão atual (R$/mês)"), ("reajuste", "REAJUSTE"),
               ("dif_mes", "Diferença por mês vs emissão atual"), ("dif_ano", "Diferença no ano"),
               ("fr", "Fundo de Reserva resultante (R$/mês)"), ("cota_fr", "Cota ordinária + FR (R$/mês)"),
               ("sec", f"O QUE ACONTECE EM {ano}"),
               ("entra_ano", "Arrecadação efetiva + outras receitas (R$/ano)" if tem_outras else "Arrecadação efetiva (R$/ano)"),
               ("desp_ano", "Despesa prevista (R$/ano)"), ("resultado", f"Resultado da Ordinária em {ano}")]
    if tem_saldo:
        linhas += [("saldo_final", f"Saldo da Ordinária em dez/{a2}"), ("saldo_meses", "Saldo em meses de despesa")]
    rows = {k: 3 + i for i, (k, _) in enumerate(linhas)}
    negrito = {"emissao", "resultado", "saldo_final"}
    for k, lab in linhas:
        rr = rows[k]
        if k == "hdr":
            _put(ws, f"A{rr}", lab, F_HDR, fill=P_ESC, align=CENTRO, border=Border(bottom=_fina))
        elif k == "sec":
            _pinta(ws, rr, 1, ult, P_GRP)
            _put(ws, f"A{rr}", lab, F_SEC, fill=P_GRP)
        elif k == "reajuste":
            _put(ws, f"A{rr}", lab, F_REAJ, fill=P_SUB, border=B_GRADE)
        else:
            _put(ws, f"A{rr}", lab, F_B if k in negrito else F_N, border=B_GRADE)
    ws.row_dimensions[rows["hdr"]].height = 36 if len(cen) <= 4 else 48
    ws.row_dimensions[rows["reajuste"]].height = 16.5
    _pinta(ws, rows["hdr"], ult + 1, ult + 1, P_ESC)

    fr = F.frag(cob["fr_pct"])
    cols = {c["id"]: L(2 + i) for i, c in enumerate(cen)}
    for c in cen:
        col = cols[c["id"]]
        R = lambda k: f"{col}{rows[k]}"  # noqa: E731
        mod = cob["modelos"][c["modelo"]]
        t = c["tipo"]
        rot = mod["rotulo"]
        nome_c = c["nome"] if (not tem_gar or rot.lower() in c["nome"].lower()) else f"{c['nome']} · {rot}"
        _put(ws, R("hdr"), nome_c, F_HDR, fill=P_ESC, align=CENTRO)
        _put(ws, R("desp_mes"), f"={P}T{prev['total']}", F_N, MOEDA, border=B_GRADE)
        if mod["tipo"] == "perda":
            _put(ws, R("k"), "=" + F.frag(mod["pct"]), F_N, PCT2, border=B_GRADE)
        else:
            _put(ws, R("k"), f"={F.frag(mod['taxa'])}*(1+{fr})", F_N, PCT2, border=B_GRADE)
        if tem_gar:
            fixo = (f"={F.frag(mod['taxa'])}*{F.frag(mod.get('incide_demais', 1))}*{F.frag(mod.get('demais', 0))}"
                    f"+{F.frag(mod.get('fixo_mes', 0))}") if mod["tipo"] == "garantidora" else "=0"
            _put(ws, R("fixo"), fixo, F_N, MOEDA, border=B_GRADE)
        if tem_outras:
            _put(ws, R("outras_mes"), f"={P}T{prev['outras']}", F_N, MOEDA, border=B_GRADE)
        if "reserva" in rows:
            if t == "meta_saldo":
                _put(ws, R("reserva"), f"=MAX(0,({F.frag(c['meta_meses'])}*{R('desp_mes')}-{F.frag(cob['saldo_atual'])})/12)",
                     F_N, MOEDA, border=B_GRADE)
            elif t == "reajuste":
                _put(ws, R("reserva"), "—", F_N, align=Alignment(horizontal="center"), border=B_GRADE)
            else:
                _put(ws, R("reserva"), "=0", F_N, MOEDA, border=B_GRADE)
        mais = (f"-{R('outras_mes')}" if tem_outras else "") + (f"+{R('fixo')}" if tem_gar else "")
        _put(ws, R("atual"), "=" + F.frag(cob["emissao_atual"]), F_N, MOEDA, border=B_GRADE)
        if t in ("equilibrio", "meta_saldo"):
            emi = f"=({R('desp_mes')}+{R('reserva')}{mais})/(1-{R('k')})" if "reserva" in rows \
                else f"=({R('desp_mes')}{mais})/(1-{R('k')})"
        elif t == "reajuste":
            emi = f"={R('atual')}*(1+{R('reajuste')})"
        elif t == "emissao":
            emi = "=" + F.frag(c["emissao"])
        elif t == "mesma_sobra":
            emi = f"=({R('desp_mes')}{mais}+{cols[c['de']]}{rows['resultado']}/12)/(1-{R('k')})"
        else:
            raise ValueError(t)
        _put(ws, R("emissao"), emi, F_B, MOEDA, border=B_GRADE)
        if t == "reajuste" and e_entrada(c["reajuste"]):
            _put(ws, R("reajuste"), c["reajuste"], F_REAJ_EDIT, PCT_REAJ, P_EDIT, border=B_GRADE)
        elif t == "reajuste":
            _put(ws, R("reajuste"), F.celula(c["reajuste"]), F_REAJ, PCT_REAJ, P_SUB, border=B_GRADE)
        else:
            _put(ws, R("reajuste"), f"={R('emissao')}/{R('atual')}-1", F_REAJ, PCT_REAJ, P_SUB, border=B_GRADE)
        _put(ws, R("dif_mes"), f"={R('emissao')}-{R('atual')}", F_N, MOEDA, border=B_GRADE)
        _put(ws, R("dif_ano"), f"={R('dif_mes')}*12", F_N, MOEDA, border=B_GRADE)
        _put(ws, R("fr"), f"={R('emissao')}*{fr}", F_N, MOEDA, border=B_GRADE)
        _put(ws, R("cota_fr"), f"={R('emissao')}+{R('fr')}", F_N, MOEDA, border=B_GRADE)
        entra = f"=({R('emissao')}*(1-{R('k')})" + (f"-{R('fixo')}" if tem_gar else "") + ")*12"
        if tem_outras:
            entra += f"+{P}U{prev['outras']}"
        _put(ws, R("entra_ano"), entra, F_N, MOEDA, border=B_GRADE)
        _put(ws, R("desp_ano"), f"={P}U{prev['total']}", F_N, MOEDA, border=B_GRADE)
        _put(ws, R("resultado"), f"={R('entra_ano')}-{R('desp_ano')}", F_B, MOEDA, border=B_GRADE)
        if tem_saldo:
            _put(ws, R("saldo_final"), f"={F.frag(cob['saldo_atual'])}+{R('resultado')}", F_B, MOEDA, border=B_GRADE)
            _put(ws, R("saldo_meses"), f"={R('saldo_final')}/{R('desp_mes')}", F_N, MESES_FMT, border=B_GRADE)

    r = rows[linhas[-1][0]] + 2
    for txt in spec.get("resumo_notas", []):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ult)
        _put(ws, f"A{r}", txt, F_NOTA, align=TOPO)
        ws.row_dimensions[r].height = 40
        r += 1
    for item in spec.get("resumo_linhas", []):          # ex.: "Se a adm. estornar o 13º..."
        _put(ws, f"A{r}", item["rotulo"], F_B)
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=ult)
        _put(ws, f"B{r}", item["texto"], F_N, align=TOPO)
        ws.row_dimensions[r].height = 28
        r += 1
    _put(ws, f"A{r}", "Total anual da despesa revisada:", F_N)
    _put(ws, f"B{r}", f"={P}U{prev['total']}", F_N, MOEDA)
    r += 2

    # ---- boleto por unidade (tipo a tipo, como no modelo)
    b = spec["boletos"]
    itens = b.get("itens", [])
    per = periodos_boleto(itens)
    ref_txt = b.get("referencia", "")
    bol_ult = 2 + len(cen)
    atual_ref = F.frag(cob["emissao_atual"])

    def lab_per(ini, fim):
        if len(per) == 1:
            return "Boleto"
        if ini == 1:
            return f"Boleto {MESES_ABREV[0].lower()}–{MESES_ABREV[fim - 1].lower()}/{a2}"
        return f"Boleto a partir de {MESES_ABREV[ini - 1].lower()}/{a2}"

    _put(ws, f"A{r}", "Boleto por unidade (R$/mês)", F_SEC11)
    r += 1
    resumo_bol = {}
    for ti, tipo in enumerate(b["tipos"]):
        _put(ws, f"A{r}", f"{tipo['nome']} ({tipo['unidades']} unidades)", F_HDR, fill=P_ESC, align=CENTRO)
        _put(ws, f"B{r}", f"Atual ({ref_txt})", F_HDR, fill=P_ESC, align=CENTRO)
        for i, c in enumerate(cen):
            _put(ws, f"{L(3 + i)}{r}", ws[f"{cols[c['id']]}{rows['hdr']}"].value, F_HDR, fill=P_ESC, align=CENTRO)
        ws.row_dimensions[r].height = 26.5 if len(cen) <= 4 else 48
        r += 1
        rc, rf = r, r + 1
        cota_txt = repr(tipo["cota"])
        _put(ws, f"A{rc}", "Cota ordinária", F_N, border=B_GRADE)
        _put(ws, f"A{rf}", f"Fundo de Reserva ({_fr_txt(spec)})", F_N, border=B_GRADE)
        _put(ws, f"B{rc}", f"={cota_txt}", F_N, MOEDA, border=B_GRADE)
        _put(ws, f"B{rf}", f"=B{rc}*{fr}", F_N, MOEDA, border=B_GRADE)
        for i, c in enumerate(cen):
            col = L(3 + i)
            _put(ws, f"{col}{rc}", f"={cols[c['id']]}${rows['emissao']}*{cota_txt}/{atual_ref}", F_N, MOEDA, border=B_GRADE)
            _put(ws, f"{col}{rf}", f"={col}{rc}*{fr}", F_N, MOEDA, border=B_GRADE)
        r += 2
        r_it = {}
        for it in itens:
            _put(ws, f"A{r}", it["nome"], F_N, border=B_GRADE)
            for ci in range(len(cen) + 1):
                _put(ws, f"{L(2 + ci)}{r}", f"={it['valores'][ti]!r}", F_N, MOEDA, border=B_GRADE)
            r_it[it["nome"]] = r
            r += 1
        r_per = []
        for (ini, fim) in per:
            ativos = [r_it[it["nome"]] for it in itens if not it.get("ate_mes") or fim <= it["ate_mes"]]
            rotulo = lab_per(ini, fim)
            if ini > 1:
                acabou = [it.get("rotulo_curto", it["nome"]) for it in itens if it.get("ate_mes") and it["ate_mes"] < ini]
                if len(acabou) == 1:
                    rotulo += f" (fim da {acabou[0]})"
            _put(ws, f"A{r}", rotulo, F_B, fill=P_SUB, border=B_GRADE)
            for ci in range(len(cen) + 1):
                col = L(2 + ci)
                if ini == 1:
                    ultimo = r - 1
                    f = f"=SUM({col}{rc}:{col}{ultimo})" if len(ativos) == len(itens) else \
                        "=" + "+".join([f"{col}{rc}", f"{col}{rf}"] + [f"{col}{x}" for x in ativos])
                else:
                    fora = [r_it[it["nome"]] for it in itens if r_it[it["nome"]] not in ativos]
                    f = f"={col}{r_per[0]}" + "".join(f"-{col}{x}" for x in fora)
                _put(ws, f"{col}{r}", f, F_B, MOEDA, P_SUB, border=B_GRADE)
            r_per.append(r)
            r += 1
        for (ini, fim), rp in zip(per, r_per):
            meio = lab_per(ini, fim).replace("Boleto", "").strip()
            _put(ws, f"A{r}", f"Variação {meio + ' ' if meio else ''}vs boleto atual", F_N, border=B_GRADE)
            for i in range(len(cen)):
                col = L(3 + i)
                _put(ws, f"{col}{r}", f"={col}{rp}/$B{r_per[0]}-1", F_N, PCT1, border=B_GRADE)
            r += 1
        resumo_bol[tipo["nome"]] = {"cota": rc, "periodos": r_per}
    if b.get("nota"):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=bol_ult)
        _put(ws, f"A{r}", b["nota"], F_NOTA)
        r += 1
    r += 1

    if spec.get("pontos_atencao") and not spec.get("_variante"):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=bol_ult)
        _put(ws, f"A{r}", "Pontos de atenção", F_SEC11, align=TOPO)
        r += 1
        for i, p in enumerate(spec["pontos_atencao"], 1):
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=bol_ult)
            _put(ws, f"A{r}", f"{i}. {p}", F_PONTO, align=TOPO)
            ws.row_dimensions[r].height = 40
            r += 1
    ws.column_dimensions["A"].width = 50
    for i in range(len(cen) + 1):
        ws.column_dimensions[L(2 + i)].width = 22
    ws.freeze_panes = "B4"
    return {"sheet": nome, "cols": cols, "rows": rows, "boleto": resumo_bol, "fim": r}


# ------------------------------------------------------------------ Conferência
def _conferencia(wb, spec, end, conjuntos):
    ws = wb.create_sheet("Conferência")
    F = Formulas(end)
    _cabecalho(ws, "Checagens automáticas", "B", 5)
    for col, h in zip("ABCDE", ("Checagem", "Valor na planilha", "Valor esperado (fonte)", "Diferença", "Status")):
        _put(ws, f"{col}3", h, F_HDR, fill=P_ESC, border=B_FAIXA_TOPO)
    r = 4

    def check(nome, calc, esperado, tol=0.05):
        nonlocal r
        _put(ws, f"A{r}", nome, F_N, border=B_GRADE)
        _put(ws, f"B{r}", calc, F_N, MOEDA, border=B_GRADE)
        _put(ws, f"C{r}", esperado, F_N, MOEDA, border=B_GRADE)
        _put(ws, f"D{r}", f"=B{r}-C{r}", F_N, MOEDA, border=B_GRADE)
        _put(ws, f"E{r}", f'=IF(ABS(D{r})<{tol},"OK","VERIFICAR")', F_OK, border=B_GRADE)
        r += 1

    cj0 = conjuntos[0]
    P0 = _q(cj0["prev"]["sheet"])
    cob = spec["cobranca"]
    tipos = spec["boletos"]["tipos"]
    for item in spec.get("conferencias", []):
        calc = item["calc"]
        if calc == "media_despesas":
            f = f"={P0}C{cj0['prev']['total']}"
        elif calc == "previsto_adm":
            f = f"={P0}D{cj0['prev']['total']}"
        elif calc.startswith("param:"):
            f = "=" + F.frag("{" + calc[6:] + "}")
        else:
            raise ValueError(calc)
        check(item["nome"], f, item["esperado"])
    for cj in conjuntos:
        P = _q(cj["prev"]["sheet"])
        pr = cj["prev"]
        suf = f" · {cj['nome']}" if len(conjuntos) > 1 else ""
        check(f"Total anual = soma dos 12 meses{suf}", f"={P}U{pr['total']}", f"=SUM({P}H{pr['total']}:S{pr['total']})")
    desc = " + ".join(f"{t['unidades']} × {_moeda_txt(t['cota'])}" for t in tipos)
    check(f"Emissão atual = {desc}", "=" + F.frag(cob["emissao_atual"]),
          "=" + "+".join(f"{t['unidades']}*{t['cota']!r}" for t in tipos))
    for cj in conjuntos:
        S = _q(cj["resumo"]["sheet"])
        rows, cols = cj["resumo"]["rows"], cj["resumo"]["cols"]
        bol = cj["resumo"]["boleto"]
        suf = f" · {cj['nome']}" if len(conjuntos) > 1 else ""
        for i, c in enumerate(spec["cenarios"]):
            col_b = L(3 + i)
            soma = "+".join(f"{S}{col_b}{bol[t['nome']]['cota']}*{t['unidades']}" for t in tipos)
            check(f"Cotas por unidade × nº de unidades = emissão ({c['nome']}){suf}",
                  "=" + soma, f"={S}{cols[c['id']]}{rows['emissao']}")
        for c in spec["cenarios"]:
            res = f"={S}{cols[c['id']]}{rows['resultado']}"
            if c["tipo"] == "equilibrio":
                check(f"{c['nome']}: resultado do ano = 0{suf}", res, 0)
            elif c["tipo"] == "meta_saldo":
                check(f"{c['nome']}: saldo em dez/{_ano2(spec)} = meta{suf}", f"={S}{cols[c['id']]}{rows['saldo_final']}",
                      f"={F.frag(c['meta_meses'])}*{S}{cols[c['id']]}{rows['desp_mes']}")
            elif c["tipo"] == "mesma_sobra":
                check(f"{c['nome']}: mesma sobra do {c['de']}{suf}", res, f"={S}{cols[c['de']]}{rows['resultado']}")
    ws.conditional_formatting.add(f"E4:E{r}", CellIsRule(operator="equal", formula=['"VERIFICAR"'],
                                                        font=Font(name=FT, size=10, bold=True, color="FFC00000")))
    ws.column_dimensions["A"].width = 62
    for c in "BCDE":
        ws.column_dimensions[c].width = 18


# ------------------------------------------------------------------ montagem
def gerar(spec: dict, destino: str) -> dict:
    wb = Workbook()
    wb.remove(wb.active)
    end = _premissas(wb, spec)
    conjuntos = []
    sets = [("Principal", spec, "")]
    for var in spec.get("variantes", []):
        sv = aplicar_variante(spec, var)
        sv["_variante"] = var["nome"]
        sets.append((var["nome"], sv, f" ({var['nome']})"))
    ano = spec["ano"]
    for nome, sp, suf in sets:
        prev = _previsao(wb, sp, f"Previsão {ano}{suf}"[:31], end)
        rs = _resumo(wb, sp, f"Resumo{suf}"[:31], end, prev)
        conjuntos.append({"nome": nome, "prev": prev, "resumo": rs})
    _conferencia(wb, spec, end, conjuntos)
    ordem = ["Resumo", "Premissas", f"Previsão {ano}"]
    for _, _, suf in sets[1:]:
        ordem += [f"Resumo{suf}"[:31], f"Previsão {ano}{suf}"[:31]]
    ordem += ["Conferência"]
    wb._sheets = [wb[n] for n in ordem]
    wb.active = 0
    wb.save(destino)
    return {"conjuntos": conjuntos, "enderecos": end}
