"""
Conciliador específico — Duo Interlagos (Villa Nova Assessoria Condominial, sistema GCONT/HSA).

Cadastrado como "villa_nova_assessoria" em condominios.json (empresa sem conciliador próprio), mas o PDF de "Pasta de Prestação de Contas" é
do MESMO formato do I-Gloo Alphaville (HSA): relatórios W0xx, um 'Demonstrativo Analítico "<grupo de saldo>"' por grupo (Ordinária, Fundo de
Reserva, Fundo de Obras, Fundo Salão Festas, Rateio Gás, Rateio Água e Esgoto) e uma capa "Comprovantes de despesas — Parcela <código>" em texto
nativo para cada pagamento. Reaproveita o conciliador do I-Gloo sem alterá-lo.
"""
from conciliacao.condominios.i_gloo_alphaville import Conciliador as _ConciliadorIGloo


class Conciliador(_ConciliadorIGloo):
    pass
