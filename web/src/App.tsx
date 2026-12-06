import { useEffect, useState } from "react";
import { ask, ApiError, source, usage, type AskResult, type Fact, type Source, type Usage } from "./api";
import { accessToken, authEnabled, completeSignIn, signIn, signOut } from "./auth";

const EXAMPLES = [
  "What was Nike's revenue in fiscal 2024?",
  "How did Apple's net income change from 2022 to 2024?",
  "Why did Nike's revenue change in fiscal 2024?",
  "Compare Microsoft and Alphabet operating income from 2022 to 2024.",
];

// Document data is untrusted: only link to the SEC.
function secLink(url: string): string | null {
  return url.startsWith("https://www.sec.gov/") ? url : null;
}

function grouped(value: string): string {
  const [int, frac] = value.split(".");
  const sign = int.startsWith("-") ? "-" : "";
  const digits = int.replace("-", "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return sign + digits + (frac ? "." + frac : "");
}

export default function App() {
  const [ready, setReady] = useState(!authEnabled);
  const [signedIn, setSignedIn] = useState(!authEnabled || accessToken() !== null);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string[]>([]);
  const [result, setResult] = useState<AskResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState<{ ref: string; data: Source | null; error?: string } | null>(null);
  const [quota, setQuota] = useState<Usage | null>(null);

  useEffect(() => {
    completeSignIn()
      .catch((e: Error) => setError(e.message))
      .finally(() => {
        setSignedIn(!authEnabled || accessToken() !== null);
        setReady(true);
      });
  }, []);

  useEffect(() => {
    if (ready && signedIn) usage().then(setQuota).catch(() => setQuota(null));
  }, [ready, signedIn, result]);

  async function submit(q: string) {
    if (!q.trim() || busy) return;
    setBusy(true);
    setError(null);
    setResult(null);
    setOpened(null);
    setProgress([]);
    try {
      setResult(await ask(q.trim(), (line) => setProgress((p) => [...p, line])));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setSignedIn(false);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function open(ref: string) {
    setOpened({ ref, data: null });
    try {
      setOpened({ ref, data: await source(ref) });
    } catch (e) {
      setOpened({ ref, data: null, error: e instanceof Error ? e.message : String(e) });
    }
  }

  return (
    <div className="page">
      <header>
        <div>
          <h1>VerifiedRAG</h1>
          <p className="tagline">
            Questions about SEC filings. Every number comes from the filings' reported data and every claim is
            checked against its source; when it can't verify, it says so.
          </p>
        </div>
        {authEnabled && signedIn && (
          <button className="link" onClick={signOut}>
            Sign out
          </button>
        )}
      </header>

      {!ready ? null : !signedIn ? (
        <section className="card">
          <p>Sign in to ask questions.</p>
          <button onClick={() => void signIn()}>Sign in</button>
        </section>
      ) : (
        <>
          <form
            className="ask"
            onSubmit={(e) => {
              e.preventDefault();
              void submit(question);
            }}
          >
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask about a company's 10-K or 10-Q..."
              maxLength={500}
              disabled={busy}
              aria-label="Question"
            />
            <button disabled={busy || !question.trim()}>{busy ? "Checking..." : "Ask"}</button>
          </form>
          <div className="examples">
            {EXAMPLES.map((q) => (
              <button
                key={q}
                className="chip"
                disabled={busy}
                onClick={() => {
                  setQuestion(q);
                  void submit(q);
                }}
              >
                {q}
              </button>
            ))}
          </div>
          {quota && (
            <p className="muted small">
              {quota.asks_today} of {quota.asks_per_day} questions used today
            </p>
          )}

          {error && <div className="card error">{error}</div>}

          {(busy || progress.length > 0) && !result && (
            <ol className="progress">
              {progress.map((line, i) => (
                <li key={i}>{line}</li>
              ))}
              {busy && <li className="muted">working...</li>}
            </ol>
          )}

          <div className="results">
            {result && <Answer result={result} onOpen={(ref) => void open(ref)} />}
            {opened && <SourcePanel opened={opened} onClose={() => setOpened(null)} />}
          </div>
        </>
      )}

      <footer className="muted small">
        Answers describe what the filings say. Not investment advice. Data: SEC EDGAR.
      </footer>
    </div>
  );
}

function Answer({ result, onOpen }: { result: AskResult; onOpen: (ref: string) => void }) {
  if (result.status === "refused") {
    return (
      <section className="card refused">
        <h2>Can't verify an answer</h2>
        <p>{result.refusal_reason}</p>
        {result.verification_problems.length > 0 && (
          <ul className="small">
            {result.verification_problems.slice(0, 5).map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        )}
        {result.evidence_found.length > 0 && (
          <>
            <h3>Evidence found</h3>
            <ul className="small">
              {result.evidence_found.slice(0, 8).map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ul>
          </>
        )}
        <Meta result={result} />
      </section>
    );
  }
  return (
    <section className="card answered">
      <p className="answer">{result.answer_text}</p>
      <h3>Verified claims</h3>
      <ul className="claims">
        {result.claims.map((c, i) => (
          <li key={i}>
            <span>{c.text}</span>
            {c.quote && <blockquote>"{c.quote}"</blockquote>}
            <span className="refs">
              {c.evidence.map((ref, j) => (
                <button key={ref} className="ref" title={c.sources[j] ?? ref} onClick={() => onOpen(ref)}>
                  {ref}
                </button>
              ))}
            </span>
          </li>
        ))}
      </ul>
      <Meta result={result} />
    </section>
  );
}

function Meta({ result }: { result: AskResult }) {
  return (
    <p className="muted small">
      {result.confidence !== null && <>confidence {result.confidence.toFixed(2)} · </>}
      {result.model_calls} model calls · {result.elapsed_s.toFixed(1)}s · request {result.request_id.slice(0, 8)}
    </p>
  );
}

function FactLine({ f }: { f: Fact }) {
  const link = secLink(f.source_url);
  return (
    <div className="fact">
      <strong>
        {grouped(f.value)} {f.unit}
      </strong>{" "}
      {f.entity} · {f.concept} · FY{f.fiscal_year} {f.fiscal_period}
      <div className="muted small">
        {f.period_start ? `${f.period_start} to ${f.period_end}` : `at ${f.period_end}`} · {f.doc_type} {f.document}
        {link && (
          <>
            {" "}
            ·{" "}
            <a href={link} target="_blank" rel="noopener noreferrer">
              filing
            </a>
          </>
        )}
      </div>
    </div>
  );
}

function SourcePanel({
  opened,
  onClose,
}: {
  opened: { ref: string; data: Source | null; error?: string };
  onClose: () => void;
}) {
  const d = opened.data;
  const link = d?.passage ? secLink(d.passage.source_url) : null;
  return (
    <aside className="card source">
      <div className="source-head">
        <h3>{opened.ref}</h3>
        <button className="link" onClick={onClose} aria-label="Close">
          ×
        </button>
      </div>
      {opened.error && <p className="error">{opened.error}</p>}
      {!d && !opened.error && <p className="muted">loading...</p>}
      {d?.fact && <FactLine f={d.fact} />}
      {d?.calculation && (
        <>
          <p>
            <code>{d.calculation.expression}</code> = <strong>{grouped(d.calculation.value)}</strong>{" "}
            {d.calculation.unit}
          </p>
          <p className="muted small">
            {Object.entries(d.calculation.inputs)
              .map(([k, v]) => `${k} = ${v}`)
              .join(", ")}
          </p>
          {d.inputs.map((f) => (
            <FactLine key={f.ref} f={f} />
          ))}
        </>
      )}
      {d?.passage && (
        <>
          <p className="muted small">
            {d.passage.entity} · {d.passage.doc_type} FY{d.passage.fiscal_year} · {d.passage.section}
            {link && (
              <>
                {" "}
                ·{" "}
                <a href={link} target="_blank" rel="noopener noreferrer">
                  filing
                </a>
              </>
            )}
          </p>
          <pre className="passage">{d.passage.text}</pre>
        </>
      )}
    </aside>
  );
}
