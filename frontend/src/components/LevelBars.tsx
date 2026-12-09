import type { Levels } from "../api";

const LABELS: { id: string; name: string; glyph: string }[] = [
  { id: "balance", name: "Balance", glyph: "⚖" },
  { id: "brake_balance", name: "Brake Balance", glyph: "◎" },
  { id: "steering_response", name: "Steering Response", glyph: "⟳" },
  { id: "traction_control", name: "Traction Control", glyph: "◉" },
  { id: "esp_stabilization", name: "ESP Stabilization", glyph: "⌁" },
];

export default function LevelBars({ levels, highlight, pending }: { levels: Levels; highlight: Set<string>; pending: Levels }) {
  return (
    <div className="levels">
      {LABELS.map((l) => {
        const value = levels[l.id] ?? 0;
        const target = pending[l.id];
        const hot = highlight.has(l.id);
        return (
          <div key={l.id} className={`level ${hot ? "hot" : ""}`}>
            <div className="level-icon" aria-hidden="true">{l.glyph}</div>
            <div className="level-body">
              <div className="level-head">
                <span>{l.name}</span>
                <span className="level-val">
                  {value}/10{target !== undefined && target !== value ? <span className="target"> → {target}</span> : null}
                </span>
              </div>
              <div className="segs">
                {Array.from({ length: 10 }, (_, i) => (
                  <div key={i} className={`seg ${i < value ? "on" : ""} ${target !== undefined && i < target && i >= value ? "ghost" : ""}`} />
                ))}
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}
