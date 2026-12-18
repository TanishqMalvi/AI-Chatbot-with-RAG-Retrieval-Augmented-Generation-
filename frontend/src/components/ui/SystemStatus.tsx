"use client";
import React, { useEffect, useState } from "react";
import { getApiConfigurationError, healthApi, type HealthData } from "../../lib/api";

const LABELS: Record<string, string> = {
  llm: "LLM",
  embedding: "Embeddings",
  reranker: "Reranker",
  vector_db: "Vector DB",
  redis: "Redis",
};

/** Real service status from /health (never claims Ollama when Groq/hosted is in use). */
export const SystemStatus = () => {
  const apiConfigurationError = getApiConfigurationError();
  const [data, setData] = useState<HealthData | null>(null);
  const [reachable, setReachable] = useState<boolean | null>(null);

  useEffect(() => {
    if (apiConfigurationError) return;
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
  }, [apiConfigurationError]);

  if (apiConfigurationError) {
    return (
      <div className="stat-chip" role="alert" title={apiConfigurationError}>
        <div className="stat-dot" style={{ background: "#FF4D6A" }} />
        <span>Backend URL is not configured</span>
      </div>
    );
  }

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
  const entries = Object.entries(data.components || {}).filter(([key]) => LABELS[key]);
  const allHealthy =
    data.status === "healthy" &&
    entries.length > 0 &&
    entries.every(([, component]) => component.status === "healthy");
  const details = entries
    .map(([key, component]) => `${LABELS[key]}: ${component.status}`)
    .join(" · ");
  const label = allHealthy ? "All systems healthy" : "System health needs attention";

  return (
    <div
      className="stat-chip"
      aria-label={label}
      title={details || data.status}
    >
      <div className="stat-dot" style={{ background: allHealthy ? "#00E5A0" : "#FFB020" }} />
      <span>{label}</span>
    </div>
  );
};
