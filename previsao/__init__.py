"""Previsão Orçamentária — motor de cálculo e gerador de planilha.

Cada condomínio/ano tem um cadastro em config/previsao/<slug>_<ano>.json.
O motor (motor.py) calcula a previsão linha a linha e os cenários de cota;
o gerador (excel.py) escreve a mesma lógica em fórmulas vivas no Excel.
Uso: python -m previsao.gerar config/previsao/<arquivo>.json
"""
