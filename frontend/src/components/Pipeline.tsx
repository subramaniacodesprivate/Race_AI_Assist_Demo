import type { Ack, VoiceCommandResponse } from "../api";

export interface Trace {
  heard?: { text: string; source: "microphone" | "typed"; ms?: number };
  llm?: VoiceCommandResponse;
  ack?: Ack | null;
  received?: Ack | null;
}

type StepState = "idle" | "active" | "done" | "error";

function Step({ n, title, state, children }: { n: number; title: string; state: StepState; children?: React.ReactNode }) {
  return (
    <li className={`step ${state}`}>
      <div className="step-n">{n}</div>
      <div className="step-body">
        <div className="step-title">{title}</div>
        {children}
      </div>
    </li>
  );
}

export default function Pipeline({ trace, busy }: { trace: Trace; busy: boolean }) {
  const { heard, llm, ack, received } = trace;
  const final = ack && ack.status !== "received" ? ack : null;
  const failed = final && final.status !== "applied";
  const payload = llm?.mqtt?.payload;
  return (
    <ol className="pipeline">
      <Step n={1} title="Voice → text (Amazon Transcribe)" state={heard ? "done" : busy ? "active" : "idle"}>
        {heard && (
          <p>
            “{heard.text}” <span className="muted">({heard.source === "typed" ? "typed / demo button, Transcribe skipped" : "streamed 16 kHz PCM over WebSocket"})</span>
          </p>
        )}
      </Step>
      <Step n={2} title="Intent (LLM tool call, validated)" state={llm ? "done" : heard && busy ? "active" : "idle"}>
        {llm && (
          <>
            <p>
              <span className="badge">{llm.interpreter}</span> <span className="muted">{llm.llm_ms} ms</span>
            </p>
            <pre>{JSON.stringify(llm.toolCall, null, 1)}</pre>
          </>
        )}
      </Step>
      <Step n={3} title="MQTT publish (AWS IoT Core, QoS 1)" state={payload ? "done" : llm?.status === "awaiting_confirmation" ? "active" : "idle"}>
        {llm?.status === "awaiting_confirmation" && <p className="warn">Held back: needs driver confirmation.</p>}
        {payload && (
          <>
            <p className="mono">{llm?.mqtt?.topic}</p>
            <pre>{JSON.stringify({ seq: payload.seq, type: payload.type, levels: payload.levels, confirmed: payload.confirmed, target_cmd_id: payload.target_cmd_id }, null, 1)}</pre>
          </>
        )}
      </Step>
      <Step n={4} title="CCU on Graviton received it" state={received || final ? (received?.status === "rejected" || final?.status === "expired" ? "error" : "done") : payload ? "active" : "idle"}>
        {(received || final) && (
          <p>
            {(received ?? final)?.status === "received" ? "Accepted by CCU safety gate" : `${final?.status}: ${final?.reason ?? ""}`}
            {received?.latency_ms?.cloud_to_ccu !== undefined && <span className="muted"> · cloud → CCU {received.latency_ms.cloud_to_ccu} ms</span>}
          </p>
        )}
      </Step>
      <Step n={5} title="CAN frames (vcan0)" state={final?.can ? (failed ? "error" : "done") : received ? "active" : "idle"}>
        {final?.can && (
          <div className="can">
            <p>
              <span className="badge">{final.can.request_id}</span> {final.can.request_name} <span className="mono">{final.can.request_data}</span>
            </p>
            <p>
              <span className="badge">{final.can.status_id}</span> {final.can.status_name} <span className="mono">{final.can.status_data}</span>
            </p>
            <p className="mono small">
              {Object.entries(final.can.changed_signals ?? {})
                .map(([k, [a, b]]) => `${k}: ${a} → ${b}`)
                .join("   ")}
            </p>
            {final.latency_ms?.can_round_trip !== undefined && <p className="muted">CAN request → ESP status: {final.latency_ms.can_round_trip} ms</p>}
          </div>
        )}
      </Step>
      <Step n={6} title="ESP applied → driver notified" state={final ? (failed ? "error" : "done") : "idle"}>
        {final && <p className={failed ? "error" : "ok"}>{failed ? `Not applied (${final.status}) ${final.reason ?? ""}` : "Applied and confirmed by the ESP status frame"}</p>}
      </Step>
    </ol>
  );
}
