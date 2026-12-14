"use client";
import React, { useEffect, useState } from "react";
import { healthApi, type HealthData } from "../../lib/api";

const LABELS: Record<string, string> = {
  llm: "LLM",
  embedding: "Embeddings",
  reranker: "Reranker",
  vector_db: "Vector DB",
  redis: "Redis",
};

/** Real service status from /health (never claims Ollama when Groq/hosted is in use). */
export const SystemStatus = ({ compact = false }: { compact?: boolean }) => {
  const [data, setData] = useState<HealthData | null>(null);
  const [reachable, setReachable] = useState<boolean | null>(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = await healthApi.check();
        if (!alive) return;
        setData(d);
        setReachable(true);
      } catch {
        if (alive) setReachable(false);
      }
    })();
    return () => { alive = false; };
  }, []);

  if (reachable === null) {
    return (
      <div className="stat-chip" aria-label="Checking service status">
        <div className="stat-dot" style={{ background: "#94A3B8" }} />
        <span>Checking server…</span>
      </div>
    );
  }
  if (!reachable || !data) {
    return (
      <div className="stat-chip" aria-label="Server unreachable">
        <div className="stat-dot" style={{ background: "#FF4D6A" }} />
        <span>Server unreachable</span>
      </div>
    );
  }
  const entries = Object.entries(data.components || {}).filter(([k]) => LABELS[k]);
  const visible = compact ? entries.slice(0, 3) : entries;
  return (
    <>
      {visible.map(([key, comp]) => {
        const ok = comp.status === "healthy";
        return (
          <div className="stat-chip" key={key} aria-label={`${LABELS[key]} ${comp.status}`}>
            <div className="stat-dot" style={{ background: ok ? "#00E5A0" : "#FFB020" }} />
            <span>{LABELS[key]}: {comp.status}</span>
          </div>
        );
      })}
    </>
  );
};
