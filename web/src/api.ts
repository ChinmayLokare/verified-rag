// Calls to the VerifiedRAG API. Types mirror the Pydantic models in src/verified_rag/api/.

import { accessToken } from "./auth";

const API = ((import.meta.env.VITE_API_URL as string | undefined) ?? "http://127.0.0.1:8000").replace(
  /\/$/,
  "",
);

export type Claim = {
  text: string;
  evidence: string[];
  sources: string[];
  quote: string | null;
  support: string | null;
};

export type AskResult = {
  request_id: string;
  status: "answered" | "refused";
  answer_text: string | null;
  claims: Claim[];
  refusal_reason: string | null;
  verification_problems: string[];
  evidence_found: string[];
  confidence: number | null;
  model_calls: number;
  elapsed_s: number;
};

export type Fact = {
  ref: string;
  entity: string;
  concept: string;
  value: string;
  unit: string;
  fiscal_year: number | null;
  fiscal_period: string | null;
  period_start: string | null;
  period_end: string;
  doc_type: string;
  document: string;
  filed_at: string | null;
  source_url: string;
};

export type Passage = {
  ref: string;
  entity: string;
  doc_type: string;
  fiscal_year: number | null;
  section: string | null;
  document: string;
  source_url: string;
  text: string;
};

export type Source = {
  kind: "fact" | "passage" | "calculation";
  fact: Fact | null;
  passage: Passage | null;
  calculation: { ref: string; expression: string; inputs: Record<string, string>; value: string; unit: string | null } | null;
  inputs: Fact[];
};

export type Usage = { asks_today: number; asks_per_day: number; spend_today_usd: number; user_daily_usd: number };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

function headers(json = false): HeadersInit {
  const h: Record<string, string> = {};
  const token = accessToken();
  if (token) h.Authorization = `Bearer ${token}`;
  if (json) h["Content-Type"] = "application/json";
  return h;
}

async function check(r: Response): Promise<Response> {
  if (r.ok) return r;
  let detail = r.statusText;
  try {
    const body = (await r.json()) as { detail?: unknown; candidates?: string[] };
    detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    if (body.candidates?.length) detail += ` (did you mean: ${body.candidates.join(", ")})`;
  } catch {
    /* not JSON */
  }
  throw new ApiError(r.status, detail);
}

/** Ask with live progress over server-sent events. */
export async function ask(question: string, onProgress: (line: string) => void): Promise<AskResult> {
  const r = await check(
    await fetch(`${API}/v1/ask/stream`, {
      method: "POST",
      headers: headers(true),
      body: JSON.stringify({ question }),
    }),
  );
  const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let end: number;
    while ((end = buffer.search(/\r?\n\r?\n/)) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end).replace(/^\r?\n\r?\n/, "");
      let event = "message";
      let data = "";
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (!data) continue;
      if (event === "progress") onProgress((JSON.parse(data) as { message: string }).message);
      else if (event === "result") return JSON.parse(data) as AskResult;
      else if (event === "error") throw new ApiError(500, (JSON.parse(data) as { detail: string }).detail);
    }
  }
  throw new ApiError(502, "the answer stream ended early");
}

export async function source(ref: string): Promise<Source> {
  const r = await check(await fetch(`${API}/v1/sources/${encodeURIComponent(ref)}`, { headers: headers() }));
  return (await r.json()) as Source;
}

export async function usage(): Promise<Usage> {
  const r = await check(await fetch(`${API}/v1/usage`, { headers: headers() }));
  return (await r.json()) as Usage;
}
