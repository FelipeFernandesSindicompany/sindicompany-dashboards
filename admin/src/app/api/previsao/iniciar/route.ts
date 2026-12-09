import { NextRequest, NextResponse } from 'next/server';
import { writeFileSync } from 'fs';
import path from 'path';
import { iniciarPrevisao, novoEnvio } from '@/lib/previsaoProcessor';

export const dynamic = 'force-dynamic';
export const maxDuration = 300;

const EXTENSOES = new Set(['.pdf', '.xlsx', '.xlsm', '.xls']);

export async function POST(request: NextRequest) {
  try {
    const form = await request.formData();
    const arquivos = form.getAll('arquivos').filter((f): f is File => typeof f !== 'string');
    const anoTxt = String(form.get('ano') ?? '').trim();
    const ano = anoTxt ? Number(anoTxt) : undefined;
    if (ano !== undefined && !(ano >= 2020 && ano <= 2100)) {
      return NextResponse.json({ error: 'Ano inválido' }, { status: 400 });
    }
    if (arquivos.length === 0) return NextResponse.json({ error: 'Envie os documentos' }, { status: 400 });
    const invalidos = arquivos.filter(f => !EXTENSOES.has(path.extname(f.name).toLowerCase()));
    if (invalidos.length) {
      return NextResponse.json({ error: `Só PDF ou Excel: ${invalidos.map(f => f.name).join(', ')}` }, { status: 400 });
    }

    const { id, entrada } = novoEnvio();
    const nomes: string[] = [];
    for (const f of arquivos) {
      const nome = path.basename(f.name).replace(/[<>:"/\|?*\x00-\x1f]/g, '_');
      let destino = path.join(entrada, nome), n = 1;
      while (nomes.includes(path.basename(destino))) destino = path.join(entrada, `${n++}_${nome}`);
      writeFileSync(destino, Buffer.from(await f.arrayBuffer()));
      nomes.push(path.basename(destino));
    }
    iniciarPrevisao({ id, ano, arquivos: nomes });
    return NextResponse.json({ id }, { status: 202 });
  } catch (err: any) {
    return NextResponse.json({ error: err.message ?? 'Erro interno' }, { status: 500 });
  }
}
