import { NextRequest, NextResponse } from 'next/server';
import { existsSync, readFileSync } from 'fs';
import path from 'path';
import { jobPrevisao, pastaEnvio } from '@/lib/previsaoProcessor';

export const dynamic = 'force-dynamic';

export async function GET(request: NextRequest) {
  const id = request.nextUrl.searchParams.get('id') ?? '';
  let job;
  try { job = jobPrevisao(id); } catch { return NextResponse.json({ error: 'id inválido' }, { status: 400 }); }
  const nome = job?.resultado?.nome;
  if (!nome) return NextResponse.json({ error: 'Planilha ainda não gerada' }, { status: 404 });
  // só serve arquivos da pasta de saída deste envio
  const caminho = path.join(pastaEnvio(id), 'saida', path.basename(nome));
  if (!existsSync(caminho)) return NextResponse.json({ error: 'Arquivo não encontrado' }, { status: 404 });
  const ascii = nome.replace(/[^\x20-\x7E]/g, '_');
  return new NextResponse(readFileSync(caminho), {
    headers: {
      'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      'Content-Disposition': `attachment; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(nome)}`,
    },
  });
}
