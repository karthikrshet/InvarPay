"use client";

import { useState } from "react";

import { Done, Head, Problem } from "@/components/ui";
import { api, useAction, useLoad } from "@/lib/api";

type Finding = { rule: string; line: number; code: string; title: string; why: string; fix: string };
type Rule = { id: string; title: string; why: string; fix: string; bad: string; good: string };

const EXAMPLE = `def pay(order):
    for attempt in range(3):
        try:
            payment = gateway.charge(order.id, order.amount)
            order.status = "paid"
            break
        except Timeout:
            order.status = "failed"
            continue


@app.post("/webhook")
def webhook(request):
    event = request.json()
    if event["event"] == "payment.captured":
        ship(event["order_id"])


def to_paise(rupees):
    return int(rupees * 100)
`;

export default function Code() {
  const [code, setCode] = useState(EXAMPLE);
  const [name, setName] = useState("code.py");
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const rules = useLoad<{ items: Rule[] }>("/v1/scan/rules");
  const { busy, error, run } = useAction();
  return (
    <>
      <Head title="Code scanner">
        It knows one subject: how payment code loses money. In your own project, run{" "}
        <code>invarpay scan .</code>
      </Head>
      <div className="cols">
        <form
          className="stack"
          onSubmit={(event) => {
            event.preventDefault();
            void run("scan", async () => {
              const answer = await api<{ findings: Finding[] }>("POST", "/v1/scan", {
                code,
                filename: name,
              });
              setFindings(answer.findings);
            });
          }}
        >
          <textarea
            aria-label="Your code"
            rows={22}
            spellCheck={false}
            value={code}
            onChange={(event) => {
              setCode(event.target.value);
              setFindings(null);
            }}
          />
          <div className="row">
            <select
              aria-label="Language"
              value={name}
              onChange={(event) => setName(event.target.value)}
            >
              <option value="code.py">Python</option>
              <option value="code.ts">JavaScript or TypeScript</option>
            </select>
            <button className="main" disabled={busy !== null || !code.trim()}>
              Scan it
            </button>
          </div>
          <Problem text={error} />
        </form>
        <div>
          {findings === null ? null : findings.length === 0 ? (
            <Done text="None of the ten mistakes is in here. That does not mean that the code is right." />
          ) : (
            <div className="sheet">
              {findings.map((f) => (
                <div key={f.rule + f.line}>
                  <b>
                    Line {f.line}: {f.title}
                  </b>
                  <p style={{ margin: "4px 0" }}>{f.why}</p>
                  <p style={{ margin: 0 }}>{f.fix}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
      <h2>The rules</h2>
      <Problem text={rules.error} />
      {rules.data?.items.map((rule) => (
        <details key={rule.id} style={{ borderTop: "1px solid var(--rule)", padding: "8px 0 6px" }}>
          <summary>
            <span className="num">{rule.id}</span> {rule.title}
          </summary>
          <p>{rule.why}</p>
          <div className="cols" style={{ gridTemplateColumns: "repeat(auto-fit,minmax(280px,1fr))" }}>
            <pre className="scroll" style={{ background: "var(--redbar)", padding: 12, margin: 0 }}>
              {rule.bad}
            </pre>
            <pre className="scroll" style={{ background: "var(--bar)", padding: 12, margin: 0 }}>
              {rule.good}
            </pre>
          </div>
        </details>
      ))}
    </>
  );
}
