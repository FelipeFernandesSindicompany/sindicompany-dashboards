import { NextRequest, NextResponse } from 'next/server';
import { jobPrevisao } from '@/lib/previsaoProcessor';

export const dynamic = 'force-dynamic';

export async function GET(request: NextRequest) {
  const id = request.nextUrl.searchParams.get('id') ?? '';
  try {
    const job = jobPrevisao(id);
    if (!job) return NextResponse.json({ error: 'Previsão não encontrada' }, { status: 404 });
    return NextResponse.json({ ...job, log: job.log.slice(-60) });
  } catch {
    return NextResponse.json({ error: 'id inválido' }, { status: 400 });
  }
}
