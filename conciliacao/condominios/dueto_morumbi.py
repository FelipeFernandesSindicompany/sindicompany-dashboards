"""
Conciliador específico — Dueto Morumbi (Manager ADM, `manager_adm_pdf`).

Até set/2026 o condomínio entrega o PDF "Prestação de Contas" (ContasData/Manager ADM); em out/2026 a administradora enviou a planilha
Habitacional ("Demonstrações Por Conta"), mesma troca já feita pelo Fatto Morumbi em ago/2026. O formato é escolhido pela extensão do
arquivo, com a mesma leitura do Fatto Morumbi (planilha: despesas + link "Anexo" baixado do Webware e lido; PDF: caminho de sempre).
"""
from conciliacao.condominios.fatto_morumbi import Conciliador as _ConciliadorFatto


class Conciliador(_ConciliadorFatto):
    pass
