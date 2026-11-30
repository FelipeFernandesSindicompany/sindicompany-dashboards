"""
Extrator das regras gerais — Dueto Morumbi (Manager ADM, `manager_adm_pdf`).

Mesmo formato do Fatto Morumbi (ver `fatto_morumbi.py::ExtratorManagerAdm`): ContasData com "Nº lancto.", Resumo
Financeiro depois das Posições, receitas por recibo com sinal. Particularidades do Dueto (abr a ago/2026):

  * contas: ORDINARIA, FUNDO DE RESERVA, ALUGUEL S.FESTA /CHURRASQUEIRA e, só em ago/2026, ALUGUEL SALAO DE FESTAS (conta
    de passagem: recebe R$ 8.243,03 de aluguéis e os repassa — "TRANSFERENCIA ENTRE CONTAS" — para a anterior);
  * o débito da ORDINARIA do Resumo = Demonstrativo de Despesas + "RECIBOS DIVERGENTES" + "TRANSFERENCIA ENTRE CONTAS"
    (ago/2026: 167.258,00 + 3.057,25 + 8.243,03 = 178.558,28; jul/2026: 144.939,80 + 1.941,36); ambos só constam da
    Posição Financeira da conta e entram como lançamentos para a conferência fechar ao centavo (a transferência é
    despesa da conta que repassa, mas não é despesa do condomínio — as regras 5/7/8 a ignoram pela categoria);
  * nenhuma conta tem aplicação financeira: não há rendimento (cobertura da regra 3 = False com o motivo);
  * garantidora: dezenas de recibos "*BOLETO cedido GARANTIDORA ... -0,02/-0,04" e "DESCONTO ... (unidade ...)" com sinal
    negativo impresso (receita negativa de verdade, ver relatório).
"""
from pathlib import Path

from conciliacao.regras_gerais.extratores.fatto_morumbi import ExtratorManagerAdm
from conciliacao.regras_gerais.modelo import DadosRegras, LancamentoDespesa


class Extrator(ExtratorManagerAdm):
    """PDF Manager ADM (abr a set/2026); em out/2026 a administradora enviou a planilha Habitacional (exceção deste mês, como no Fatto
    Morumbi em ago/2026): .xlsx/.xlsm → extratores/habitacional_xlsx.py; PDF → leitor Manager ADM."""

    def extrair(self, caminho: Path, mes: str) -> DadosRegras:
        if Path(caminho).suffix.lower() in (".xlsx", ".xlsm"):
            from conciliacao.regras_gerais.extratores.habitacional_xlsx import Extrator as _Planilha
            return self._ajustar_planilha(_Planilha(self.condo).extrair(caminho, mes))
        return super().extrair(caminho, mes)

    @staticmethod
    def _ajustar_planilha(dados: DadosRegras) -> DadosRegras:
        """Na Posição Financeira da planilha, "CREDITO / DEBITO A REGULARIZAR" e "RECIBOS DIVERGENTES" são DÉBITOS da ORDINARIA sem lançamento no
        Demonstrativo de Despesas (o leitor da planilha os trata como receita negativa). Aqui voltam a ser lançamentos, como no PDF
        (descrição "... (Posição Financeira — não consta do Demonstrativo de Despesas)"), e o débito da conta fecha com o Resumo."""
        mantidas = []
        for r in dados.receitas:
            nome = (r.descricao or "").upper()
            if r.valor < 0 and ("RECIBOS DIVERGENTES" in nome or "CREDITO / DEBITO A REGULARIZAR" in nome):
                titulo = "RECIBOS DIVERGENTES" if "RECIBOS DIVERGENTES" in nome else "CREDITO / DEBITO A REGULARIZAR"
                dados.lancamentos.append(LancamentoDespesa(
                    descricao=f"{titulo} (Posição Financeira — não consta do Demonstrativo de Despesas)", valor=round(-r.valor, 2),
                    categoria=titulo, conta="ORDINARIA", pagina=getattr(r, "pagina", None), local=getattr(r, "local", None)))
            else:
                mantidas.append(r)
        dados.receitas = mantidas
        return dados
