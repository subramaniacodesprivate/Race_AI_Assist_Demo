import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, type Ack, type Levels, type VehicleState } from "./api";
import { getConfig } from "./config";
import { listen, type ListenSession } from "./transcribe";
import LevelBars from "./components/LevelBars";
import Pipeline, { type Trace } from "./components/Pipeline";

type Phase = "idle" | "listening" | "thinking" | "processing" | "applied" | "failed" | "confirm" | "answered";

const DEMO_COMMANDS = [
  "Set traction control to level six",
  "Increase brake balance by two",
  "The car is understeering into corners, give me a sharper steering response",
  "Activate the wet track setup",
  "Switch ESP stabilization off",
  "Confirm",
];

const FINAL = new Set(["applied", "rejected", "expired", "duplicate", "timeout", "cancelled"]);
const NAMES: Record<string, string> = { balance: "Balance", brake_balance: "Brake Balance", steering_response: "Steering Response", traction_control: "Traction Control", esp_stabilization: "ESP Stabilization" };

function speak(text: string) {
  if (!("speechSynthesis" in window)) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = getConfig().languageCode;
  u.rate = 1.05;
  window.speechSynthesis.speak(u);
}

export default function VoiceControl({ user, onSignOut }: { user: string; onSignOut: () => void }) {
  const [vehicle, setVehicle] = useState<VehicleState | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState("Tap the microphone and say a command.");
  const [trace, setTrace] = useState<Trace>({});
  const [pending, setPending] = useState<Levels>({});
  const [highlight, setHighlight] = useState<Set<string>>(new Set());
  const [cmdId, setCmdId] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [micLevel, setMicLevel] = useState(0);
  const [error, setError] = useState("");
  const session = useRef<ListenSession | null>(null);
  const pollToken = useRef(0);
  const pendingRef = useRef<Levels>({});
  useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);

  const refreshState = useCallback(async () => {
    try {
      setVehicle(await api.state());
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refreshState();
    const t = window.setInterval(refreshState, 1500);
    return () => window.clearInterval(t);
  }, [refreshState]);

  const pollAck = useCallback(
    async (id: string) => {
      const token = ++pollToken.current;
      const started = Date.now();
      while (token === pollToken.current && Date.now() - started < 12000) {
        await new Promise((r) => setTimeout(r, 300));
        let ack: Ack | null = null;
        try {
          ack = (await api.command(id)).ack;
        } catch {
          continue;
        }
        if (!ack) continue;
        if (ack.status === "received") {
          setTrace((t) => ({ ...t, received: ack }));
          continue;
        }
        if (FINAL.has(ack.status)) {
          setTrace((t) => ({ ...t, ack }));
          if (ack.status === "applied") {
            const entries = Object.entries(pendingRef.current);
            const text = entries.length
              ? "Applied. " + entries.map(([k, v]) => `${NAMES[k] ?? k} is now ${v}`).join(", ") + "."
              : "Previous settings restored.";
            setPhase("applied");
            setMessage(text);
            speak(text);
          } else {
            setPhase("failed");
            const text = `Not applied: ${ack.reason ?? ack.status}`;
            setMessage(text);
            speak(text);
          }
          setPending({});
          void refreshState();
          window.setTimeout(() => setHighlight(new Set()), 4000);
          return;
        }
      }
      if (token === pollToken.current) {
        setPhase("failed");
        setMessage("No answer from the CCU. Is it online?");
      }
    },
    [refreshState],
  );

  async function runTranscript(text: string, source: "microphone" | "typed") {
    setError("");
    setPhase("thinking");
    setMessage(`“${text}”`);
    setTrace({ heard: { text, source } });
    try {
      const res = await api.voiceCommand(text);
      setTrace((t) => ({ ...t, llm: res }));
      setMessage(res.reply);
      if (res.status === "sent" && res.cmdId) {
        const levels = (res.mqtt?.payload.levels ?? {}) as Levels;
        setPending(levels);
        setHighlight(new Set(Object.keys(levels)));
        setCmdId(res.cmdId);
        setPhase("processing");
        void pollAck(res.cmdId);
      } else if (res.status === "awaiting_confirmation") {
        setPhase("confirm");
        speak(res.reply);
      } else {
        setPhase("answered");
        speak(res.reply);
      }
    } catch (e) {
      setPhase("failed");
      setMessage((e as Error).message);
    }
  }

  async function toggleMic() {
    if (phase === "listening") {
      session.current?.stop();
      return;
    }
    setError("");
    setPhase("listening");
    setMessage("Listening…");
    setTrace({});
    const s = listen({ onPartial: (t) => setMessage(t || "Listening…"), onLevel: setMicLevel });
    session.current = s;
    try {
      const text = await s.result;
      setMicLevel(0);
      if (!text) {
        setPhase("idle");
        setMessage("I didn't catch that. Try again.");
        return;
      }
      await runTranscript(text, "microphone");
    } catch (e) {
      setMicLevel(0);
      setPhase("failed");
      setMessage((e as Error).message);
    }
  }

  async function cancel() {
    if (!cmdId) return;
    pollToken.current++;
    setPhase("processing");
    setMessage("Cancelling, restoring previous settings…");
    try {
      const res = await api.cancel(cmdId);
      setTrace((t) => ({ heard: { text: "Cancel button", source: "typed" }, llm: { ...(t.llm as NonNullable<Trace["llm"]>), ...res, toolCall: { name: "cancel_last_command", input: {} }, interpreter: "ui-button", llm_ms: 0 } }));
      if (res.cmdId) {
        setCmdId(res.cmdId);
        void pollAck(res.cmdId);
      }
    } catch (e) {
      setPhase("failed");
      setMessage((e as Error).message);
    }
  }

  function submitTyped(e: FormEvent) {
    e.preventDefault();
    const t = typed.trim();
    if (t) {
      setTyped("");
      void runTranscript(t, "typed");
    }
  }

  const busy = phase === "thinking" || phase === "processing" || phase === "listening";
  const stateLabel = { idle: "READY", listening: "LISTENING", thinking: "THINKING", processing: "PROCESSING", applied: "APPLIED", failed: "NOT APPLIED", confirm: "CONFIRM?", answered: "READY" }[phase];
  const online = vehicle?.online;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">Vehicle Dynamics <strong>Voice Control</strong> <span className="muted">· cloud demo</span></div>
        <div className="top-right">
          <span className={`pill ${online ? "pill-on" : "pill-off"}`}>
            {getConfig().ccuId} {online ? "online" : "offline"}
            {vehicle?.state?.esp_state ? ` · ESP ${vehicle.state.esp_state}` : ""}
            {vehicle?.state?.vehicle_speed_kph !== undefined ? ` · ${vehicle.state.vehicle_speed_kph} km/h` : ""}
          </span>
          <span className="muted small">{user}</span>
          <button className="link" onClick={onSignOut}>Sign out</button>
        </div>
      </header>

      <main className="stage">
        <section className="voice">
          <button className={`orb ${phase}`} onClick={toggleMic} disabled={phase === "thinking" || phase === "processing"} aria-label={phase === "listening" ? "Stop listening" : "Start listening"}>
            <span className="orb-ring" style={{ transform: `scale(${1 + Math.min(micLevel * 4, 0.25)})` }} />
            <span className="orb-title">Voice Control</span>
            <svg className="wave" viewBox="0 0 120 30" aria-hidden="true">
              <path d="M0 15 Q 15 0 30 15 T 60 15 T 90 15 T 120 15" />
            </svg>
            <span className="orb-state">{stateLabel}</span>
          </button>
          <div className="message">
            <p>{message}</p>
            {(phase === "processing" || phase === "applied") && cmdId && (
              <button className="cancel" onClick={cancel}>CANCEL</button>
            )}
            {phase === "processing" && <div className="progress"><span /></div>}
          </div>
        </section>

        <section className="panel-levels">
          <LevelBars levels={vehicle?.levels ?? {}} highlight={highlight} pending={pending} />
        </section>
      </main>

      <section className="demo">
        <h2>Demo commands</h2>
        <p className="muted small">Each button sends the sentence as if it had been spoken (skips the microphone). Run them in order.</p>
        <div className="chips">
          {DEMO_COMMANDS.map((c, i) => (
            <button key={c} className="chip" disabled={busy} onClick={() => void runTranscript(c, "typed")}>
              <span className="chip-n">{i < 5 ? i + 1 : "5b"}</span> {c}
            </button>
          ))}
        </div>
        <form className="typed" onSubmit={submitTyped}>
          <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="…or type any command, e.g. “a bit less traction control”" maxLength={300} />
          <button type="submit" disabled={busy || !typed.trim()}>Send</button>
        </form>
        {error && <p className="error small">{error}</p>}
      </section>

      <section className="trace">
        <h2>What happened, end to end</h2>
        <Pipeline trace={trace} busy={busy} />
      </section>
    </div>
  );
}
