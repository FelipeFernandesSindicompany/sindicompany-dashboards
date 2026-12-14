"""
CLI do motor de conciliação — mesmo estilo de scripts/injetar_mes.py
(argparse, ROOT no sys.path, mensagens em pt-BR).

Etapas independentes e retomáveis (cada uma lê/escreve em
data/<pasta_dados>/conciliacao/<mes>/vN/ — ver conciliacao/storage.py):

  extrair      Lê o PDF da pasta de prestação de contas, extrai
               RegistroComprovante[] (conciliacao/<administradora>.py) e roda
               o matching determinístico (conciliacao/matching.py) contra o
               demonstrativo (reaproveita o adapter existente em adapters/).
               Sempre cria uma NOVA versão (vN+1).

  interpretar  Gera (ou re-gera) o esqueleto de achados_revisados.json a
               partir dos achados brutos da versão corrente, para revisão
               humana ou por agente. Atualiza a versão corrente in-place.

  render       Valida achados_revisados.json (conciliacao/interpretacao.py)
               e gera relatorio_final.pdf (conciliacao/render.py). Atualiza a
               versão corrente in-place.

Uso:
  python scripts/gerar_relatorio_conciliacao.py --condominio spazio_jardins_da_orla \
      --mes 2026-08 --arquivo "ORLA AGOSTO 2026.pdf" --etapa extrair

  python scripts/gerar_relatorio_conciliacao.py --condominio spazio_jardins_da_orla \
      --mes 2026-08 --etapa interpretar

  python scripts/gerar_relatorio_conciliacao.py --condominio spazio_jardins_da_orla \
      --mes 2026-08 --etapa render
"""
import argparse
import json
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from adapters import get_adapter
from conciliacao import get_conciliador
from conciliacao import storage
from conciliacao.base import Achado, AchadoRevisado, RegistroComprovante, chave_registro
from conciliacao.matching import (
    gerar_achados, gerar_achados_lirba, gerar_achados_datadigitus, gerar_achados_lirba_e_datadigitus, gerar_achados_auxiliadora, gerar_achados_ucondo, gerar_achados_gcont, gerar_achados_gcont_portal,
    gerar_achados_balancete_mensal, gerar_achados_palm_beach, gerar_achados_planilha_com_links,
)
from conciliacao import interpretacao
from conciliacao import matching
from conciliacao import render
from conciliacao import analise_financeira
from conciliacao import demonstrativo_reader
from conciliacao import categorias_novas
from conciliacao import pasta_prestacao
from conciliacao import checagens_leitura
from conciliacao import config_validacao
from conciliacao.regras_gerais import pipeline as regras_gerais_pipeline
from conciliacao.regras_gerais import evidencias as regras_gerais_evidencias
from conciliacao import evidencias
from conciliacao import evidencia_planilha
from conciliacao import destaques

CONDOMINIOS_JSON = ROOT / "config" / "condominios.json"

MESES_FULL = {
    1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril", 5: "Maio", 6: "Junho",
    7: "Julho", 8: "Agosto", 9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro",
}
SEVERIDADE_LABEL = {
    "critico": "GRAVIDADE CRÍTICA",
    "alto": "GRAVIDADE ALTA",
    "atencao": "ATENÇÃO",
    "informativo": "VERIFICADO / INFORMATIVO",
}

# Nome de exibição por empresa_gestora — mesmos ids usados em adapters/__init__.py::ADAPTERS.
ADMINISTRADORA_LABEL = {
    "addomus_pdf": "Addomus",
    "lirba_pdf": "Lirba",
    "iello_pdf": "Iello",
    "lello_pdf": "Lello",
    "datadigitus_pdf": "DataDigitus",
    "manager_adm_pdf": "Manager ADM",
    "sk_condominios_pdf": "SK Condomínios",
    "alliz_pdf": "Alliz",
    "consvicta_pdf": "Consvicta",
    "habitacional_xlsx": "Habitacional",
    "gk_pdf": "GK ADM",
    "convivium_pdf": "Convivium",
    "lfc_xlsx": "LFC",
    "lello_xls": "Lello",
    "auxiliadora_xls": "Auxiliadora Predial",
    "ucondo_pdf": "Conviver MRV",
}

# Cada administradora tem regras de matching próprias — ver conciliacao/matching.py.
# Definido em nível de módulo (não só dentro de etapa_extrair) porque
# etapa_render também precisa saber qual função foi usada, para montar o
# registro interno de verificações (verificacoes.json) — ver _montar_verificacoes().
GERAR_ACHADOS_POR_EMPRESA = {
    "addomus_pdf": gerar_achados,
    "lirba_pdf": gerar_achados_lirba,
    # Habitacional usa o mesmo par "despesa_listada"/"comprovante_anexado"
    # do Lirba (só muda a origem: hyperlink do Excel em vez de página de
    # PDF) — reaproveita a regra de matching sem duplicar.
    "habitacional_xlsx": gerar_achados_planilha_com_links,
    "lfc_xlsx": gerar_achados_planilha_com_links,
    # DataDigitus não tem comprovante escaneado nem link anexado — só a
    # listagem de despesas do próprio demonstrativo, então usa regras
    # diferentes (duplicidade por data+valor+categoria e divergência
    # soma-x-total-declarado), ver conciliacao/matching.py.
    "datadigitus_pdf": gerar_achados_datadigitus,
    # gk_pdf/manager_adm_pdf usam o mesmo motor ContasData do Lirba —
    # mesma regra de matching.
    "gk_pdf": gerar_achados_lirba,
    "manager_adm_pdf": gerar_achados_lirba,
    "convivium_pdf": gerar_achados_lirba,
    # SK Condomínios (Reserva Verde): sem registros de comprovante — só as regras gerais.
    "sk_condominios_pdf": lambda registros, dados_financeiros=None, **kw: [],
    # Consvicta (Gardens Living Club) não tem vínculo textual entre
    # despesa e comprovante (páginas de imagem sem "Parcela" referenciada
    # em nenhum outro lugar) — mesmas regras de consistência do DataDigitus.
    "consvicta_pdf": gerar_achados_datadigitus,
    # Lello XLS (na verdade HTML) também não tem comprovante escaneado
    # nem link anexado — mesmas regras de consistência do DataDigitus.
    "lello_xls": gerar_achados_datadigitus,
    # Alliz também não tem pareamento por código nem "conta" confiável
    # nas páginas de comprovante — mesmas regras de consistência.
    "alliz_pdf": gerar_achados_datadigitus,
    "auxiliadora_xls": gerar_achados_auxiliadora,
    "ucondo_pdf": gerar_achados_ucondo,
    "iello_pdf": gerar_achados_balancete_mensal,
    "lello_pdf": gerar_achados_balancete_mensal,
}
# Condomínios com conciliador ESPECÍFICO (ver conciliacao/condominios/) podem
# ter regras de matching próprias, mesmo compartilhando empresa_gestora com
# outros condomínios de formato diferente (ex.: Club Park Butantã é
# "lirba_pdf" no cadastro, mas o PDF é do sistema GCONT, não ContasData).
from conciliacao.condominios._planilha_refino import gerar_achados_planilha_refinado as _gerar_achados_planilha_refinado

def _gerar_achados_hub(registros, dados_financeiros=None, pasta_dados=None, mes_atual=None):
    """Hub Home Club: planilha .xls (regras do DataDigitus, como sempre) ou PDF com links do portal (comprovantes baixados -> regras das planilhas com link)."""
    if any(r.tipo_documento == "comprovante_anexado" for r in registros):
        return _gerar_achados_planilha_refinado(registros, dados_financeiros, pasta_dados=pasta_dados, mes_atual=mes_atual)
    return gerar_achados_datadigitus(registros, dados_financeiros, pasta_dados=pasta_dados, mes_atual=mes_atual)


def _gerar_achados_giardino(registros, dados_financeiros=None, pasta_dados=None, mes_atual=None):
    """Giardino D'Itália (Lello): prestação completa (listagens + comprovantes do banco, out/2026 em diante) -> mesma cadeia do Gardens
    (conteúdo do comprovante, NF, concessionária, atraso, duplicidade); Balancete resumido (só totais) -> consistência aritmética."""
    if any(r.tipo_documento in ("despesa_listada", "comprovante_anexado") for r in registros):
        return gerar_achados_lirba_e_datadigitus(registros, dados_financeiros, pasta_dados=pasta_dados, mes_atual=mes_atual)
    return gerar_achados_balancete_mensal(registros, dados_financeiros, pasta_dados=pasta_dados, mes_atual=mes_atual)


GERAR_ACHADOS_POR_CONDO = {
    "giardino_d_italia": _gerar_achados_giardino,
    "hub_home_club_tatuape": _gerar_achados_hub,
    # Gardens: comprovantes por OCR pareados por conteúdo + consistência da listagem (conciliacao/condominios/gardens_living_club.py)
    "gardens_living_club": gerar_achados_lirba_e_datadigitus,
    "club_park_butanta": gerar_achados_gcont_portal,
    # Mesmo formato GCONT/HSA do Club Park (comprovante em página de texto nativo,
    # "Parcela <código>") — ver conciliacao/condominios/{parque_saint_afonso,i_gloo_alphaville}.py.
    "parque_saint_afonso": gerar_achados_gcont_portal,
    # set/2026: Demonstrativo Analítico + comprovantes baixados dos links do portal da HSA (sem anexos cai no gcont comum)
    "i_gloo_alphaville": gerar_achados_gcont_portal,
    # Duo Interlagos (Villa Nova Assessoria): mesmo formato GCONT/HSA do I-Gloo (Demonstrativo Analítico por grupo de saldo + capas "Parcela <código>")
    "duo_interlagos": gerar_achados_gcont_portal,
    # Top Nine: capas GCONT + anexos lidos por OCR no formato Lirba (conciliacao/condominios/top_nine.py) -> matching Lirba padrão
    "plano_estacao_campo_limpo": gerar_achados_gcont,
    # Planilhas Habitacional/LFC: mesmo matching de gerar_achados_planilha_com_links + isenção de "IR S/ APLICAÇÃO"
    # (ver conciliacao/condominios/_planilha_refino.py). Baturité/Port Saint Tropez (PDF ContasData) ficam de fora.
    **{_cid: _gerar_achados_planilha_refinado for _cid in (
        "alvorada", "plano_cambuci", "cinque_terre_residenza", "cores", "elo_elo_duo", "go_barra_funda",
        "go_liberdade", "guaratambe", "living_for_consolacao", "onze_22", "sublime", "victoria")},
    # NYC (webware) não tem "Demonstrativo de Despesas" separado nem
    # total confiável pra checar soma — só duplicidade (a mesma função
    # do DataDigitus cobre isso, mesmo sem total_conta_declarado).
    "nyc": lambda registros, *a, **kw: (gerar_achados_lirba if any(r.tipo_documento == "comprovante_anexado" for r in registros)
                                        else gerar_achados_datadigitus)(registros, *a, **kw),   # Pasta Digital (com comprovantes) x impressão do Webware / resumo
    # Patrícia (Auxiliadora): planilha .xls / PDF sem comprovantes -> regras da Auxiliadora; PDF com links do portal de documentos (out/2026 em
    # diante, comprovantes baixados) -> matching Lirba, igual ao Upper Itaim (ver conciliacao/condominios/patricia.py)
    "patricia": lambda registros, *a, **kw: (gerar_achados_lirba if any(r.tipo_documento == "comprovante_anexado" for r in registros)
                                             else gerar_achados_auxiliadora)(registros, *a, **kw),
    # Villa Park Osasco (Lello): PDF resumido com links do portal de documentos (out/2026 em diante, comprovantes baixados) -> mesmo matching do
    # Elo; planilha .xls e PDF sem comprovantes baixados seguem como antes (listagem, DataDigitus). Ver conciliacao/condominios/residencial_villa_park_osasco.py
    "residencial_villa_park_osasco": lambda registros, *a, **kw: (
        _gerar_achados_planilha_refinado if any(getattr(r, "arquivo_evidencia_externa", None) for r in registros) else gerar_achados_datadigitus)(registros, *a, **kw),
    # Splendor Square (Lello, cadastrado como habitacional_xlsx): PDF resumido com links do portal de documentos (out/2026 em diante, comprovantes
    # baixados) -> mesmo matching do Elo/Villa Park; planilha .xls e Pasta Digital seguem como antes (ver conciliacao/condominios/splendor_square.py)
    "splendor_square": lambda registros, *a, **kw: (
        _gerar_achados_planilha_refinado if any(getattr(r, "arquivo_evidencia_externa", None) for r in registros) else gerar_achados_planilha_com_links)(registros, *a, **kw),
    # Baturité migrou de habitacional_xlsx (planilha) pra ContasData
    # (PDF) em 2026 — mesma regra de matching do Lirba.
    "baturite": gerar_achados_planilha_com_links,
    # Port Saint Tropez migrou de habitacional_xlsx (planilha) pra ContasData
    # (PDF) em algum mês até março/2026 — mesmo padrão do Baturité.
    "port_saint_tropez": gerar_achados_planilha_com_links,
    # Palm Beach é "lirba_pdf" no cadastro, mas o PDF real é do sistema
    # HABITAT/GROUP condomínios — inteiramente renderizado como imagem, sem
    # código pra parear despesa x comprovante (ver
    # conciliacao/condominios/palm_beach.py).
    "palm_beach": gerar_achados_palm_beach,
}


def obter_funcao_matching(condo: dict):
    return GERAR_ACHADOS_POR_CONDO.get(
        condo["id"], GERAR_ACHADOS_POR_EMPRESA.get(condo["empresa_gestora"], gerar_achados)
    )


# ── Rodada 1 de verificações abrangentes ────────────────────────────────────
# (ver plano em C:\Users\MF PRINTER\.claude\plans\humming-swimming-hellman.md)
# Cobre Addomus, GCONT (Club Park Butantã) e toda a família Lirba/ContasData
# de ponta a ponta (conteúdo do comprovante via OCR + atraso de pagamento).
# Os demais formatos ficam "não aplicável" nesta rodada — mas de forma
# EXPLÍCITA no relatório (ver seção "Verificações realizadas" no template),
# nunca omitida em silêncio, até serem investigados e validados
# individualmente numa rodada seguinte, formato por formato.
_TEXTO_ATRASO_UMA_DATA = (
    "não aplicável nesta rodada — este formato registra só uma data por lançamento, "
    "sem confirmação independente da data efetiva de pagamento."
)
_TEXTO_CONTEUDO_NAO_ESTENDIDO = (
    "não aplicável nesta rodada — verificação automática de conteúdo ainda não "
    "implementada/validada para este formato."
)
_TEXTO_BALANCETE_MENSAL = (
    "não aplicável — este formato só tem totais agregados por categoria/conta, "
    "sem lançamentos nem comprovantes individuais para conferir."
)
_TEXTO_NF_NAO_ESTENDIDO = (
    "não aplicável nesta rodada — depende do conteúdo do comprovante já estar sendo lido "
    "(ver linha \"Conteúdo do comprovante\" acima), ainda não validado para este formato."
)

VERIFICACOES_POR_EMPRESA = {
    "addomus_pdf": {
        "conteudo_comprovante": (True, "extraído diretamente do texto do comprovante (PDF pesquisável) "
                                        "e cruzado com o valor da despesa correspondente."),
        "atraso_pagamento": (True, "comparado vencimento x data efetiva de pagamento de cada comprovante."),
        "nota_fiscal_ausente": (True, "quando a própria listagem cita um nº de Nota Fiscal, confere se o "
                                      "comprovante anexado também traz a Nota Fiscal (não só a confirmação bancária)."),
    },
}
for _e in ("lirba_pdf", "gk_pdf", "manager_adm_pdf", "convivium_pdf", "habitacional_xlsx", "lfc_xlsx", "ucondo_pdf"):   # planilha: anexos baixados do Webware e lidos
    VERIFICACOES_POR_EMPRESA[_e] = {
        "conteudo_comprovante": (True, "extraído por OCR quando o comprovante é uma imagem digitalizada; "
                                        "marcado como \"conteúdo não verificável\" quando o OCR não confirma o valor."),
        "atraso_pagamento": (True, "comparado vencimento x \"Pago em\" extraídos por OCR do comprovante, "
                                    "quando os dois são confirmados."),
        "nota_fiscal_ausente": (True, "quando a própria listagem cita um nº de Nota Fiscal, confere se o "
                                      "comprovante anexado também traz a Nota Fiscal (não só a confirmação bancária)."),
    }
for _e in ("datadigitus_pdf", "consvicta_pdf",
           "lello_xls", "alliz_pdf", "auxiliadora_xls"):
    VERIFICACOES_POR_EMPRESA[_e] = {
        "conteudo_comprovante": (False, _TEXTO_CONTEUDO_NAO_ESTENDIDO),
        "atraso_pagamento": (False, _TEXTO_ATRASO_UMA_DATA),
        "nota_fiscal_ausente": (False, _TEXTO_NF_NAO_ESTENDIDO),
    }
for _e in ("iello_pdf", "lello_pdf"):
    VERIFICACOES_POR_EMPRESA[_e] = {
        "conteudo_comprovante": (False, _TEXTO_BALANCETE_MENSAL),
        "atraso_pagamento": (False, _TEXTO_BALANCETE_MENSAL),
        "nota_fiscal_ausente": (False, _TEXTO_BALANCETE_MENSAL),
    }

VERIFICACOES_POR_CONDO = {
    # Giardino: prestação completa (out/2026 em diante); nos meses só com o Balancete resumido o relatório traz o aviso de escopo
    "giardino_d_italia": VERIFICACOES_POR_EMPRESA["lirba_pdf"],
    "club_park_butanta": {
        "conteudo_comprovante": (True, "extraído diretamente do texto de cada página de comprovante (GCONT) "
                                        "e cruzado com o total declarado no Livro Caixa."),
        "atraso_pagamento": (True, "comparado vencimento x liquidação extraídos da própria página do comprovante."),
        "nota_fiscal_ausente": (True, "quando a própria listagem cita um nº de Nota Fiscal, confere se o "
                                      "comprovante anexado também traz a Nota Fiscal (não só a confirmação bancária)."),
    },
    "nyc": {
        "conteudo_comprovante": (False, _TEXTO_CONTEUDO_NAO_ESTENDIDO),
        "atraso_pagamento": (False, _TEXTO_ATRASO_UMA_DATA),
        "nota_fiscal_ausente": (False, _TEXTO_NF_NAO_ESTENDIDO),
    },
    # Baturité migrou pra ContasData (PDF) em 2026 — mesmo perfil do Lirba,
    # mesmo o cadastro em condominios.json ainda dizendo "habitacional_xlsx".
    "baturite": VERIFICACOES_POR_EMPRESA["lirba_pdf"],
    # Palm Beach (HABITAT/GROUP) — PDF inteiramente imagem, sem código pra
    # parear despesa x comprovante; "conteúdo" é confirmado por tipo de
    # documento (ver conciliacao/condominios/palm_beach.py), não por
    # pareamento com uma despesa específica.
    "palm_beach": {
        "conteudo_comprovante": (True, "cada documento da pasta \"Outros documentos\" é classificado por tipo via OCR "
                                        "e, quando aplicável, tem o valor de transação extraído — sem código pra parear "
                                        "com uma despesa específica (formato de origem não fornece esse vínculo)."),
        "atraso_pagamento": (False, "não aplicável — os documentos de pagamento deste formato não trazem data de "
                                     "vencimento separada da data de pagamento."),
        "nota_fiscal_ausente": (False, "não aplicável — sem vínculo despesa-a-despesa neste formato "
                                       "(ver \"Atraso de pagamento\" acima), não dá pra saber qual NF citar."),
    },
}


def _montar_verificacoes(condo: dict, funcao_matching) -> list[dict]:
    """Monta a seção "Verificações realizadas neste relatório" — sempre as 3
    checagens, sempre dizendo se rodaram ou por que não, nunca omitindo."""
    perfil = VERIFICACOES_POR_CONDO.get(condo["id"]) or VERIFICACOES_POR_EMPRESA.get(
        condo["empresa_gestora"],
        {"conteudo_comprovante": (False, _TEXTO_CONTEUDO_NAO_ESTENDIDO),
         "atraso_pagamento": (False, _TEXTO_ATRASO_UMA_DATA),
         "nota_fiscal_ausente": (False, _TEXTO_NF_NAO_ESTENDIDO)},
    )
    subconta_aplicavel = funcao_matching is not gerar_achados_balancete_mensal
    subconta_texto = (
        "categorias comparadas contra o histórico dos últimos meses já processados deste condomínio "
        "(quando ainda não há histórico suficiente, a checagem é pulada só para os meses sem base de comparação)."
        if subconta_aplicavel else _TEXTO_BALANCETE_MENSAL
    )
    aplicavel_conteudo, texto_conteudo = perfil["conteudo_comprovante"]
    aplicavel_atraso, texto_atraso = perfil["atraso_pagamento"]
    aplicavel_nf, texto_nf = perfil.get("nota_fiscal_ausente", (False, _TEXTO_NF_NAO_ESTENDIDO))
    return [
        {"nome": "Conteúdo do comprovante (valor, data, fornecedor)", "aplicavel": aplicavel_conteudo, "texto": texto_conteudo},
        {"nome": "Atraso de pagamento", "aplicavel": aplicavel_atraso, "texto": texto_atraso},
        {"nome": "Categoria/subconta atípica", "aplicavel": subconta_aplicavel, "texto": subconta_texto},
        {"nome": "Nota Fiscal anexada (quando a listagem cita uma)", "aplicavel": aplicavel_nf, "texto": texto_nf},
    ]


def _carregar_condominio(condo_id: str) -> dict:
    with open(CONDOMINIOS_JSON, "r", encoding="utf-8") as f:
        data = json.load(f)
    for c in data["condominios"]:
        if c["id"] == condo_id:
            # cadastro compartilhado (somente leitura) + config PRÓPRIA da Validação
            return config_validacao.aplicar(c)
    # condomínio só da Validação (sem dashboard): cadastro mínimo em config/validacao_balancetes.json
    proprio = config_validacao.cadastro_proprio(condo_id)
    if proprio:
        return config_validacao.aplicar({"id": condo_id, **proprio})
    raise ValueError(f"Condomínio '{condo_id}' não encontrado em {CONDOMINIOS_JSON}")


def _mes_titulo(mes: str) -> str:
    dt = datetime.strptime(mes, "%Y-%m")
    return f"{MESES_FULL[dt.month]} / {dt.year}"


def _ultimo_dia_mes(mes: str) -> str:
    import calendar
    dt = datetime.strptime(mes, "%Y-%m")
    ultimo = calendar.monthrange(dt.year, dt.month)[1]
    return f"{ultimo:02d}/{dt.month:02d}/{dt.year}"


# Caracteres inválidos em nome de arquivo no Windows — nome de condomínio
# nunca deveria ter nenhum deles, mas filtra por segurança.
_CARACTERES_INVALIDOS_ARQUIVO = str.maketrans("", "", '\\/:*?"<>|')


def _nome_arquivo_relatorio(condo: dict, mes: str) -> str:
    """
    "Validação Balancete - <Nome do Condomínio> MM.AAAA.pdf" — padrão de nome
    de arquivo pedido pelo usuário pro relatório entregue (a barra de
    "MM/AAAA" vira ponto, já que "/" não é permitido em nome de arquivo).
    """
    ano, mes_num = mes.split("-")
    nome = condo["nome"].translate(_CARACTERES_INVALIDOS_ARQUIVO)
    return f"Validação Balancete - {nome} {mes_num}.{ano}.pdf"


_EMPRESAS_SO_PLANILHA = {"habitacional_xlsx", "lfc_xlsx"}
_CONDOS_PLANILHA_E_PDF = {"onze_22", "cores", "elo_elo_duo", "go_liberdade"}     # recebem planilha (.xlsx) ou "Pasta Digital" em PDF (ver conciliacao/condominios/onze_22.py)


def _conferir_identidade_do_arquivo(condo: dict, arquivo: Path) -> None:
    """Barra o arquivo que é de OUTRO condomínio (salvo na pasta errada): sem isso o relatório sairia com o título deste condomínio e os
    números do outro (caso real: balancete do Club Park na pasta do Parque Saint Afonso)."""
    from conciliacao import identidade_arquivo
    try:
        todos = json.load(open(ROOT / "config" / "condominios.json", encoding="utf-8"))["condominios"]
    except Exception:
        return
    ok, msg = identidade_arquivo.conferir(arquivo, condo, todos)
    if not ok:
        raise ValueError(msg)
    if msg:
        print(f"[AVISO] {msg}")


def etapa_extrair(condo: dict, mes: str, arquivo: Path) -> Path:
    from conciliacao import _condo_conciliadores
    if (condo.get("empresa_gestora") in _EMPRESAS_SO_PLANILHA and condo["id"] not in _condo_conciliadores()
            and arquivo.suffix.lower() not in (".xlsx", ".xlsm")):
        raise ValueError(
            f"{condo['nome']} entrega a prestação de contas em planilha Excel (.xlsx), mas o arquivo enviado é "
            f"\"{arquivo.name}\" ({arquivo.suffix or 'sem extensão'}). Envie a planilha do mês (ex.: prestacao_contas_"
            f"{int(mes[5:7])}_{mes[:4]}.xlsx), não o PDF.")
    _conferir_identidade_do_arquivo(condo, arquivo)
    base_dir = storage.condo_mes_dir(condo["pasta_dados"], mes)
    version_dir = storage.new_version_dir(base_dir)
    storage.write_status(version_dir, "extrair")

    entrada = storage.copy_input_file(version_dir, arquivo, arquivo.name)
    if condo.get("ocr_pdf_sem_texto") and entrada.suffix.lower() == ".pdf" and _pdf_sem_texto(entrada):
        # PDF sem camada de texto (tabela desenhada como vetor/imagem): a cópia de trabalho (version_dir/input, que o leitor, as regras e os prints
        # usam) ganha uma camada de texto lida por OCR; o arquivo original na pasta do projeto não é alterado
        from conciliacao.regras_gerais.extratores._ocr_posicional import escrever_pdf_pesquisavel

        tmp = entrada.with_name(entrada.stem + "__ocr.pdf")
        if escrever_pdf_pesquisavel(entrada, tmp, max_paginas=condo.get("ocr_pdf_sem_texto_paginas")):
            tmp.replace(entrada)
            (version_dir / "ocr_pdf_sem_texto.flag").write_text("1", encoding="utf-8")     # o render usa para mostrar o aviso de PDF escaneado
            print("[AVISO] o PDF enviado não tem camada de texto: lido por OCR (os números são conferidos pelas somas do próprio balancete).")
        else:
            print("[AVISO] o PDF enviado não tem camada de texto e o OCR não está disponível/não leu nada.")
    aviso_periodo = checagens_leitura.verificar_periodo(entrada, mes)
    if aviso_periodo:
        print(f"[AVISO] {aviso_periodo}")
    # Se o arquivo do mês já está na pasta do condomínio no OneDrive (ver
    # conciliacao/pasta_prestacao.py — o fluxo salva lá antes de validar), a
    # origem aponta pra ele. Nada é copiado pra pasta; se o arquivo não estiver
    # lá, avisa e a origem fica sendo o arquivo recebido, como sempre foi.
    na_pasta = pasta_prestacao.localizar_do_mes(condo, mes, arquivo)
    storage.write_origem(version_dir, na_pasta or arquivo)

    conciliador = get_conciliador(condo["empresa_gestora"], condo)
    # Condomínios Lello (Hub, Splendor, Villa Park) mandam planilha (.xls) E, às vezes, o "Demonstrativo de
    # Contas" em PDF (estilo ContasData, só demonstrativos): o PDF é lido pelo conciliador de listagem.
    lello_em_pdf = condo["empresa_gestora"] == "lello_xls" and entrada.suffix.lower() == ".pdf"
    if lello_em_pdf and type(conciliador).__module__ == "conciliacao.lello_xls":
        # (condomínio Lello com conciliador próprio em conciliacao/condominios/, ex.: Villa Park Osasco, decide sozinho como ler o PDF)
        from conciliacao.lirba_pdf import ConciliadorLirbaPDF
        conciliador = ConciliadorLirbaPDF(condo)
    registros: list[RegistroComprovante] = conciliador.extrair_comprovantes(entrada)
    storage.write_dataclass_list(version_dir / "registros_comprovantes.json", registros)

    dados_financeiros = None
    # A regra de divergência por categoria (regra 6 de gerar_achados / regra 3 de
    # gerar_achados_lirba) exige que os nomes de categoria da extração batam
    # com os do adapter de demonstrativo já existente. Confirmado para Addomus;
    # para Lirba, o agrupamento do adapter (adapters/lirba_pdf.py) não bate 1:1
    # com o cat_map de condominios.json aplicado aqui (ex.: adapter mantém
    # "Materiais de Consumo" e "Material de Expediente" separados, cat_map
    # funde os dois em "Materiais") — pular a regra até isso ser revisado, pra
    # não gerar falsa divergência.
    EMPRESAS_COM_CHECAGEM_CATEGORIA = {"addomus_pdf"}
    if condo["empresa_gestora"] in EMPRESAS_COM_CHECAGEM_CATEGORIA:
        try:
            adapter = get_adapter(condo["empresa_gestora"], condo)
            dados_financeiros = adapter.ler_pdf(entrada, mes)
        except Exception as exc:
            print(f"[AVISO] não foi possível ler o demonstrativo consolidado ({exc}); "
                  f"pulando a regra de divergência por categoria.")

    # Qual função de matching usar (ver GERAR_ACHADOS_POR_EMPRESA/_POR_CONDO,
    # definidos em nível de módulo — etapa_render também precisa saber isso
    # pra montar a seção "Verificações realizadas neste relatório").
    funcao_matching = obter_funcao_matching(condo)
    if condo["id"] in _CONDOS_PLANILHA_E_PDF and entrada.suffix.lower() == ".pdf":
        funcao_matching = gerar_achados_planilha_com_links      # PDF ContasData: mesmo matching de Baturité/Port Saint Tropez
    if lello_em_pdf:
        # listagem sem comprovantes: duplicidade e soma x total (como DataDigitus), sem o alerta antigo de
        # "categoria nunca vista" — a regra de subcontas das regras gerais já cobre isso, com mais critério.
        _matching_listagem = funcao_matching

        def funcao_matching(registros, dados_financeiros=None, **kw):
            return [a for a in _matching_listagem(registros, dados_financeiros, **kw)
                    if a.regra_aplicada != "categoria_nao_vista_no_historico_recente"]
    achados: list[Achado] = funcao_matching(
        registros, dados_financeiros, pasta_dados=condo["pasta_dados"], mes_atual=mes
    )
    # Regras gerais (receita negativa, rendimento entre contas, pagamento sem
    # identificação, duas parcelas no mês, subcontas): leem o arquivo do mês e o do
    # mês anterior direto da pasta do projeto (ver conciliacao/regras_gerais).
    pasta_busca_regras = pasta_prestacao.pasta_do_condominio(condo) or arquivo.parent
    achados_regras, status_regras, avisos_regras = regras_gerais_pipeline.executar(
        condo, mes, entrada, pasta_busca_regras)
    achados.extend(achados_regras)
    if (condo.get("regras") or {}).get("extrato_bancario") is not None:
        from conciliacao.matching import conferir_extrato_bancario
        achados = conferir_extrato_bancario(achados, registros, arquivo)
    if (condo.get("regras") or {}).get("consolidar_documento_original") is not None:
        from conciliacao.matching import consolidar_documentos_originais
        achados = consolidar_documentos_originais(achados, registros)
    if (condo.get("regras") or {}).get("apropriacao") is not None:
        from conciliacao.matching import reclassificar_apropriacoes
        achados = reclassificar_apropriacoes(achados, registros)
    cfg_guia = (condo.get("regras") or {}).get("guia_consolidada")
    if cfg_guia is None and condo.get("empresa_gestora") in ("habitacional_xlsx", "lfc_xlsx"):
        cfg_guia = {"por_numero": True}      # planilha: anexos lidos do Webware; DARF/GPS pagos de uma vez cobrem várias retenções
    if cfg_guia is not None:
        from conciliacao.matching import reclassificar_guias_consolidadas
        achados = reclassificar_guias_consolidadas(achados, registros)
        if cfg_guia.get("por_numero"):
            from conciliacao.matching import reclassificar_guias_por_numero
            achados = reclassificar_guias_por_numero(achados, registros)
    if (condo.get("regras") or {}).get("texto_valor_repetido"):
        # Condomínios que pedem: divergência cujo valor aparece em 2+ campos do próprio comprovante é divergência real, não erro de OCR.
        _por_chave = {chave_registro(r): r for r in registros}
        for a in achados:
            if a.tipo == "divergencia_valor" and "ocr" in a.regra_aplicada and a.valor_encontrado and a.registros_relacionados:
                comp = _por_chave.get(a.registros_relacionados[0])
                lido = f"{a.valor_encontrado:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                if comp is not None and (comp.texto_bruto or "").count(lido) >= 2:
                    a.detalhes["valor_repetido_no_comprovante"] = True
    if registros and not any(r.tipo_documento == "comprovante_anexado" for r in registros):
        # Upload parcial (só o Demonstrativo): sem comprovantes não há conferência de comprovantes — não é "nenhuma divergência".
        print("[AVISO] o arquivo enviado não traz os comprovantes de pagamento (só o Demonstrativo): a conferência de "
              "comprovantes NÃO foi feita neste relatório. Envie o arquivo completo (com os comprovantes) para conferi-los.")
    elif not registros:
        print("[AVISO] nenhum lançamento/comprovante foi reconhecido neste arquivo para a conferência de comprovantes — "
              "só as regras gerais (receita negativa, rendimento, subcontas...) foram aplicadas.")
    achados.sort(key=lambda a: 0 if a.tipo == "previsto_realizado_inconsistente" else 1)   # divergência do Previsto x Realizado abre a lista
    for aviso in avisos_regras:
        print(f"[AVISO] {aviso}")
    for chave_regra, st in status_regras.items():
        if not st["aplicada"]:
            print(f"[AVISO] regra não verificada neste arquivo — {regras_gerais_pipeline.REGRAS_NOMES.get(chave_regra, chave_regra)}: {st['motivo']}")
    with open(version_dir / "regras_gerais.json", "w", encoding="utf-8") as f:
        json.dump({"status": status_regras, "avisos": avisos_regras}, f, ensure_ascii=False, indent=2)
    # Nada foi lido E nenhuma regra pôde ser aplicada: o arquivo não foi reconhecido. Dizer "nenhum achado" aqui seria
    # afirmar que o balancete está correto sem ter verificado nada — falha ruidosa (a tela do Admin mostra o erro).
    if (not registros and funcao_matching is not gerar_achados_balancete_mensal
            and not any(st["aplicada"] for st in status_regras.values())):
        motivos = sorted({st["motivo"] for st in status_regras.values() if st.get("motivo")})
        raise ValueError(
            f"O arquivo enviado ({arquivo.name}) NÃO foi reconhecido e nenhuma verificação foi feita — isto não significa "
            f"que o balancete está correto. Motivo: {'; '.join(motivos) or 'formato não suportado'}. "
            f"Envie o arquivo no formato usual deste condomínio ou avise o suporte para incluir este layout.")

    storage.write_dataclass_list(version_dir / "achados_brutos.json", achados)

    storage.write_status(version_dir, "extrair", concluido=True)
    print(f"[OK] {len(registros)} registros extraídos, {len(achados)} achados gerados.")
    print(f"[OK] Versão criada: {version_dir}")
    return version_dir


def _aplicar_conferencia_visual(base_dir: Path, mes: str, achados: list, esqueleto: list) -> int:
    """Quando o sistema NÃO consegue confirmar um valor lendo o anexo (OCR falhou, página girada, tabela que o leitor não entende), a leitura é
    feita OLHANDO a imagem do anexo e registrada em data/<condomínio>/conferencias_visuais/<AAAA-MM>.json:
        [{"codigo": "0132", "valor_listagem": 270.90, "resumo": "...", "documento": "págs. 474 do PDF", "como": "o que a imagem mostra"}]
    O registro só vale para o MESMO lançamento (código) com o MESMO valor listado — se a listagem mudar, a conferência deixa de se aplicar e o
    apontamento volta. Vale só para achados "conteúdo não verificável"/"valor diverge"; o achado vira verificado e o texto diz que foi visual."""
    arq = base_dir.parent.parent / "conferencias_visuais" / f"{mes}.json"
    if not arq.exists():          # cópia versionada (config/conferencias_visuais/<condomínio>/<mês>.json): data/ não vai para o Git
        arq = ROOT / "config" / "conferencias_visuais" / base_dir.parent.parent.name / f"{mes}.json"
    if not arq.exists():
        return 0
    confs = json.load(open(arq, encoding="utf-8"))
    por_id = {a.id: a for a in achados}
    agora = datetime.now(timezone.utc).isoformat()
    n = 0
    reais_aplicadas: set = set()          # conferência com "divergencia_real" vale para UM item só (o pendente, não o "verificado" do mesmo lançamento)
    ordem = sorted(esqueleto, key=lambda it: getattr(por_id.get(it["achado_id"]), "tipo", "") == "ok_verificado")
    for item in ordem:
        a = por_id.get(item["achado_id"])
        if a is None or a.valor_esperado is None:
            continue
        for c in confs:
            if c.get("divergencia_real") and id(c) in reais_aplicadas:
                continue
            # "divergencia_real" também vale para itens já classificados (ex.: texto de cartão de crédito que não descreve a situação real)
            if a.tipo not in ("conteudo_nao_verificavel", "divergencia_valor", "nota_fiscal_ausente") and not (c.get("divergencia_real") and a.tipo in ("ok_verificado", "sem_comprovante", "conta_concessionaria_nao_anexada")):
                continue
            if any(f"cod{c['codigo']}" in k for k in a.registros_relacionados) and abs(a.valor_esperado - c["valor_listagem"]) <= 0.005:
                if c.get("divergencia_real"):
                    reais_aplicadas.add(id(c))
                    # a imagem foi lida e a divergência é REAL (o comprovante é legível): tira o aviso de "possível erro de OCR", mantém a
                    # gravidade e a pergunta à administradora (pode vir reescrita em "pergunta")
                    item.update(
                        titulo=c["resumo"], paragrafo=c["como"], revisado_por="humano:conferencia_visual", revisado_em=agora, confianca_ia=1.0,
                        **({"o_que_verificar": c["pergunta"]} if c.get("pergunta") else {}),
                        **({"severidade_final": c["severidade"],
                            "motivo_divergencia_da_sugestao": f"Conferência visual do anexo ({c.get('documento', '')}): o valor fecha, o ponto é outro (ver o texto do item)."}
                           if c.get("severidade") else {}))
                    if item.get("severidade_final") == "informativo":
                        # o achado automático estava como "verificado", mas a conferência visual achou uma pendência real: o item volta a aparecer
                        item.update(severidade_final="atencao", motivo_divergencia_da_sugestao=(
                            f"Conferência visual do anexo ({c.get('documento', '')}) encontrou uma divergência que a leitura automática não apontou."))
                    n += 1
                    break
                item.update(
                    titulo=f"Conferido visualmente no anexo — {c['resumo']}",
                    paragrafo=c["como"], o_que_verificar="Nenhuma ação necessária.", severidade_final="informativo",
                    revisado_por="humano:conferencia_visual", revisado_em=agora, confianca_ia=1.0,
                    motivo_divergencia_da_sugestao=f"Valor conferido visualmente na imagem do anexo ({c['documento']}).")
                n += 1
                break
    return n


# Só estes tipos podem ser dispensados pelo responsável — nunca saldo, soma, comprovante/NF. Receita negativa só por decisão EXPLÍCITA do dono,
# registrada com o valor exato (config/dispensas_validacao); despesa negativa e os demais ficam sempre no relatório.
_TIPOS_DISPENSAVEIS = {"observacao_gestor", "subconta_atipica", "lancamento_em_outra_subconta", "parcelas_mesmo_mes", "receita_negativa",
                       "saldo_negativo_persistente", "rendimento_desproporcional", "inadimplencia_arrecadacao", "variacao_categoria",
                       "movimento_entre_contas", "continuidade_saldo", "sem_comprovante", "nota_fiscal_ausente", "holerite_nao_anexado", "despesa_negativa", "atraso_pagamento", "duplicidade"}
# achados de tipo genérico (ex.: divergencia_valor) só podem ser dispensados por REGRA específica, informada no JSON em "regra"
_REGRAS_DISPENSAVEIS = {"demonstrativo_de_despesas_repetido_no_arquivo", "valor_ocr_comprovante_diverge_valor_listagem",
                        "pagina_comprovante_existe_mas_ocr_nao_confirmou_valor", "anexo_em_imagem_presente_valor_nao_confirmado_por_ocr",
                        "codigo_tem_comprovante_com_valor_confirmado_por_ocr",
                        "concessionaria_sem_a_conta_anexada_so_comprovante_de_pagamento"}     # só retira item pendente (o ok_verificado informativo é ignorado) e só com valor+regra no JSON do condomínio/mês


_FRASE_PEDE_FATURA = " Podem enviar a conta (fatura) do mês?"


def _pergunta_sem_fatura_ja_anexada(achados: list, registros: list, esqueleto: list) -> int:
    """A observação de gestor "concessionária acima da mediana" termina pedindo a conta (fatura) do mês. Quando TODOS os lançamentos citados têm
    anexo e nenhum achado diz que a fatura não foi anexada (conta_concessionaria_nao_anexada), o pedido está errado — a fatura já está no arquivo —
    e a frase sai da pergunta (a justificativa do aumento continua sendo perguntada)."""
    sem_fatura = {k for a in achados if a.tipo == "conta_concessionaria_nao_anexada" for k in a.registros_relacionados}
    sem_fatura_codigos = {re.sub(r"^.*_cod", "", k) for k in sem_fatura}
    despesas = [r for r in registros if r.tipo_documento in ("despesa_listada", "despesa_com_comprovante")]
    com_anexo = {r.codigo for r in registros if r.tipo_documento == "comprovante_anexado"} | {r.codigo for r in registros if r.tipo_documento == "despesa_com_comprovante"}
    por_id = {a.id: a for a in achados}
    n = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        if a is None or a.tipo != "observacao_gestor" or (a.detalhes or {}).get("verificacao") != "valor_atipico":
            continue
        if _FRASE_PEDE_FATURA not in (item.get("o_que_verificar") or ""):
            continue
        codigos = []
        for l in (a.detalhes or {}).get("lancamentos", []):
            c = next((r.codigo for r in despesas if abs(abs(r.valor) - abs(l.get("valor") or 0.0)) <= 0.01 and r.pagina == l.get("pagina")), None)                 or next((r.codigo for r in despesas if abs(abs(r.valor) - abs(l.get("valor") or 0.0)) <= 0.01), None)
            codigos.append(c)
        if codigos and all(c is not None and c in com_anexo and c not in sem_fatura_codigos for c in codigos):
            item["o_que_verificar"] = item["o_que_verificar"].replace(_FRASE_PEDE_FATURA, "")
            n += 1
    return n


_FRASE_PEDE_NF = " e onde está a nota fiscal?"


def _codigo_do_lancamento(registros: list, l: dict):
    """Código (4 dígitos) da despesa listada que corresponde a um lançamento citado numa observação de gestor (mesmo valor e página)."""
    despesas = [r for r in registros if r.tipo_documento in ("despesa_listada", "despesa_com_comprovante")]
    return (next((r.codigo for r in despesas if abs(abs(r.valor) - abs(l.get("valor") or 0.0)) <= 0.01 and r.pagina == l.get("pagina")), None)
            or next((r.codigo for r in despesas if abs(abs(r.valor) - abs(l.get("valor") or 0.0)) <= 0.01), None))


def _pergunta_nf_ja_anexada(achados: list, registros: list, esqueleto: list) -> int:
    """"Fornecedor novo" pergunta "...e onde está a nota fiscal?". Quando TODOS os lançamentos citados têm anexo e nenhum achado diz que a nota fiscal
    não foi anexada (nota_fiscal_ausente) nem que falta o comprovante, a nota está no pacote de documentos: o pedido sai da pergunta."""
    sem_nf = {re.sub(r"^.*_cod", "", k) for a in achados if a.tipo in ("nota_fiscal_ausente", "sem_comprovante") for k in a.registros_relacionados}
    com_anexo = {r.codigo for r in registros if r.tipo_documento in ("comprovante_anexado", "despesa_com_comprovante")}
    por_id = {a.id: a for a in achados}
    n = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        if a is None or a.tipo != "observacao_gestor" or (a.detalhes or {}).get("verificacao") != "fornecedor_novo":
            continue
        if _FRASE_PEDE_NF not in (item.get("o_que_verificar") or ""):
            continue
        codigos = [_codigo_do_lancamento(registros, l) for l in (a.detalhes or {}).get("lancamentos", [])]
        if codigos and all(c is not None and c in com_anexo and c not in sem_nf for c in codigos):
            item["o_que_verificar"] = item["o_que_verificar"].replace(_FRASE_PEDE_NF, "?")
            n += 1
    return n


def _eh_fundo_de_reserva(nome) -> bool:
    n = re.sub(r"[^A-Z]", "", (nome or "").upper().replace("Ç", "C").replace("Ã", "A"))
    return "FUNDODERESERVA" in n or "FUNDORESERVA" in n or "FRESERVA" in n


def _pergunta_subconta_sem_categoria(condo: dict, achados: list, esqueleto: list) -> int:
    """Subconta NOVA que não está em nenhuma das categorias de despesa do balancete (cat_map do condomínio): aparece na tabela "Despesas por
    Categoria" com o próprio nome. A pergunta passa a pedir a categoria correta (decisão do dono, 29/10/2026 — só para quem liga
    `regras.subcontas.perguntar_sem_categoria`)."""
    import unicodedata

    if not (((condo.get("regras") or {}).get("subcontas") or {}).get("perguntar_sem_categoria")):
        return 0
    mapa = (condo.get("parser_config") or {}).get("cat_map") or {}
    if not mapa:
        return 0

    def n(t):
        return re.sub(r"\s+", " ", "".join(c for c in unicodedata.normalize("NFD", str(t or "")) if unicodedata.category(c) != "Mn")).upper().strip()

    conhecidas = {n(k) for k in mapa} | {n(v) for v in mapa.values()}
    categorias = sorted({v for v in mapa.values()})
    por_id = {a.id: a for a in achados}
    feitos = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        if a is None or a.tipo != "subconta_atipica" or (a.detalhes or {}).get("reorganizacao") or item.get("severidade_final") == "informativo":
            continue
        cat = (a.detalhes or {}).get("categoria") or a.linha_demonstrativo
        if not cat or n(cat) in conhecidas:
            continue
        item["paragrafo"] = (item.get("paragrafo") or "").rstrip() + (
            f" Essa subconta não está classificada em nenhuma das categorias de despesa do balancete ({', '.join(categorias)}): aparece na tabela "
            f"\"Despesas por Categoria\" com o próprio nome.")
        item["o_que_verificar"] = (f"A subconta \"{cat}\" está sem categoria: em qual categoria de despesa do balancete ela deve ser classificada? "
                                   f"Os lançamentos nela estão corretos e por que a subconta foi criada?")
        feitos += 1
    return feitos


def _pergunta_fundo_de_reserva(achados: list, registros: list, esqueleto: list) -> int:
    """Despesa que sai do FUNDO DE RESERVA sempre leva a pergunta de aprovação (assembleia/previsão orçamentária) — em qualquer item que a cite,
    não só na observação própria de "paga direto do fundo" (decisão do dono, 28/10/2026)."""
    por_codigo = {r.codigo: r for r in registros if r.tipo_documento in ("despesa_listada", "despesa_com_comprovante")}
    por_id = {a.id: a for a in achados}
    n = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        if a is None or item.get("severidade_final") == "informativo":
            continue
        pergunta = item.get("o_que_verificar") or ""
        if not pergunta.strip() or "assembleia" in pergunta.lower() or a.tipo in ("saldo_negativo_persistente", "rendimento_desproporcional", "continuidade_saldo",
                                                                               "movimento_entre_contas", "inadimplencia_arrecadacao", "despesa_negativa", "receita_negativa"):
            continue
        fundo = 0
        if a.tipo == "observacao_gestor" or a.tipo == "subconta_atipica" or a.tipo == "lancamento_em_outra_subconta":
            ls = (a.detalhes or {}).get("lancamentos", []) or []
            fundo = sum(1 for l in ls if _eh_fundo_de_reserva(l.get("conta")))
        else:
            for k in a.registros_relacionados:
                r = por_codigo.get(re.sub(r"^.*_cod", "", k))
                if r is not None and r.tipo_documento == "despesa_listada" and (_eh_fundo_de_reserva(r.categoria_demonstrativo) or _eh_fundo_de_reserva(r.conta)):
                    fundo += 1
            if not fundo and _eh_fundo_de_reserva(a.linha_demonstrativo) and a.tipo in ("sem_comprovante", "nota_fiscal_ausente", "divergencia_valor", "conteudo_nao_verificavel", "atraso_pagamento"):
                fundo = 1
        if fundo:
            plural = fundo > 1
            item["o_que_verificar"] = pergunta.rstrip() + (" Essas despesas saíram do Fundo de Reserva: houve aprovação em assembleia/previsão orçamentária?" if plural
                                                          else " Essa despesa saiu do Fundo de Reserva: houve aprovação em assembleia/previsão orçamentária?")
            n += 1
    return n


# (nota fiscal sem anexar também entra — decisão do dono, 28/10/2026: "se estiver sem nota fiscal tem que aparecer")
_TIPOS_FALTA_DE_COMPROVANTE = {"sem_comprovante", "divergencia_valor", "conteudo_nao_verificavel", "conta_concessionaria_nao_anexada", "nota_fiscal_ausente", "holerite_nao_anexado"}


def _aplicar_escopo_so_comprovantes(condo: dict, mes: str, achados: list, esqueleto: list) -> int:
    """TRABALHO ESPECÍFICO, NÃO É O PADRÃO (pedido do dono, 28/10/2026 — Port Saint Tropez, 12 meses): o relatório aponta SÓ falta/erro de comprovante
    (sem comprovante, comprovante de outro condomínio/valor diferente/não confirmado, comprovante indisponível de concessionária). Só vale para os
    meses listados em `escopo_so_comprovantes.meses` do condomínio (config/validacao_balancetes.json); fora deles o relatório segue completo.
    Os demais itens saem do PDF como as dispensas: o motor continua validando e o achado fica gravado (revisado_por = humano:dispensa)."""
    cfg = condo.get("escopo_so_comprovantes") or {}
    if mes not in (cfg.get("meses") or []):
        return 0
    por_id = {a.id: a for a in achados}
    agora = datetime.now(timezone.utc).isoformat()
    n = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        if a is None or item.get("severidade_final") == "informativo":
            continue
        if (a.tipo in _TIPOS_FALTA_DE_COMPROVANTE or item.get("revisado_por") == "humano:conferencia_visual"
                or re.match(r"^Notas? fiscais?\b", item.get("titulo") or "", re.IGNORECASE)):      # inclui "Notas fiscais do cartão de crédito pendentes"
            continue
        item.update(severidade_final="informativo", revisado_por="humano:dispensa", revisado_em=agora,
                    motivo_divergencia_da_sugestao=("Retirado do relatório por decisão do responsável em 2026-10-28: neste trabalho (Port Saint Tropez, "
                                                    "10/2025 a 09/2026) o relatório aponta apenas falta/erro de comprovante."))
        n += 1
    return n


def _valor_casa(a, valor_total: float) -> bool:
    """O valor da dispensa casa com o valor do achado — ou com `detalhes.valor_chave`, o valor que o achado tinha antes de o título passar a mostrar
    o que o print mostra (ex.: recorrente ausente: soma das medianas x soma do último mês)."""
    cands = [a.valor_encontrado or 0.0]
    if a.valor_encontrado is None and a.valor_esperado is not None:      # achado sem valor "encontrado" (ex.: comprovante ausente): vale o valor da listagem
        cands.append(a.valor_esperado)
    vc = (a.detalhes or {}).get("valor_chave")
    if vc is not None:
        cands.append(vc)
    return any(abs(c - valor_total) <= 0.01 for c in cands)


def _achados_manuais(base_dir: Path, mes: str) -> list:
    """Pontos que o RESPONSÁVEL pela validação pediu para incluir no relatório de um mês específico, em
    config/achados_manuais/<condomínio>/<AAAA-MM>.json (versionado; só vale para aquele condomínio e mês — nenhum outro relatório muda):
        [{"id": "MAN-0001", "titulo": "...", "paragrafo": "...", "o_que_verificar": "...", "valor": 102635.0, "linha": "DIVERSOS",
          "severidade": "atencao", "decidido_por": "...", "data": "AAAA-MM-DD",
          "evidencias": [{"pagina": 5, "buscar": "regex da linha", "legenda": "...", "linhas_contexto": 2, "arquivo": "outro.pdf (opcional)"}]}]
    "evidencias" são os prints (mesmo formato de evidencias_extra.json). Sem o arquivo, nada é incluído."""
    arq = ROOT / "config" / "achados_manuais" / base_dir.parent.parent.name / f"{mes}.json"
    if not arq.exists():
        return []
    return json.load(open(arq, encoding="utf-8"))


def _aplicar_dispensas(base_dir: Path, mes: str, achados: list, esqueleto: list) -> int:
    """Observação de gestor que o RESPONSÁVEL pela validação decidiu retirar do relatório de um mês específico, registrada em
    config/dispensas_validacao/<condomínio>/<AAAA-MM>.json (versionada, com quem decidiu e por quê):
        [{"verificacao": "fornecedor_novo" | "tipo": "subconta_atipica", "valor_total": 10246.57, "decidido_por": "...", "data": "AAAA-MM-DD", "motivo": "..."}]
    Entrada com "ajuste_texto": true + "sem_comprovante": true não retira o item: só tira o pedido de comprovante da pergunta (mesmo tipo e valor).
    Só vale para a MESMA observação (mesmo tipo de verificação e mesmo valor total): se o arquivo mudar e o valor mudar, ela volta.
    Só dispensa observações de gestor (pontos de atenção) — nunca divergência de saldo, soma, sinal ou comprovante."""
    arq = ROOT / "config" / "dispensas_validacao" / base_dir.parent.parent.name / f"{mes}.json"
    if not arq.exists():
        return 0
    todas = json.load(open(arq, encoding="utf-8"))
    # "ajuste_texto": o item continua no relatório, só muda a redação (hoje: tirar o pedido de comprovante de um movimento entre contas específico)
    ajustes = [d for d in todas if d.get("ajuste_texto")]
    # "reescrever": o item continua no relatório com o texto que o responsável pediu ({"titulo", "paragrafo", "o_que_verificar"}, cada um opcional),
    # para o MESMO tipo/verificação e o MESMO valor — o achado e o print não mudam
    reescritas = [d for d in todas if d.get("reescrever")]
    dispensas = [d for d in todas if not d.get("ajuste_texto") and not d.get("reescrever")]
    por_id = {a.id: a for a in achados}
    agora = datetime.now(timezone.utc).isoformat()
    n = 0
    for item in esqueleto:
        a = por_id.get(item["achado_id"])
        for d in reescritas:
            if a is None or item.get("severidade_final") == "informativo" or not _valor_casa(a, d["valor_total"]):
                continue
            casa = ((d.get("verificacao") and a.tipo == "observacao_gestor" and (a.detalhes or {}).get("verificacao") == d["verificacao"])
                    or (d.get("tipo") and a.tipo == d["tipo"] and (not d.get("regra") or a.regra_aplicada == d["regra"])))
            if casa:
                item.update({k: v for k, v in d["reescrever"].items() if k in ("titulo", "paragrafo", "o_que_verificar")},
                            revisado_por="humano:reescrita", revisado_em=agora)
        for d in ajustes:
            if a is not None and d.get("tipo") == a.tipo and _valor_casa(a, d["valor_total"]) and d.get("sem_comprovante"):
                item["o_que_verificar"] = re.sub(r",?\s*e onde est[aá] o comprovante\?", "?", item.get("o_que_verificar") or "")
        if a is None or item.get("severidade_final") == "informativo" or (a.tipo not in _TIPOS_DISPENSAVEIS and a.regra_aplicada not in _REGRAS_DISPENSAVEIS):
            continue
        for d in dispensas:
            # "verificacao" (pontos de atenção de gestor) ou "tipo" (subconta nova / despesa em outra subconta / parcelas), sempre com o MESMO valor
            casa = ((d.get("verificacao") and a.tipo == "observacao_gestor" and (a.detalhes or {}).get("verificacao") == d["verificacao"])
                    or (d.get("tipo") and a.tipo == d["tipo"] and (not d.get("regra") or a.regra_aplicada == d["regra"]))
                    or (d.get("regra") and not d.get("tipo") and not d.get("verificacao") and a.regra_aplicada == d["regra"]))
            # "texto_contem": a dispensa vale só para o item cujo parágrafo cita esse trecho (ex.: o fornecedor) — vários itens com o mesmo valor não se confundem
            if casa and _valor_casa(a, d["valor_total"]) and (not d.get("texto_contem") or d["texto_contem"] in (item.get("paragrafo") or "")):
                item.update(severidade_final="informativo", revisado_por="humano:dispensa", revisado_em=agora,
                            motivo_divergencia_da_sugestao=f"Retirado do relatório por decisão de {d['decidido_por']} em {d['data']}: {d['motivo']}")
                n += 1
                break
    return n


def _unir_subconta_nova_ja_reportada(achados: list, esqueleto: list) -> int:
    """O MESMO lançamento (mesmo valor, mesma subconta) não pode aparecer em dois itens do relatório: se o lançamento de uma "Subconta nova
    neste mês" já está em outro item (ex.: "Comprovante sem anexo"), o item da subconta some e a informação vai como frase no outro item."""
    def _n(s):
        return re.sub(r"[^A-Z0-9]", "", (s or "").upper())

    por_id = {a.id: a for a in achados}
    por_item = {i["achado_id"]: i for i in esqueleto}
    n = 0
    for a in achados:
        det = a.detalhes or {}
        lancs = det.get("lancamentos") or []
        if a.tipo != "subconta_atipica" or det.get("reorganizacao") or len(lancs) != 1:
            continue
        item_sub = por_item.get(a.id)
        if item_sub is None or item_sub.get("severidade_final") == "informativo":
            continue
        valor, cat = round(lancs[0].get("valor") or 0.0, 2), _n(det.get("categoria"))
        hospedeiro = next((o for o in achados if o.id != a.id and o.tipo in ("sem_comprovante", "nota_fiscal_ausente", "divergencia_valor", "conteudo_nao_verificavel")
                           and o.valor_esperado is not None and abs(round(o.valor_esperado, 2) - valor) <= 0.01 and _n(o.linha_demonstrativo) == cat
                           and por_item.get(o.id) and por_item[o.id].get("severidade_final") != "informativo"), None)
        if hospedeiro is None:
            continue
        item_host = por_item[hospedeiro.id]
        item_host["paragrafo"] = (item_host["paragrafo"].rstrip() + f" Este lançamento também está em subconta nova neste mês ({det.get('categoria')}), "
                                  f"que não existia no mês anterior.")
        item_sub["severidade_final"] = "informativo"
        item_sub["motivo_divergencia_da_sugestao"] = f"Mesmo lançamento já reportado no item {hospedeiro.id}; informação incorporada lá."
        n += 1
    return n


def etapa_interpretar(condo: dict, mes: str) -> Path:
    base_dir = storage.condo_mes_dir(condo["pasta_dados"], mes)
    version_dir = storage.latest_version_dir(base_dir)
    if not version_dir:
        raise FileNotFoundError(f"Nenhuma versão encontrada em {base_dir} — rode --etapa extrair primeiro.")

    achados = storage.read_dataclass_list(version_dir / "achados_brutos.json", Achado)
    registros = storage.read_dataclass_list(version_dir / "registros_comprovantes.json", RegistroComprovante)
    # conta (fatura) de concessionária: regra geral, calculada aqui a partir dos registros já lidos (idempotente)
    achados = [a for a in achados if a.tipo != "conta_concessionaria_nao_anexada"]
    _prox = max([int(a.id.split("-")[1]) for a in achados if re.match(r"ACH-[0-9]+$", a.id)] + [0]) + 1
    _conta = matching.achado_conta_concessionaria_nao_anexada(registros, achados, _prox, incluir_sem_anexo=bool(condo.get("concessionaria_inclui_sem_anexo")))
    if _conta is not None:
        achados.append(_conta)
        # lançamento de concessionária sem nenhum anexo que entrou neste item: sai o "comprovante sem anexo" avulso dele
        _chaves_sem = {i["chave"] for i in (_conta.detalhes or {}).get("itens", []) if i.get("sem_anexo")}
        if _chaves_sem:
            achados = [a for a in achados if not (a.tipo == "sem_comprovante" and set(a.registros_relacionados) & _chaves_sem)]
    # holerite: regra ligada por condomínio (exigir_holerite) — lançamento de salário com anexo só de comprovante bancário
    achados = [a for a in achados if a.tipo != "holerite_nao_anexado"]
    if condo.get("exigir_holerite"):
        _prox_h = max([int(a.id.split("-")[1]) for a in achados if re.match(r"ACH-[0-9]+$", a.id)] + [0]) + 1
        _hol = matching.achado_holerite_nao_anexado(registros, achados, _prox_h)
        if _hol is not None:
            achados.append(_hol)
    # princípio básico: não existe despesa negativa — o lançamento negativo é crédito; vira UM item e sai dos pedidos de comprovante/NF
    achados = [a for a in achados if a.tipo != "despesa_negativa"]
    _prox_neg = max([int(a.id.split("-")[1]) for a in achados if re.match(r"ACH-[0-9]+$", a.id)] + [0]) + 1
    _neg, _cod_neg = matching.achado_despesa_negativa(registros, _prox_neg)
    if _neg is not None:
        achados = [a for a in achados if not (a.tipo not in ("ok_verificado",) and a.registros_relacionados
                                              and any(re.search(rf"_cod{re.escape(str(c))}$", k) for k in a.registros_relacionados for c in _cod_neg))]
        achados.append(_neg)
    # pontos incluídos à mão pelo responsável (config/achados_manuais) — idempotente: sempre refeitos a partir do arquivo de configuração
    achados = [a for a in achados if a.tipo != "achado_manual"]
    _manuais = _achados_manuais(base_dir, mes)
    for m in _manuais:
        # "registro_codigo" (opcional): o comprovante anexado desse lançamento vira o print principal do item (o mesmo de um item automático)
        _regs_m = [chave_registro(r) for r in registros
                   if m.get("registro_codigo") and r.tipo_documento == "comprovante_anexado" and str(r.codigo) == str(m["registro_codigo"])][:1]
        achados.append(Achado(id=m["id"], tipo="achado_manual", severidade_sugerida=m.get("severidade", "atencao"),
                              regra_aplicada="inclusao_manual_do_responsavel", linha_demonstrativo=m.get("linha"),
                              valor_encontrado=m.get("valor"), registros_relacionados=_regs_m,
                              detalhes={"decidido_por": m.get("decidido_por"), "data": m.get("data")}))
    storage.write_dataclass_list(version_dir / "achados_brutos.json", achados)
    esqueleto = interpretacao.gerar_esqueleto(achados, registros)
    for item in esqueleto:
        m = next((x for x in _manuais if x["id"] == item["achado_id"]), None)
        if m:
            item.update(titulo=m["titulo"], paragrafo=m["paragrafo"], o_que_verificar=m["o_que_verificar"],
                        revisado_por="humano:inclusao_manual", revisado_em=datetime.now(timezone.utc).isoformat())
    n_visuais = _aplicar_conferencia_visual(base_dir, mes, achados, esqueleto)
    _pergunta_sem_fatura_ja_anexada(achados, registros, esqueleto)
    _pergunta_nf_ja_anexada(achados, registros, esqueleto)
    _pergunta_fundo_de_reserva(achados, registros, esqueleto)
    _pergunta_subconta_sem_categoria(condo, achados, esqueleto)
    n_dispensas = _aplicar_dispensas(base_dir, mes, achados, esqueleto)
    if n_dispensas:
        print(f"[OK] {n_dispensas} observação(ões) de gestor retirada(s) do relatório por decisão do responsável (config/dispensas_validacao).")
    n_escopo = _aplicar_escopo_so_comprovantes(condo, mes, achados, esqueleto)
    if n_escopo:
        print(f"[OK] {n_escopo} item(ns) fora do escopo \"só faltas de comprovantes\" retirado(s) do relatório (config: escopo_so_comprovantes).")
    _unir_subconta_nova_ja_reportada(achados, esqueleto)
    if n_visuais:
        print(f"[OK] {n_visuais} achado(s) tratados como VERIFICADOS por conferência visual do anexo "
              f"(data/<condomínio>/conferencias_visuais/{mes}.json).")
    with open(version_dir / "achados_revisados.json", "w", encoding="utf-8") as f:
        json.dump(esqueleto, f, ensure_ascii=False, indent=2)

    storage.write_status(version_dir, "interpretar", concluido=True)
    print(f"[OK] Esqueleto gravado em {version_dir / 'achados_revisados.json'} "
          f"(narrativa gerada automaticamente para os {len(esqueleto)} achado(s) — nenhuma revisão manual necessária).")
    return version_dir


def _pdf_sem_texto(pdf_origem) -> bool:
    """O PDF do balancete é uma impressão em imagem (nenhuma das primeiras páginas tem texto)?"""
    try:
        if not pdf_origem or Path(pdf_origem).suffix.lower() != ".pdf":
            return False
        import fitz

        doc = fitz.open(str(pdf_origem))
        try:
            return sum(len(doc[i].get_text().strip()) for i in range(min(len(doc), 12))) <= 200
        finally:
            doc.close()
    except Exception:
        return False


def _arquivo_da_convicta(pdf_origem) -> bool:
    """O PDF é da Convicta Imóveis (o cabeçalho da 1ª página traz o e-mail/site da administradora)."""
    try:
        import fitz
        doc = fitz.open(str(pdf_origem))
        try:
            # (na impressão escaneada o logo "CONVICTA" só sai no OCR de algumas páginas: olha as 3 primeiras)
            return any("convicta" in (doc[i].get_text() or "").lower() for i in range(min(len(doc), 3)))
        finally:
            doc.close()
    except Exception:
        return False


def _aviso_escopo_sem_comprovantes(registros: list) -> str | None:
    """Regra geral (decisão do dono): se o arquivo lista despesas mas NENHUM comprovante veio anexado, o relatório sempre avisa que os
    comprovantes não foram validados porque a administradora não enviou o arquivo com eles."""
    if (any(r.tipo_documento == "despesa_listada" for r in registros)
            and not any(r.tipo_documento == "comprovante_anexado" for r in registros)):
        return ("Os comprovantes e notas fiscais não foram validados, pois o arquivo com os comprovantes não foi enviado pela Administradora "
                "(o arquivo recebido traz a listagem das despesas, sem os comprovantes anexados). Por isso esta validação conferiu somente os "
                "valores e as regras que o arquivo permite. A ausência de divergências neste relatório não significa que o balancete esteja "
                "integralmente correto.")
    return None


def _aplicar_valor_exibido(base_dir: Path, mes: str, achados: list) -> None:
    """Conferência visual com "valor_exibido": o cartão do item mostra esse valor em vez do que o OCR leu (ex.: R$ 50,64 de uma só guia quando o
    lançamento de R$ 226,65 quita 5). Só muda o que é exibido no relatório; o achado bruto em disco não é alterado."""
    arq = base_dir.parent.parent / "conferencias_visuais" / f"{mes}.json"
    if not arq.exists():
        arq = ROOT / "config" / "conferencias_visuais" / base_dir.parent.parent.name / f"{mes}.json"
    if not arq.exists():
        return
    for c in json.load(open(arq, encoding="utf-8")):
        if c.get("valor_exibido") is None:
            continue
        for a in achados:
            if a.valor_esperado is not None and abs(a.valor_esperado - c["valor_listagem"]) <= 0.005                     and any(f"cod{c['codigo']}" in k for k in a.registros_relacionados):
                a.valor_encontrado = c["valor_exibido"]


def etapa_render(condo: dict, mes: str) -> Path:
    base_dir = storage.condo_mes_dir(condo["pasta_dados"], mes)
    version_dir = storage.latest_version_dir(base_dir)
    if not version_dir:
        raise FileNotFoundError(f"Nenhuma versão encontrada em {base_dir} — rode --etapa extrair primeiro.")

    achados = storage.read_dataclass_list(version_dir / "achados_brutos.json", Achado)
    revisados = storage.read_dataclass_list(version_dir / "achados_revisados.json", AchadoRevisado)

    erros = interpretacao.validar(achados, revisados)
    if erros:
        print("[ERRO] achados_revisados.json inválido:")
        for e in erros:
            print(f"  - {e}")
        raise SystemExit(1)

    registros = storage.read_dataclass_list(version_dir / "registros_comprovantes.json", RegistroComprovante)
    # Mesma chave usada em conciliacao/matching.py ao montar registros_relacionados
    # (página sozinha não é única em formatos "listagem", ver base.py::chave_registro).
    registros_por_pagina = {chave_registro(r): r for r in registros}
    achados_por_id = {a.id: a for a in achados}
    _aplicar_valor_exibido(base_dir, mes, achados)

    entradas_pdf = list((version_dir / "input").glob("*"))
    pdf_origem = entradas_pdf[0] if entradas_pdf else None

    # O relatório final só lista problemas/divergências — achados já confirmados
    # como corretos (severidade_final "informativo": comprovante confere,
    # confirmado via relatório fiscal, ou limitação de escopo sem divergência
    # real) não entram no PDF, só nos arquivos brutos/revisados em disco.
    revisados_com_problema = [r for r in revisados if r.severidade_final != "informativo"]
    numero_excluidos = len(revisados) - len(revisados_com_problema)

    # Achados de nível AGREGADO (a "regra_aplicada" compara um total contra a
    # soma de TODOS os lançamentos, não um lançamento específico) listam
    # TODOS os registros do período em registros_relacionados — pegar
    # "registros_relacionados[0]" como se fosse "o" lançamento do achado é
    # arbitrário (é só o primeiro da lista cronológica) e mostra um
    # código/fornecedor/evidência sem relação nenhuma com a divergência
    # (confirmado em dados reais: achado de "soma não confere" do Club Park
    # Butantã mostrava um comprovante da CLARO, só por ser o primeiro da
    # lista). Pra essas regras, não mostra código/fornecedor/evidência
    # nenhum — a divergência é sobre o TOTAL, não sobre um lançamento.
    _REGRAS_AGREGADAS = evidencias.REGRAS_AGREGADAS

    # Prints adicionais com destaque (ver render.preparar_evidencia_extra),
    # curados por relatório em <versão>/evidencias_extra.json — chave = id do
    # achado (ou um id fixo pros achados montados aqui no render, como
    # "DIV-RESUMIDO-LIVRO-CAIXA"). Sem o arquivo, ou sem a chave, o achado
    # sai exatamente como antes.
    try:
        _specs_extras = json.loads((version_dir / "evidencias_extra.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _specs_extras = {}
    for _m in _achados_manuais(base_dir, mes):          # prints dos pontos incluídos à mão (config/achados_manuais)
        if _m.get("evidencias") and _m["id"] not in _specs_extras:
            _specs_extras[_m["id"]] = _m["evidencias"]
    # prints que o responsável pediu para trocar num item automático, daquele condomínio/mês (config/ajustes_evidencias/<condomínio>/<AAAA-MM>.json):
    #   [{"tipo": "conta_concessionaria_nao_anexada", "valor": 3145.25, "evidencias": [{"pagina": 3, "buscar": "...", "legenda": "..."}]}]
    try:
        _ajustes_evid = json.loads((ROOT / "config" / "ajustes_evidencias" / base_dir.parent.parent.name / f"{mes}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _ajustes_evid = []

    # pasta do projeto onde ficam os arquivos dos meses (o arquivo "de origem" pode ser uma cópia em outra pasta): print do mês anterior sai daqui
    _pasta_meses = pasta_prestacao.pasta_do_condominio(condo) or (pdf_origem.parent if pdf_origem else Path("."))

    def _arquivo_da_pasta(nome: str) -> Path:
        """Arquivo de outro mês pelo nome: na raiz da pasta do condomínio ou, se os meses ficam em subpastas por ano (Cap D'Antibes: 2025/, 2026/), nelas."""
        direto = _pasta_meses / nome
        if direto.exists():
            return direto
        try:
            return next(iter(sorted(_pasta_meses.rglob(nome))), direto)
        except OSError:
            return direto

    def _evidencias_planilha(achado, registro, origem=None, planos_prontos=None) -> list[dict]:
        # Prestação em planilha: recorta as linhas do próprio arquivo (com nº da linha e letra da coluna). XLSX: planos(); XLS (Lello/Auxiliadora): planos_xls().
        # `origem`: outra planilha da pasta (ex.: o mês anterior em planilha quando o mês atual veio em PDF); por padrão, o arquivo de origem.
        out = []
        origem = origem or pdf_origem
        eh_xls = origem.suffix.lower() == ".xls"
        planos = planos_prontos if planos_prontos is not None else (
            evidencia_planilha.planos_xls(origem, achado, registro, _pasta_meses) if eh_xls else evidencia_planilha.planos(origem, achado, registro))
        for k, plano in enumerate(planos, start=1):
            destino = version_dir / "evidencias_planilha" / f"{achado.id}_{k}.pdf"
            arq_plano = _arquivo_da_pasta(plano["arquivo"]) if plano.get("arquivo") else origem   # (mês anterior: outro arquivo da mesma pasta)
            if not arq_plano.exists():
                continue
            if plano.get("dados") is not None:
                rec = evidencia_planilha.recorte_linhas(plano["dados"], plano["linhas"], plano["destacar"], destino, cabecalho=plano.get("cabecalho"))
            else:
                rec = evidencia_planilha.recorte_pdf(arq_plano, plano["linhas"], plano["destacar"], destino, cabecalho=plano.get("cabecalho"))
            if not rec:
                continue
            ev = render.preparar_evidencia_extra(destino, {
                "pagina": 1, "bbox": rec["bbox"], "destaques": rec["destaques"],
                "legenda": f"{plano['legenda']} — {arq_plano.name}, linhas {plano['linhas'][0]} a {plano['linhas'][-1]}"})
            if ev:
                out.append(ev)
        return out

    def _evidencias_pagina_por_ocr(achado) -> list[dict]:
        """Achado das regras gerais que SABE a página mas cujo texto não é pesquisável (PDF só de imagem/vetor, como o
        Palm Beach): mostra a página do arquivo e localiza a linha do lançamento por OCR (valor), para o anexo
        não faltar no relatório. Sem a linha achada, mostra a página inteira, sem marcação."""
        d = achado.detalhes or {}
        itens = [i for i in (d.get("lancamentos") or d.get("itens") or []) if i.get("pagina")]
        if not itens and d.get("pagina"):
            itens = [{"pagina": d["pagina"], "valor": achado.valor_encontrado, "descricao": d.get("descricao")}]
        out, vistos = [], set()
        total_paginas = render.total_paginas(pdf_origem)
        for it in itens:
            chave_it = (it["pagina"], round(abs(it.get("valor") or 0), 2))
            if chave_it in vistos or len(out) >= 2:
                continue
            vistos.add(chave_it)
            valor = abs(it.get("valor") or 0)
            termo = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if valor else None
            # Em demonstrativos que atravessam páginas (Palm Beach) o extrator guarda a página onde a tabela COMEÇA; a linha
            # do lançamento pode estar numa das seguintes — procura nelas, e para na primeira em que o valor aparece.
            escolhido = None
            for pg in range(it["pagina"], min(it["pagina"] + 4, total_paginas + 1)):
                ev = render.preparar_evidencia_extra(pdf_origem, {"pagina": pg, "legenda": "", "destaques": []})
                if not ev:
                    continue
                if escolhido is None:
                    escolhido = (pg, ev)          # sem linha achada em nenhuma, mostra a página indicada pelo extrator
                if not termo:
                    break
                _t0 = time.monotonic()
                marcada = destaques.aplicar(ev, [termo], True, permitir_ocr=_ocr_gasto[0] < _LIMITE_OCR_SEGUNDOS)
                if marcada.get("usou_ocr"):
                    _ocr_gasto[0] += time.monotonic() - _t0
                if marcada.get("destaque"):
                    # aproxima: só a faixa da página em volta da linha achada (a página inteira fica ilegível no relatório)
                    try:
                        bx0, btop, bx1, bbot = marcada["bbox"]
                        r0, rtop, r1, rbot = marcada["destaque"][0]
                        faixa = render.preparar_evidencia_extra(pdf_origem, {
                            "pagina": pg, "legenda": "", "destaques": [(r0, rtop, r1, rbot)],
                            "bbox": [bx0, max(btop, rtop - 60), bx1, min(bbot, rbot + 60)]})
                        marcada = faixa or marcada
                    except Exception:
                        pass
                    escolhido = (pg, marcada)
                    break
                if _ocr_gasto[0] >= _LIMITE_OCR_SEGUNDOS:
                    break
            if escolhido is None:
                continue
            pg, ev = escolhido
            ev["legenda"] = (f"Página {pg} do arquivo"
                             + (f" — {str(it['descricao'])[:70]}" if it.get("descricao") else ""))
            ev.setdefault("meia_largura", False)
            out.append(ev)
        return out

    def _evidencias_extras(chave: str, specs_auto: list[dict] | None = None, achado=None, registro=None) -> list[dict]:
        # Prints curados à mão (evidencias_extra.json) têm prioridade; sem eles
        # valem os automáticos da família (conciliacao/evidencias.py).
        if not pdf_origem:
            return []
        if achado is not None and chave not in _specs_extras:
            for _aj in _ajustes_evid:
                if _aj.get("evidencias") and achado.tipo == _aj.get("tipo") and abs((achado.valor_encontrado or 0.0) - _aj.get("valor", 0.0)) <= 0.01:
                    _specs_extras[chave] = _aj["evidencias"]
        if pdf_origem.suffix.lower() in (".xlsx", ".xlsm") and achado is not None and _specs_extras.get(chave) \
                and all(isinstance(sp, dict) and sp.get("linhas") for sp in _specs_extras[chave]):
            # item incluído à mão numa prestação em planilha: o print é o recorte das linhas indicadas na configuração
            # ({"linhas": [18, 28], "destacar": [28], "legenda": "..."}); só lê o arquivo, nada é gravado nele
            try:
                return _evidencias_planilha(achado, registro, planos_prontos=[
                    {"linhas": list(range(sp["linhas"][0], sp["linhas"][-1] + 1)) if len(sp["linhas"]) == 2 else list(sp["linhas"]),
                     "destacar": list(sp.get("destacar") or []), "cabecalho": sp.get("cabecalho"), "legenda": sp.get("legenda") or "Trecho da planilha"}
                    for sp in _specs_extras[chave]])
            except Exception as exc:
                print(f"[AVISO] print de evidência da planilha não gerado para {chave}: {exc}")
                return []
        if pdf_origem.suffix.lower() in (".xlsx", ".xlsm", ".xls") and achado is not None and chave not in _specs_extras:
            try:
                return _evidencias_planilha(achado, registro)
            except Exception as exc:
                print(f"[AVISO] print de evidência da planilha não gerado para {chave}: {exc}")
                return []
        if pdf_origem.suffix.lower() != ".pdf":
            return []
        specs = _specs_extras.get(chave) or specs_auto or []
        def _prep(sp):
            if sp.get("arquivo"):                       # print de outro arquivo da mesma pasta (ex.: mês anterior)
                alt = _arquivo_da_pasta(sp["arquivo"])
                return render.preparar_evidencia_extra(alt, {k: v for k, v in sp.items() if k != "arquivo"}) if alt.exists() else None
            return render.preparar_evidencia_extra(pdf_origem, sp)
        evs = [_prep(s) for s in specs]
        evs = [e for e in evs if e]
        if not evs and achado is not None and (achado.detalhes or {}).get("verificacao") == "recorrente_ausente" and chave not in _specs_extras:
            # mês atual em PDF e o lançamento ausente é do mês anterior, que veio em PLANILHA (ex.: Patrícia ago/2026 .xls -> set/2026 .pdf)
            for nome_arq in sorted({x.get("arquivo") for x in ((achado.detalhes or {}).get("ausentes") or []) if x.get("arquivo")}):
                prev = _arquivo_da_pasta(nome_arq)
                if prev.suffix.lower() in (".xlsx", ".xlsm", ".xls") and prev.exists():
                    try:
                        evs += _evidencias_planilha(achado, registro, prev)
                    except Exception as exc:
                        print(f"[AVISO] print de evidência do mês anterior (planilha) não gerado para {chave}: {exc}")
        if not evs and achado is not None and (achado.id or "").startswith("RG-") and chave not in _specs_extras:
            evs = _evidencias_pagina_por_ocr(achado)
        if not evs and achado is not None and (achado.detalhes or {}).get("so_total") and chave not in _specs_extras:
            # formato só com totais por categoria (balancete mensal): o print é a linha da categoria, localizada pelo nome no próprio PDF
            evs = _evidencia_categoria(achado)
        return evs

    def _evidencia_categoria(achado) -> list[dict]:
        import fitz as _fitz
        nome = str((achado.detalhes or {}).get("categoria") or achado.linha_demonstrativo or "").strip()
        if not nome:
            return []
        try:
            with _fitz.open(str(pdf_origem)) as doc:
                for i, pg in enumerate(doc):
                    if pg.search_for(nome):
                        ev = render.preparar_evidencia_extra(pdf_origem, {"pagina": i + 1, "buscar": re.escape(nome[:40]).replace(r"\ ", r"\s+"),
                                                                           "legenda": f"Categoria {nome} no balancete (página {i + 1} do arquivo)", "linha_inteira": True})
                        if ev:
                            return [ev]
        except Exception:
            return []
        return []

    # O destaque de página escaneada usa OCR (~10 s por página): limita o TEMPO
    # total por relatório pra não alongar a geração quando há dezenas de
    # achados (os que passarem do limite saem com a evidência sem marcação,
    # como antes).
    _LIMITE_OCR_SEGUNDOS = 150.0
    _ocr_gasto = [0.0]

    achados_render = []
    for numero, rev in enumerate(revisados_com_problema, start=1):
        achado = achados_por_id[rev.achado_id]
        primeiro_registro = (
            registros_por_pagina.get(achado.registros_relacionados[0])
            if achado.registros_relacionados and achado.regra_aplicada not in _REGRAS_AGREGADAS
            else None
        )

        # Itens que listam VÁRIOS lançamentos (concessionária / holerite não anexado) com print curado (config/ajustes_evidencias): o print é um só,
        # com todos os lançamentos marcados — sem o comprovante de UM deles na frente
        if primeiro_registro is not None and achado.tipo in ("conta_concessionaria_nao_anexada", "holerite_nao_anexado", "duplicidade", "divergencia_valor") and any(
                achado.tipo == _aj.get("tipo") and abs((achado.valor_encontrado or 0.0) - _aj.get("valor", 0.0)) <= 0.01 for _aj in _ajustes_evid):
            primeiro_registro = None
        evidencia_vetorial = None
        if primeiro_registro and getattr(primeiro_registro, "arquivo_evidencia_externa", None):
            # Evidência baixada de um sistema externo (ver
            # RegistroComprovante.arquivo_evidencia_externa e
            # conciliacao/condominios/central_das_artes.py) — não é uma
            # página do PDF de origem, é um arquivo separado já em disco.
            # "recorte_anexo" em config/ajustes_evidencias (opt-in por condomínio/mês/valor): mostra só o trecho útil de um anexo com muito espaço em branco
            _recorte = next((tuple(_aj["recorte_anexo"]) for _aj in _ajustes_evid if _aj.get("recorte_anexo") and achado.tipo == _aj.get("tipo")
                             and abs((achado.valor_esperado if achado.valor_esperado is not None else (achado.valor_encontrado or 0.0)) - _aj.get("valor", 0.0)) <= 0.01), None)
            evidencia_vetorial = render.preparar_evidencia_externa(primeiro_registro.arquivo_evidencia_externa, bbox_override=_recorte)
        elif pdf_origem and primeiro_registro:
            evidencia_vetorial = render.preparar_evidencia_vetorial(
                pdf_origem, primeiro_registro.pagina,
                bbox_override=getattr(primeiro_registro, "bbox_crop", None),
            )

        # Marca na evidência principal ONDE está o erro (valor/data) — ver
        # conciliacao/destaques.py e evidencias.termos_destaque.
        if evidencia_vetorial and primeiro_registro:
            termos, linha_inteira = evidencias.termos_destaque(achado, primeiro_registro)
            if termos:
                _t0 = time.monotonic()
                evidencia_vetorial = destaques.aplicar(
                    evidencia_vetorial, termos, linha_inteira,
                    permitir_ocr=_ocr_gasto[0] < _LIMITE_OCR_SEGUNDOS)
                if evidencia_vetorial.get("usou_ocr"):
                    _ocr_gasto[0] += time.monotonic() - _t0

        valor = achado.valor_encontrado if achado.valor_encontrado is not None else achado.valor_esperado
        # item reescrito pelo responsável que reúne vários lançamentos (config/dispensas_validacao, "reescrever" + "valor_exibido"): o cartão mostra o total do item
        try:
            _arq_disp = ROOT / "config" / "dispensas_validacao" / base_dir.parent.parent.name / f"{mes}.json"
            for _d in (json.loads(_arq_disp.read_text(encoding="utf-8")) if _arq_disp.exists() else []):
                _r = _d.get("reescrever") or {}
                if _r.get("valor_exibido") is not None and _valor_casa(achado, _d["valor_total"]) and (
                        (_d.get("verificacao") and achado.tipo == "observacao_gestor" and (achado.detalhes or {}).get("verificacao") == _d["verificacao"])
                        or (_d.get("tipo") and achado.tipo == _d["tipo"])):
                    valor = _r["valor_exibido"]
        except Exception:
            pass
        achados_render.append({
            "numero": numero,
            "titulo": rev.titulo,
            "paragrafo": rev.paragrafo,
            "severidade_final": rev.severidade_final,
            "severidade_label": SEVERIDADE_LABEL.get(rev.severidade_final, rev.severidade_final.upper()),
            "o_que_verificar": rev.o_que_verificar,
            "codigo": primeiro_registro.codigo if primeiro_registro else None,
            "fornecedor": primeiro_registro.fornecedor if primeiro_registro else None,
            "valor_formatado": f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if valor else None,
            "pagina_original_texto": primeiro_registro.pagina_original_texto if primeiro_registro else None,
            "evidencia_vetorial": evidencia_vetorial,
            "e_achado_agregado": achado.regra_aplicada in _REGRAS_AGREGADAS,
            "evidencias_extras": _evidencias_extras(
                rev.achado_id,
                evidencias.evidencias_agregadas(achado, registros_por_pagina, pdf_origem)
                if achado.regra_aplicada in _REGRAS_AGREGADAS and pdf_origem and pdf_origem.suffix.lower() == ".pdf" else (
                    regras_gerais_evidencias.specs_para(achado) if ((achado.id or "").startswith("RG-") or achado.tipo in ("conta_concessionaria_nao_anexada", "despesa_negativa", "holerite_nao_anexado")) else None),
                achado, registros_por_pagina.get(achado.registros_relacionados[0]) if achado.registros_relacionados else None,
            ),
            "evidencia_texto": regras_gerais_evidencias.texto_origem(achado),
        })

    # condomínio só da Validação (sem dashboard) não tem html_file: o logo vem da pasta de prestação
    logo_html = ROOT / "docs" / condo.get("html_file", "_sem_dashboard_.html")
    logo_data_uri = render.resolver_logo(condo["nome"], logo_html, pasta_prestacao.pasta_do_condominio(condo))

    # Seção de Análise Financeira — lê DIRETO da pasta de projeto (arquivo do
    # mês atual + mês anterior localizado automaticamente na mesma pasta),
    # nunca do dashboard já publicado. O sistema de validação não deve se
    # ancorar em dados do dashboard (que podem estar desatualizados ou nem
    # existir ainda) — só nos próprios PDFs/XLSX de prestação de contas, a
    # mesma fonte que a conciliação de comprovantes já usa.
    analise = None
    categorias_novas_lista: list[dict] = []
    # O mês atual é sempre lido da cópia ESTÁVEL em version_dir/input/ (pdf_origem,
    # já calculado acima) — nunca de origem.json diretamente, que guarda o
    # caminho de onde o arquivo veio ORIGINALMENTE e pode já não existir mais
    # (ex.: upload via navegador salva num temp que o SO limpa depois; sem essa
    # separação, isso derrubava a Análise Financeira inteira, inclusive o mês
    # atual, mesmo com uma cópia perfeitamente boa disponível). origem.json
    # continua servindo só pra localizar o mês ANTERIOR na pasta original.
    if pdf_origem:
        arquivo_original = storage.read_origem(version_dir)
        # Pasta do condomínio no OneDrive tem prioridade sobre a pasta de origem
        # gravada na versão (que, em upload pelo Admin, era um temp já apagado).
        pasta_busca_anterior = pasta_prestacao.pasta_do_condominio(condo) or (
            arquivo_original.parent if arquivo_original else None
        )
        bal_atual, bal_anterior = demonstrativo_reader.ler_par_mes_atual_anterior(
            condo, pdf_origem, mes, _mes_titulo(mes),
            f"01/{mes[5:7]}/{mes[:4]} a {_ultimo_dia_mes(mes)}",
            pasta_busca_anterior=pasta_busca_anterior,
        )
        if bal_atual:
            aviso_previsto = None
            try:
                _bruto = storage.read_dataclass_list(version_dir / "achados_brutos.json", Achado)
                if any(a.tipo == "previsto_realizado_inconsistente" for a in _bruto):
                    aviso_previsto = ("o Resumo de Emissão deste arquivo está incompleto ou diferente do padrão dos meses "
                                      "anteriores (veja a divergência \"Previsto x Realizado\" abaixo); confirmar com a administradora.")
            except Exception:
                pass
            analise = analise_financeira.montar_analise(bal_atual, bal_anterior, _mes_titulo(mes), aviso_previsto)
            try:        # princípio: não existe despesa negativa — o total de despesas do arquivo inclui o crédito lançado como despesa; a nota explica
                _neg_tot = sum(i["valor"] for x in _bruto if x.tipo == "despesa_negativa" for i in (x.detalhes or {}).get("itens", []))
                if _neg_tot < 0:
                    _tot_desp = sum(d["v"] for d in bal_atual.get("desp", []))
                    _ids_neg = {x.id for x in _bruto if x.tipo == "despesa_negativa"}
                    _item_neg_no_relatorio = any(r.achado_id in _ids_neg and r.severidade_final != "informativo" for r in revisados)   # item retirado: a nota não remete a ele
                    analise["nota_despesa_negativa"] = {"negativo": analise_financeira._fmt_r(_neg_tot), "sem_negativo": analise_financeira._fmt_r(_tot_desp - _neg_tot),
                                                        "ver_divergencia": _item_neg_no_relatorio}
            except Exception:
                pass
            aviso_fechamento = checagens_leitura.verificar_fechamento_categorias(condo, bal_atual)
            if aviso_fechamento:
                print(f"[AVISO] {aviso_fechamento}")
        else:
            print(f"[AVISO] não foi possível ler os dados financeiros de {pdf_origem.name} — "
                  f"relatório sairá sem a seção de Análise Financeira.")

        # Categorias/subcontas novas (rótulo de despesa que não existia no mês
        # anterior) — checagem opcional, só funciona quando o mês anterior é
        # localizável e tem a mesma estrutura de "Demonstrativo Resumido"
        # (ver conciliacao/categorias_novas.py); degrada pra [] em qualquer
        # outro caso, nunca derruba o resto do relatório.
        if pasta_busca_anterior and pasta_busca_anterior.is_dir():
            ano_mes_ant, mes_num_ant = int(mes[:4]), int(mes[5:7])
            mes_num_ant, ano_mes_ant = (
                (12, ano_mes_ant - 1) if mes_num_ant == 1 else (mes_num_ant - 1, ano_mes_ant)
            )
            caminho_anterior = demonstrativo_reader.localizar_arquivo_mes(
                pasta_busca_anterior, mes_num_ant, ano_mes_ant
            )
            categorias_novas_lista = categorias_novas.detectar_categorias_novas(
                pdf_origem, caminho_anterior
            )
    else:
        print("[AVISO] nenhum arquivo de entrada encontrado em input/ — "
              "relatório sairá sem a seção de Análise Financeira.")

    # Divergência entre o "Total das Despesas" do Demonstrativo Resumido
    # (analise["despesas_total"], usado na tabela "Despesas por Categoria")
    # e o total de fechamento do "Livro Caixa" (registro tipo_documento=
    # "total_declarado", extraído na etapa 'extrair') — duas linhas que o
    # PRÓPRIO sistema da administradora declara, mas que vieram de seções
    # diferentes do PDF. Confirmado em dados reais (Club Park Butantã,
    # ago/2026) que pode haver uma diferença pequena (ex.: R$1.048,85) sem
    # causa identificada na tabela detalhada (que tem layout em 2 colunas
    # que embaralha fornecedor/categoria em lançamentos com descrição
    # longa — não dá pra reconstruir com confiança). Nunca inventa a causa:
    # só reporta a diferença e pergunta pra administradora.
    total_declarado_registro = next(
        (r for r in registros if r.tipo_documento == "total_declarado"), None
    )
    if analise and total_declarado_registro:
        diferenca_resumido_livro_caixa = round(
            analise["despesas_total"] - total_declarado_registro.valor, 2
        )
        if abs(diferenca_resumido_livro_caixa) > 1.0:
            def _fmt_r_local(v: float) -> str:
                return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

            achados_render.append({
                "numero": len(achados_render) + 1,
                "titulo": f"Despesas por Categoria não bate com o Livro Caixa — total do período "
                          f"({_fmt_r_local(diferenca_resumido_livro_caixa)})",
                "paragrafo": (
                    f"O \"Total das Despesas\" do Demonstrativo Resumido (usado na tabela \"Despesas por "
                    f"Categoria\" deste relatório) é {_fmt_r_local(analise['despesas_total'])}. O fechamento "
                    f"do Livro Caixa do mesmo PDF é {_fmt_r_local(total_declarado_registro.valor)}. Diferença "
                    f"de {_fmt_r_local(diferenca_resumido_livro_caixa)}. Tentamos reconstruir a tabela "
                    f"detalhada de despesas lançamento por lançamento pra achar a origem exata, mas essa "
                    f"tabela tem um layout em 2 colunas que embaralha fornecedor e categoria quando a "
                    f"descrição é longa — não foi possível confirmar qual lançamento específico causa essa "
                    f"diferença."
                ),
                "severidade_final": "atencao",
                "severidade_label": SEVERIDADE_LABEL.get("atencao", "ATENÇÃO"),
                "o_que_verificar": (
                    f"Essa diferença de {_fmt_r_local(diferenca_resumido_livro_caixa)} entre o Demonstrativo "
                    f"Resumido e o Livro Caixa tem algum motivo específico (ex.: um lançamento por "
                    f"competência que ainda não foi liquidado, ou um critério de data diferente entre as "
                    f"duas seções)? Consegue nos detalhar a origem dessa diferença?"
                ),
                "codigo": None,
                "fornecedor": None,
                "valor_formatado": _fmt_r_local(abs(diferenca_resumido_livro_caixa)),
                "pagina_original_texto": None,
                "evidencia_vetorial": None,
                "e_achado_agregado": True,
                "evidencias_extras": _evidencias_extras(
                    "DIV-RESUMIDO-LIVRO-CAIXA",
                    evidencias.evidencias_resumido_x_livro_caixa(
                        pdf_origem, analise["despesas_total"], total_declarado_registro),
                ),
            })

    # Rótulo por condomínio específico tem prioridade (ex.: Club Park Butantã
    # é "lirba_pdf" no cadastro, mas o PDF real é do sistema GCONT). Central
    # das Artes também é "lirba_pdf" no cadastro, mas a administradora real
    # é a Hausy (sistema Robotton/GoControleDocumentos — ver
    # conciliacao/condominios/central_das_artes.py).
    ADMINISTRADORA_LABEL_POR_CONDO = {
        "club_park_butanta": "GCONT",
        "nyc": "Manager ADM",
        "central_das_artes": "Hausy",
        # Cadastrados como lirba_pdf, mas o PDF é de outra administradora/sistema (lido no próprio arquivo):
        "i_gloo_alphaville": "GCONT",
        "parque_saint_afonso": "GCONT",
        "top_nine": "Conister",
        "maison_du_rhone": "Predial Ruggiero",     # DataDigitus é só o software; o PDF traz "PREDIAL RUGGIERO LTDA"
        "plano_estacao_campo_limpo": "Foccus",
        "upper_itaim": "Loan",                        # Loan Imóveis (portal loanimoveis.dyndns.org); "Lirba" é só o nome interno do formato ContasData
        "730_padre_carvalho": "Loan",                 # mesma administradora do Upper Itaim (e-mail loancondominios.com.br no PDF)
        "vibra_butanta": "Oma",                       # Oma Administração de Imóveis e Corretagem (sistema GK/ContasData)
        "serra_da_mantiqueira": "FL Condomínios",
        "palm_beach": "Group Condomínios",
        "simone": "Robotton",                         # Robotton Master Consultores Imobiliários (sistema ContasData, mesmo formato do Manager ADM)
        "duo_interlagos": "Villa Nova Assessoria",    # sistema GCONT/HSA (códigos W0xx); o rodapé do PDF traz "Villa Nova Assessoria Condominial"
        "duo_vila_matilde": "Danilo Porto Padua",     # mesmo sistema (uCondo) do Saint Simon, mas a administradora do PDF é a Danilo Porto Padua
    }
    if condo["id"] == "nyc" and pdf_origem is not None and _arquivo_da_convicta(pdf_origem):
        ADMINISTRADORA_LABEL_POR_CONDO["nyc"] = "Convicta Imóveis"      # set/2026: a administradora mudou (Manager ADM até ago/2026)
    administradora_label = ADMINISTRADORA_LABEL_POR_CONDO.get(
        condo["id"], ADMINISTRADORA_LABEL.get(condo["empresa_gestora"], condo["empresa_gestora"])
    )
    html = render.montar_html(
        condominio_nome=condo["nome"],
        # Confirmado em dados reais: quase nenhum condomínio tem CNPJ
        # cadastrado em condominios.json — "não informado" aparecia em
        # praticamente todo relatório como se fosse um dado real ausente,
        # não um campo genuinamente não preenchido. None (via .get sem
        # default) deixa o template omitir o trecho inteiro.
        cnpj=condo.get("cnpj") or None,
        administradora=administradora_label,
        mes_titulo=_mes_titulo(mes),
        logo_data_uri=logo_data_uri,
        cor=condo.get("cor", "#333"),
        achados=achados_render,
        analise=analise,
        categorias_novas=categorias_novas_lista,
        aviso_escopo=(condo.get("aviso_escopo")
                      or (condo.get("aviso_escopo_por_mes") or {}).get(mes)
                      # PDF escaneado (sem camada de texto): números lidos por OCR e conferidos pelas somas do próprio balancete
                      or (condo.get("aviso_escopo_pdf_escaneado") if (_pdf_sem_texto(pdf_origem) or (version_dir / "ocr_pdf_sem_texto.flag").exists()) else None)
                      # aviso por extensão = "comprovantes não enviados": só vale quando NENHUM comprovante veio no arquivo (o PDF completo do Elo
                      # em jul/2026 traz 449 comprovantes; o resumo de 4 páginas de ago/2026 não)
                      or ((condo.get("aviso_escopo_por_extensao") or {}).get(pdf_origem.suffix.lower() if pdf_origem else "")
                          if not any(r.tipo_documento == "comprovante_anexado" for r in registros) else None)
                      or _aviso_escopo_sem_comprovantes(registros) or None),
        gerado_em=datetime.now().strftime("%d/%m/%Y"),
    )

    destino = version_dir / "relatorio_final.pdf"
    render.renderizar_pdf(html, destino)
    render.inserir_evidencias_vetoriais(destino, achados_render)
    render.inserir_evidencias_extras(destino, achados_render)
    n_nan = render.sanear_operandos_invalidos(destino)
    if n_nan:
        print(f"[OK] {n_nan} trecho(s) do PDF com valor inválido (NaN) corrigido(s) — evita o erro de página no Acrobat.")

    # Cópia com o nome amigável pedido pelo usuário — "relatorio_final.pdf"
    # continua sendo o nome interno/estável (usado por storage.py e pelo
    # admin em validacaoStorage.ts::caminhoRelatorio), nunca renomeado, pra
    # não quebrar código que já depende dele.
    destino_amigavel = version_dir / _nome_arquivo_relatorio(condo, mes)
    shutil.copy2(destino, destino_amigavel)

    # Cópia automática na pasta do projeto do condomínio (subpasta "Validação de Balancetes"), ao lado dos
    # arquivos de prestação de contas — o mesmo lugar onde o mês anterior é procurado.
    salvo_em = pasta_prestacao.salvar_relatorio(condo, destino_amigavel, version_dir.name)
    if salvo_em:
        print(f"[OK] Relatório salvo também na pasta do projeto: {salvo_em}")
    else:
        print("[AVISO] condomínio sem pasta do projeto configurada — relatório disponível só para baixar no Admin.")

    # Quais verificações (conteúdo/atraso/subconta) rodaram de fato pra esse
    # condomínio/mês NÃO entra no PDF entregue ao síndico/condomínio —
    # detalhe de implementação interno, sem sentido pra quem recebe o
    # relatório (feedback explícito do usuário). Fica só aqui, pra quem
    # revisar a pasta de conciliação internamente saber o que rodou de fato.
    verificacoes = _montar_verificacoes(condo, obter_funcao_matching(condo))
    with open(version_dir / "verificacoes.json", "w", encoding="utf-8") as f:
        json.dump(verificacoes, f, ensure_ascii=False, indent=2)

    storage.write_status(version_dir, "render", concluido=True)
    print(f"[OK] Relatório gerado: {destino_amigavel}")
    print(f"[OK] {len(achados_render)} problema(s)/divergência(s) no relatório "
          f"({numero_excluidos} achado(s) já confirmados como corretos foram omitidos).")
    return version_dir


def main():
    parser = argparse.ArgumentParser(description="Gera relatório de conciliação/validação mensal.")
    parser.add_argument("--condominio", required=True, help="id do condomínio em config/condominios.json")
    parser.add_argument("--mes", required=True, help="'YYYY-MM', ex: 2026-08")
    parser.add_argument("--arquivo", help="PDF da pasta de prestação de contas (obrigatório em --etapa extrair)")
    parser.add_argument("--etapa", required=True, choices=["extrair", "interpretar", "render", "todos"])
    args = parser.parse_args()

    try:
        condo = _carregar_condominio(args.condominio)

        if args.etapa in ("extrair", "todos"):
            if not args.arquivo:
                parser.error("--arquivo é obrigatório em --etapa extrair")
            etapa_extrair(condo, args.mes, Path(args.arquivo))
        if args.etapa in ("interpretar", "todos"):
            etapa_interpretar(condo, args.mes)
        if args.etapa == "render":
            etapa_render(condo, args.mes)
    except SystemExit:
        raise
    except Exception as exc:
        # Erro inesperado: mostra a MENSAGEM (o Admin exibe a 1ª linha "[ERRO]") e guarda o detalhe técnico em
        # data/validacao_erros.log — antes saía só "Processo encerrado com código 1", sem dizer o que falhou.
        import traceback

        detalhe = traceback.format_exc()
        print(f"[ERRO] {type(exc).__name__}: {exc} (etapa {args.etapa}, {args.condominio}, {args.mes})")
        print(detalhe, file=sys.stderr)
        try:
            with open(ROOT / "data" / "validacao_erros.log", "a", encoding="utf-8") as f:
                f.write(f"\n===== {datetime.now():%d/%m/%Y %H:%M:%S} — {args.condominio} {args.mes} etapa {args.etapa}\n{detalhe}\n")
        except OSError:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
