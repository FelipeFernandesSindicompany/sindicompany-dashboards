"""
Conciliador específico — Giardino D'Itália (Lello).

Cadastrado como empresa_gestora="iello_pdf" (Balancete Mensal de 3 páginas, só totais por categoria — ConciliadorBalanceteMensal). Em
out/2026 a administradora enviou a PRESTAÇÃO DE CONTAS COMPLETA (centenas de páginas): capa/protocolo, Balancete (3 págs.), extratos, e, para
cada grupo de despesa, uma LISTAGEM ("Despesas com Pessoal", "Serviços Terceirizados", "Consumos"...) seguida dos documentos que a sustentam
(solicitação de pagamento, boleto, nota fiscal, e-mail, "Comprovante de Pagamento" do banco). O formato é escolhido pelo conteúdo:

  PDF resumido (só o Balancete)            → ConciliadorBalanceteMensal, como sempre (consistência aritmética interna)
  PDF completo (listagens + comprovantes)  → cada lançamento da listagem vira `despesa_listada`; os documentos de cada seção são separados em
                                             "pagamentos" (cada um termina na página do Comprovante de Pagamento) e ligados ao lançamento pelo
                                             VALOR; o lançamento sem documento com o valor fica sem `comprovante_anexado`.

Os dois formatos passam depois pelas mesmas regras gerais (regras_gerais/extratores/balancete_mensal.py lê o Balancete onde ele estiver).
"""
import re
from pathlib import Path

from conciliacao.balancete_mensal import ConciliadorBalanceteMensal
from conciliacao.base import RegistroComprovante
from conciliacao.lirba_pdf import preencher_de_texto as _preencher_via_cadeia_compartilhada
from conciliacao.lirba_pdf import valor_aparece_no_texto as _valor_aparece_no_texto

_RE_ANCORA = re.compile(r"^(\d{3,4})\s+(\d{2}/\d{2}/\d{4})\s*(.*?)\s*R\$\s*(-?[\d.]+,\d{2})\s*(?:R\$\s*(-?[\d.]+,\d{2}))?\s*$")
_RE_SUBCATEGORIA = re.compile(r"^(.+?)\s+-\s+(.+)$")
_RE_TOTAL = re.compile(r"^Total\s+R\$\s*([\d.]+,\d{2})\s+R\$\s*([\d.]+,\d{2})\s*$")
_IGNORAR = re.compile(r"^(Per[ií]odo de|Dia do fechamento|Cont\s+Data|P[aá]gina\s+\d+)", re.IGNORECASE)
_RE_DATA_PAGAMENTO = re.compile(r"Data\s+(?:de|do)\s+pagamento:?\s*(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
_RE_DATA_VENCIMENTO = re.compile(r"Data\s+(?:de|do)\s+vencimento:?\s*(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
_RE_DIVISORIA = re.compile(r"^[A-ZÀ-Ü ,/.-]+(\n[A-ZÀ-Ü ,/.-]+)*\nPágina \d+$")
_SECOES_SEM_COMPROVANTE = {"receitas", "resumo analítico - aprovar contas"}


def _num(s: str) -> float:
    s = s.strip()
    neg = s.startswith("-")
    v = float(re.sub(r"[^\d,]", "", s).replace(",", "."))
    return -v if neg else v


def _fmt(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _juntar(paginas: list[int], textos: dict) -> str:
    sep = chr(10) * 2 + "---" + chr(10) * 2
    return sep.join("[Página %d]" % p + chr(10) + textos[p] for p in paginas)


def _tem_nf(texto: str, nf: str) -> bool:
    """O nº da nota fiscal aparece no texto, também na forma impressa da DANFE ("Nº 000.006.796" para a NF 6796)."""
    limpo = re.sub(r"(?<=\d)\.(?=\d{3}(?!\d))", "", texto or "")
    return bool(re.search(r"(?<![\d.,])0*" + re.escape(nf) + r"(?![\d,])", limpo))


def eh_prestacao_completa(caminho: Path) -> bool:
    """True quando o PDF é a prestação completa da Lello (listagens "Histórico de Lançamentos" com Débito/Crédito), não só o Balancete."""
    import fitz
    try:
        with fitz.open(str(caminho)) as doc:
            if len(doc) <= 12:
                return False
            return sum(1 for i in range(min(len(doc), 120)) if "Histórico de Lançamentos" in doc[i].get_text()
                       and "Dia do fechamento" in doc[i].get_text()) >= 3
    except Exception:
        return False


def mapa_secoes(caminho: Path) -> list[dict]:
    """Seções da prestação: [{"titulo", "listagem": [páginas], "anexos": [páginas]}]. A divisória é uma página curta com o nome do grupo; a
    listagem vem logo depois (páginas com "Histórico de Lançamentos"/continuação até o "Total"); o resto, até a próxima divisória, são os anexos."""
    import fitz
    with fitz.open(str(caminho)) as doc:
        textos = [doc[i].get_text() for i in range(len(doc))]
    n = len(textos)
    inicios = [i for i, t in enumerate(textos) if "Histórico de Lançamentos" in t and "Dia do fechamento" in t]
    secoes = []
    for k, i in enumerate(inicios):
        titulo = [x.strip() for x in textos[i].split(chr(10)) if x.strip()][1]
        if titulo.lower() in _SECOES_SEM_COMPROVANTE:
            continue
        # listagem: da página i até a que traz a linha "Total R$ x R$ y" (pode continuar na página seguinte)
        lst = [i + 1]
        j = i
        while not re.search(r"^Total(\s+R\$.*|\s*)$", textos[j], re.MULTILINE) and j + 1 < n:
            j += 1
            lst.append(j + 1)
        # os anexos vão até a divisória seguinte (página curta só com o nome do grupo, ex.: "SERVIÇOS TERCEIRIZADOS", "CONTAS EXTRAORDINÁRIAS")
        # ou até a próxima listagem
        proxima = inicios[k + 1] if k + 1 < len(inicios) else n
        fim = proxima
        for q in range(j + 1, proxima):
            if _RE_DIVISORIA.match(textos[q].strip()):
                fim = q
                break
        secoes.append({"titulo": titulo, "listagem": lst, "anexos": list(range(j + 2, fim + 1))})
    return secoes


def ler_listagem(caminho: Path, paginas: list[int]) -> tuple[list[dict], float | None]:
    """Lançamentos de uma listagem: [{"pagina","bbox","conta","subcategoria","cont","data","descricao","valor"}] e o Total impresso."""
    import pdfplumber
    lancs: list[dict] = []
    total = None
    conta = subcat = None
    with pdfplumber.open(str(caminho)) as pdf:
        for pn in paginas:
            pg = pdf.pages[pn - 1]
            linhas = [(ln["x0"], ln["top"], ln["x1"], ln["bottom"], (ln.get("text") or "").strip()) for ln in pg.extract_text_lines(return_chars=False)]
            ancoras, descr = [], []
            for x0, top, x1, bottom, t in linhas:
                if not t or _IGNORAR.match(t) or top > 800:
                    continue
                mt = _RE_TOTAL.match(t)
                if mt:
                    total = _num(mt.group(1))
                    continue
                if top < 90:
                    continue
                if re.fullmatch(r"R\$\s*[\d.]+,\d{2}\s+R\$\s*[\d.]+,\d{2}", t):      # total que começou a página seguinte
                    continue
                ma = _RE_ANCORA.match(t)
                if ma and x0 < 60:
                    ancoras.append({"cont": ma.group(1), "data": ma.group(2), "meio": ma.group(3), "valor": _num(ma.group(4)), "bbox": (x0, top, x1, bottom),
                                    "conta": conta, "subcategoria": subcat, "linhas_desc": []})
                    continue
                if 50 <= x0 <= 70 and _RE_SUBCATEGORIA.match(t):
                    ms = _RE_SUBCATEGORIA.match(t)
                    conta, subcat = ms.group(1).strip(), ms.group(2).strip()
                    continue
                if x0 >= 120:
                    descr.append((top, bottom, x0, x1, t))
            for top, bottom, x0, x1, t in descr:               # linha de descrição → lançamento mais próximo na vertical
                if not ancoras:
                    continue
                a = min(ancoras, key=lambda z: abs(z["bbox"][1] - top))
                a["linhas_desc"].append((top, t, (x0, top, x1, bottom)))
            for a in ancoras:
                a["linhas_desc"].sort()
                acima = [t for top, t, _ in a["linhas_desc"] if top < a["bbox"][1] - 2]
                abaixo = [t for top, t, _ in a["linhas_desc"] if top > a["bbox"][1] + 2]
                desc = " ".join(acima + ([a["meio"]] if a["meio"] else []) + abaixo).strip()
                x0, y0, x1, y1 = a["bbox"]
                for _, _, bb in a["linhas_desc"]:
                    x0, y0, x1, y1 = min(x0, bb[0]), min(y0, bb[1]), max(x1, bb[2]), max(y1, bb[3])
                lancs.append({"pagina": pn, "bbox": (x0, y0, x1, y1), "conta": a["conta"], "subcategoria": a["subcategoria"], "cont": a["cont"],
                              "data": a["data"], "descricao": re.sub(r"\s+", " ", desc), "valor": a["valor"]})
    return lancs, total


class Conciliador(ConciliadorBalanceteMensal):
    def extrair_comprovantes(self, caminho: Path) -> list:
        if not eh_prestacao_completa(Path(caminho)):
            return super().extrair_comprovantes(caminho)
        return self._registros_prestacao_completa(Path(caminho))

    def _registros_prestacao_completa(self, caminho: Path) -> list:
        import fitz
        from conciliacao import ocr
        from conciliacao.lirba_pdf import RE_MARCADOR_NF, RE_NF_NA_DESCRICAO

        _RE_COMPROVANTE = re.compile(r"^\s*Comprovante\s+de\s+(Pagamento|Transfer|Transa|D[eé]bito|Opera)", re.IGNORECASE)
        with fitz.open(str(caminho)) as doc:
            nativo = {i + 1: doc[i].get_text() for i in range(len(doc))}

        # 1) listagens e texto das páginas de anexo de cada seção (escaneadas, quase sem texto, são lidas por OCR)
        secoes = []
        for sec in mapa_secoes(caminho):
            lancs, _total = ler_listagem(caminho, sec["listagem"])
            if not lancs:
                continue
            textos = {p: nativo[p] for p in sec["anexos"]}
            escaneadas = [p for p in sec["anexos"] if len(textos[p].strip()) < 150]
            for kwargs in ({"nativa": True, "dpi": 150}, {"dpi": 200}):          # imagem enorme: o modo "nativa" falha, renderiza a página
                faltam = [p for p in escaneadas if len(textos[p].strip()) < 150]
                if not faltam:
                    break
                try:
                    lidas = ocr.ocr_paginas(Path(caminho), [p - 1 for p in faltam], **kwargs)
                    for p in faltam:
                        t = (lidas.get(p - 1) or "").strip()
                        if len(t) > len(textos[p].strip()):
                            textos[p] = t
                except Exception:
                    pass
            secoes.append({"sec": sec, "lancs": lancs, "textos": textos})

        registros: list[RegistroComprovante] = []
        n_lanc = 0
        todos_comprovantes: dict[int, str] = {}                       # página do comprovante do banco -> texto (todas as seções)
        for s in secoes:
            for p, t in s["textos"].items():
                if _RE_COMPROVANTE.match(t):
                    todos_comprovantes[p] = t

        def _nf(desc: str) -> str | None:
            # o PDF quebra a descrição no meio do número ("NF: 45029 0"): aceita um espaço entre dígitos
            m = re.search(r"\bN\.?F\.?S?\.?-?E?\.?:?\s*(\d[\d ]{1,12}\d)(?![\d.]*,\d{2}\b)", desc or "", re.IGNORECASE)
            if m:
                numero = m.group(1)
                if " " in numero:
                    partes = numero.split(" ")
                    numero = partes[0] + (partes[1] if len(partes) == 2 and len(partes[1]) == 1 else "")
                return numero
            m2 = RE_NF_NA_DESCRICAO.search(desc or "")
            return m2.group(1) if m2 else None

        def _paginas_de_apoio(textos: dict, v: float, nf: str | None, excluir: set) -> list[int]:
            """Documentos do pagamento (NF, boleto, guia, e-mail...): páginas da seção, fora do comprovante do banco, que trazem o valor do
            lançamento ou o número da nota fiscal citado na descrição (junto de um marcador de nota fiscal)."""
            achadas = []
            for p, t in textos.items():
                if p in excluir or p in todos_comprovantes:
                    continue
                if v and _valor_aparece_no_texto(t, v):
                    achadas.append(p)
                elif nf and _tem_nf(t, nf) and RE_MARCADOR_NF.search(t):
                    achadas.append(p)
            return achadas

        def _montar(codigo: str, pag_comp: int | None, apoio: list[int], textos: dict, v: float, agrupado: float | None = None) -> RegistroComprovante:
            paginas = sorted(set(apoio + ([pag_comp] if pag_comp else [])))
            comp = RegistroComprovante(pagina=pag_comp or paginas[0], tipo_documento="comprovante_anexado", codigo=codigo)
            banc_texto = todos_comprovantes.get(pag_comp, "") if pag_comp else ""
            if banc_texto:
                _preencher_via_cadeia_compartilhada(comp, banc_texto)
            comp.texto_bruto = _juntar(paginas, {**textos, **({pag_comp: banc_texto} if pag_comp else {})})
            m_pg = _RE_DATA_PAGAMENTO.search(banc_texto)
            m_vc = _RE_DATA_VENCIMENTO.search(banc_texto)
            if m_pg:
                comp.pagamento = m_pg.group(1)
            if m_vc:
                comp.vencimento = m_vc.group(1)
            # o valor da listagem está escrito num documento do pagamento (ex.: boleto que quita 2 notas): confirmado
            if agrupado:                      # pagamento que quita vários lançamentos: o valor do comprovante é o TOTAL pago
                comp.valor = agrupado
            elif any(_valor_aparece_no_texto(textos.get(p, ""), v) for p in paginas):
                comp.valor = v
            return comp

        pendentes = []                                                # lançamentos sem documento por valor: tentativa de pagamento agrupado
        for s in secoes:
            sec, lancs, textos = s["sec"], s["lancs"], s["textos"]
            comp_secao = [p for p in sec["anexos"] if p in todos_comprovantes]
            usados: set[int] = set()
            ultimo = -1
            for l in lancs:
                n_lanc += 1
                codigo = f"L{n_lanc:03d}"
                x0, y0, x1, y1 = l["bbox"]
                registros.append(RegistroComprovante(
                    pagina=l["pagina"], tipo_documento="despesa_listada", codigo=codigo, descricao=l["descricao"][:200], vencimento=l["data"],
                    valor=l["valor"], conta=l["conta"], categoria_demonstrativo=l["subcategoria"] or sec["titulo"],
                    texto_bruto=f"{codigo} {l['data']} {l['descricao']} {_fmt(l['valor'])}",
                    bbox_crop=(max(0.0, x0 - 6), max(0.0, y0 - 2), x1 + 6, y1 + 2)))
                v = abs(l["valor"])
                nf = _nf(l["descricao"])
                com_valor = [p for p in comp_secao if _valor_aparece_no_texto(todos_comprovantes[p], v)]
                pag_comp = None
                if com_valor:
                    livres = [p for p in com_valor if p not in usados]
                    pag_comp = next((p for p in livres if p >= ultimo), None) or (livres[0] if livres else com_valor[0])
                    usados.add(pag_comp)
                    ultimo = max(ultimo, pag_comp)
                apoio = _paginas_de_apoio(textos, v, nf, {pag_comp} if pag_comp else set())
                if pag_comp is None:                  # sem comprovante do banco com o valor: pode ser pagamento agrupado (abaixo)
                    pendentes.append((codigo, l, nf, textos, apoio))
                    continue
                registros.append(_montar(codigo, pag_comp, apoio, textos, v))

        # 2) pagamento AGRUPADO: lançamentos sem documento próprio, com o MESMO nº de NF na descrição, cuja soma é o valor de um comprovante
        # (ex.: a NF da administradora, paga numa transferência única, aparece em 4 lançamentos — gestão de recebimentos, apoio à cobrança...)
        por_nf: dict[str, list] = {}
        for item in pendentes:
            if item[2]:
                por_nf.setdefault(item[2], []).append(item)
        todos_textos = {p: t for s in secoes for p, t in s["textos"].items()}
        agrupados: set[str] = set()
        for nf, itens in por_nf.items():
            soma = round(sum(abs(i[1]["valor"]) for i in itens), 2)
            alvo = next((p for p, t in todos_comprovantes.items() if _valor_aparece_no_texto(t, soma)), None)
            if alvo is None:
                continue
            for codigo, l, _nf_, _textos, _apoio in itens:
                apoio = [p for p, t in todos_textos.items() if p not in todos_comprovantes and _tem_nf(t, nf)
                         and RE_MARCADOR_NF.search(t)]
                registros.append(_montar(codigo, alvo, apoio, todos_textos, abs(l["valor"]), agrupado=soma))
                agrupados.add(codigo)
        # sem comprovante do banco: fica o que houver de documento de apoio com o valor (ex.: resumo do adiantamento) — sem data de pagamento
        for codigo, l, _nf_, textos, apoio in pendentes:
            if codigo not in agrupados and apoio:
                registros.append(_montar(codigo, None, apoio, textos, abs(l["valor"])))
        return registros
