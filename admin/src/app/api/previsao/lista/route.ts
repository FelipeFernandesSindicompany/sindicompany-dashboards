import { NextResponse } from 'next/server';
import { listarPrevisoes } from '@/lib/previsaoProcessor';

export const dynamic = 'force-dynamic';

export async function GET() {
  const lista = listarPrevisoes().map(j => ({
    id: j.id, estado: j.estado, iniciadoEm: j.iniciadoEm, erro: j.erro,
    condominio: j.resultado?.condominio ?? j.revisao?.condominio, ano: j.resultado?.ano, total_ano: j.resultado?.total_ano,
    nome: j.resultado?.nome,
  }));
  return NextResponse.json({ previsoes: lista });
}
